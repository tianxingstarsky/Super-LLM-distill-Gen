"""Monitor summaries use the same persisted records as the full task inspector."""
from base64 import b64decode
from hashlib import sha256
from io import BytesIO
import json
from types import SimpleNamespace

import pytest
from filelock import FileLock
from PIL import Image

from lib.bootstrap.workflows import workflow_application
from lib.infrastructure.workflow_stream_journal import StreamJournal
from lib.io_utils import atomic_json
from lib.presentation.streamlit.workflow_monitor_data import (
    detail, history, inventory, production_progress, publication_info, published_record, request_preview, streams, summary,
)


def test_progress_distinguishes_closed_rounds_from_the_recovery_queue():
    recent = [{"round": n, "eligible": int(n in {141, 142, 147})} for n in range(141, 148)]
    run = dict(status="running", production=dict(round=148, goals={"sft": {"eligible": 96, "goal": 1000}},
                                                 yield_history={"sft": recent}))
    assert production_progress(run)["recent"] == {"rounds": 6, "eligible": 2}
    run["round_recovery"] = {"pending": [140, 146]}
    retry = production_progress(run)
    assert retry["recovering"] == 140 and "recent" not in retry and retry["eligible"] == 96
    run["round_recovery"]["pending"].clear()
    recent.pop(-2)
    assert "recent" not in production_progress(run)


def test_final_reader_uses_only_the_selected_published_row_and_never_a_draft():
    manifest = {"run_id": "run", "recipe_hash": "frozen", "counts": {"sft": 4, "multiturn": 2, "cpt": 9}}
    calls = []
    final = {"messages": [{"role": "user", "content": "继续呢？"},
                          {"role": "assistant", "content": "最终回答", "reasoning_content": "核对后的依据。"}]}
    app = SimpleNamespace(
        state=lambda _: {"status": "completed", "recipe_hash": "frozen"},
        is_active=lambda _: False, package_contents=lambda _: {"manifest": manifest},
        recipe=lambda _: {"training_question_version": 1},
        artifact_preview=lambda rid, kind, **kw: calls.append((rid, kind, kw)) or [final],
    )
    info = publication_info(app, "run")
    assert info["counts"] == {"sft": 4, "multiturn": 2} and not info["legacy"]
    selection = {"target": "multiturn", "offset": 1}
    assert published_record(app, "run", info, selection)["record"] == final
    manifest["recipe_hash"] = "mismatched"
    unavailable = published_record(app, "run", publication_info(app, "run"), selection)
    assert unavailable["status"] == "unverified" and "record" not in unavailable
    assert calls == [("run", "multiturn", {"limit": 1, "offset": 1})]


def test_inventory_distinguishes_a_stale_run_and_counts_only_scheduled_nodes():
    def run(name, status, updated):
        return {"id": name, "name": name, "status": status, "updated_at": updated,
                "targets": ["sft"], "scheduled_stages": ["ingest", "sft", "package"],
                "stages": {"ingest": {"status": "completed"}, "sft": {"status": "running"},
                           "cpt": {"status": "completed"}, "package": {"status": "pending"}},
                "usage": {"generation": {"calls": 2}, "review": {"calls": 3}}}

    runs = [run("old", "running", "2026-01-01"), run("stale", "running", "2026-01-03"),
            run("queued", "queued", "2026-01-04"), run("live", "running", "2026-01-02")]
    runs[-1].update(source_names=["figure.pdf", "table.pdf"], adaptive_sft_version=1,
                    production={"round": 4, "attempted": 3, "counts": {"multiturn": 2},
                                "goals": {"sft": {"goal": 10, "eligible": 2}, "dpo": {"goal": 2, "eligible": 1}}},
                    targets=["multiturn", "sft", "dpo"])
    app = SimpleNamespace(task_runs=lambda: runs, is_active=lambda value: value in {"live", "old"})
    cards = inventory(app)
    assert [(row["id"], row["status"]) for row in cards] == [
        ("live", "running"), ("old", "running"), ("queued", "queued"), ("stale", "interrupted")]
    assert [row["active"] for row in cards] == [True, True, False, False]
    assert cards[0]["targets"] == ["sft", "dpo"] and cards[0]["source"] == "figure.pdf +1"
    assert cards[0]["production"] == dict(eligible=3, target=12, round=4, attempted=3)
    assert cards[1]["production"] is None
    assert runs[-1]["targets"] == ["multiturn", "sft", "dpo"]
    assert (cards[0]["stage"], cards[0]["done"], cards[0]["total"], cards[0]["calls"]) == ("sft", 1, 3, 5)


@pytest.fixture
def workflow(tmp_path):
    run = tmp_path / "workflows" / ("a" * 32)
    run.mkdir(parents=True)
    atomic_json(run / "state.json", {"attempt": 1})
    atomic_json(run / "recipe.json", {"brief": "任务目标", "node_prompt_system": "private"})
    return workflow_application(tmp_path, tmp_path), run


def _question_image(folder, extension):
    stream = BytesIO()
    Image.new("RGB", (1600, 800), "#2959a3").save(stream, "JPEG" if extension == "jpg" else extension.upper())
    payload = stream.getvalue()
    name = f"images/{sha256(payload).hexdigest()}.{extension}"
    (folder / "images").mkdir(parents=True)
    (folder / name).write_bytes(payload)
    return name


def _image_size(preview):
    prefix, value = preview.split(",", 1)
    assert prefix == "data:image/jpeg;base64"
    with Image.open(BytesIO(b64decode(value, validate=True))) as image:
        return image.size


@pytest.mark.parametrize("target, extension", [("sft", "png"), ("multiturn", "webp"), ("sft", "jpg")])
def test_question_image_follows_only_the_opening_and_is_checked_when_history_expands(workflow, target, extension):
    app, run = workflow
    ref = _question_image(run, extension)
    messages = [{"role": "user", "content": "<image>\nWhich color?"}, {"role": "assistant", "content": "Blue."}]
    if target == "multiturn":
        messages.extend([{"role": "user", "content": "Are you sure?"}, {"role": "assistant", "content": "Yes."}])
    row = {"id": "one", "images": [ref], "messages": messages}
    stage = run / "stage-results"
    stage.mkdir()
    (stage / f"{target}.jsonl").write_text(json.dumps(row) + "\n", encoding="utf8")
    sample = summary(app, run.name)
    first = sample["turns"][0] if target == "multiturn" else sample
    assert _image_size(first["image_previews"][0]) == (384, 192)
    assert first["question"] == messages[0]["content"]
    if target == "multiturn":
        assert "image_previews" not in sample["turns"][1]
    rows = history(app, run.name)["rows"]
    question, = [item for item in rows if item.get("image_count")]
    assert "image_previews" not in question and ref not in str(rows)
    assert detail(app, run.name, question["id"])["image_previews"] == first["image_previews"]
    (run / ref).write_bytes(b"corrupt")
    broken = detail(app, run.name, question["id"])
    assert broken["image_previews"] == [None] and broken["text"] == messages[0]["content"]


def test_final_images_come_from_verified_artifacts_without_changing_the_training_record(workflow):
    app, run = workflow
    folder = run / "artifacts"
    ref = _question_image(folder, "jpeg")
    record = {"images": [ref], "messages": [
        {"role": "user", "content": "<image>\nWhich color?"}, {"role": "assistant", "content": "Blue."}]}
    (folder / "sft.jsonl").write_text(json.dumps(record) + "\n", encoding="utf8")
    atomic_json(folder / "sft.records.json", [{**record, "status": "eligible"}])
    files = {name: sha256((folder / name).read_bytes()).hexdigest()
             for name in [ref, "sft.jsonl", "sft.records.json"]}
    atomic_json(folder / "manifest.json", {"status": "complete", "sha256": files,
                "counts": {"sft": 1}, "visual_sft_version": 1})
    page = published_record(app, run.name, {"counts": {"sft": 1}}, {})
    assert page["record"] == record
    assert _image_size(page["image_previews"][0]) == (1280, 640)
    with pytest.raises(ValueError, match="artifact_not_listed"):
        app.artifact_image(run.name, "images/" + "0" * 64 + ".png")
    (folder / ref).write_bytes(b"corrupt")
    with pytest.raises(ValueError):
        app.artifact_image(run.name, ref)


@pytest.mark.parametrize("ref", ["../file.png", "images/../file.png", "https://example.org/file.png",
                                 "file:///example/a.png", "data:image/png;base64,YQ==", 12])
def test_invalid_image_references_cannot_be_read_or_used_as_a_preview(workflow, ref):
    app, run = workflow
    for read in (app.artifact_image, app.visual_source):
        with pytest.raises(ValueError, match="invalid_visual_source"):
            read(run.name, ref)
    record = {"messages": [{"role": "user", "content": "Question"}], "images": [ref]}
    reader = SimpleNamespace(artifact_preview=lambda *args, **kw: [record])
    page = published_record(reader, run.name, {"counts": {"sft": 1}}, {})
    assert page["record"] == record and page["image_previews"] == [None]


@pytest.mark.parametrize("format_name,channel", [("json_schema", "text"), ("json_object", "reasoning")])
def test_structured_wait_is_metadata_until_the_first_real_delta(workflow, format_name, channel):
    from lib.presentation.streamlit.workflow_stream_view import stream_spec

    app, run = workflow
    writer = StreamJournal(run, stage="sft", role="generation", unit="draft", run_attempt=1)
    writer({"type": "start"})
    request_id = writer.row["id"]
    with FileLock(run / ".run.lock"):
        writer({"type": "structured_buffering", "format": "unknown"})
        assert "structured_buffering" not in streams(app, run.name)[0]
        writer({"type": "structured_buffering", "format": format_name})
        snapshot, = streams(app, run.name)
        message = app.conversation(run.name)["items"][-1]
        delta = app.read_stream_delta(run.name, request_id, stage="sft")
        detail, = stream_spec([delta], run.name, "sft", "zh", selected_id=request_id, delta=delta)["rows"]
        assert all(row["structured_buffering"] is True for row in (snapshot, message, detail))
        assert message["text"] == message["reasoning"] == "" and not delta["events"]
    assert "structured_buffering" not in app.read_streams(run.name)[0]
    assert "structured_buffering" not in app.read_stream_delta(run.name, request_id, stage="sft")
    with FileLock(run / ".run.lock"):
        writer({"type": "delta", "channel": channel, "text": "结果"})
        writer({"type": "structured_buffering", "format": format_name})
        delta = app.read_stream_delta(run.name, request_id, stage="sft", offset=delta["next_offset"])
        assert delta["events"] == [{"channel": channel, "text": "结果"}]
        assert all("structured_buffering" not in row for row in (
            streams(app, run.name)[0], app.conversation(run.name)["items"][-1], delta))
    writer.completed()


def test_same_unit_parallel_previews_keep_separate_requests_and_bounded_channels(workflow):
    app, run = workflow
    with FileLock(run / ".run.lock"):
        writers = []
        for text in ('{"answer":"正式回答","system_prompt":"private"}', "开头" + "文" * 1200):
            writer = StreamJournal(run, stage="sft", role="generation", unit="shared", run_attempt=1)
            writers.append(writer)
            writer({"type": "start"})
            writer({"type": "delta", "channel": "text", "text": text})
            writer({"type": "delta", "channel": "reasoning", "text": "开头" + "思" * 1200})
            writer({"type": "response_completed"})
        previews = streams(app, run.name)
        expanded = streams(app, run.name, preview_chars=12000)
        for writer in writers:
            writer.interrupted()
    assert len({row["id"] for row in previews}) == 2
    assert {row["text"] for row in previews} == {"正式回答", "文" * 1200}
    assert all(row["unit"] == "shared" and row["status"] == "active"
               and row["reasoning"] == "思" * 1200 for row in previews)
    assert all(row["truncated"] and row["reasoning_truncated"] for row in previews)
    assert [row["text"] for row in previews if not row["text_truncated"]] == ["正式回答"]
    assert all(not row["truncated"] and row["reasoning_chars"] == 1202 for row in expanded)
    assert {row["text"] for row in expanded} == {"正式回答", "开头" + "文" * 1200}
    assert "private" not in str(previews)


def test_streams_do_not_forward_request_envelopes_or_credentials():
    app = SimpleNamespace(read_streams=lambda run_id: [
        {"id": "first", "status": "completed", "text": '{"role":"system","content":"private"}'},
        {"id": "second", "status": "active", "text": '{"review":{"reason":"核对依据"}}',
         "unit": "transport", "candidate_unit_id": "draft", "reasoning": "Bearer private"},
        {"id": "third", "status": "active", "text": '{"author_session":{"messages":"private',
         "reasoning": "api_key=private"}])
    rows = streams(app, "run")
    assert [row["id"] for row in rows] == ["second", "third", "first"]
    assert (rows[0]["unit"], rows[0]["text"]) == ("draft", "核对依据")
    assert "private" not in str(rows)


def test_waiting_worker_keeps_the_previous_public_plan_until_any_parallel_stream_emits():
    from lib.presentation.streamlit.workflow_monitor import _preview

    streams = [
        {"id": "wait", "status": "active", "stage": "sft"},
        {"id": "parallel", "status": "active", "stage": "sft"},
        {"id": "plan", "status": "completed", "stage": "director",
         "text": json.dumps({"tasks": [{"question": "How many?", "guidance": "private"},
                                       {"role": "developer", "question": "private"},
                                       {"question": "Bearer private"}]})},
    ]
    app = SimpleNamespace(read_streams=lambda _: streams, conversation=lambda *a, **kw: {"items": []})
    run = {"id": "run", "active": True, "status": "running", "updated_at": "", "calls": 1, "stage": "sft"}
    cache = {}
    first = _preview(app, run, cache)
    assert first["request"]["id"] == "wait" and first["previous"]["text"] == "How many?"
    assert "private" not in str(first)
    streams[1]["reasoning"] = "First thought"
    live = _preview(app, run, cache)
    assert live["request"]["reasoning"] == "First thought" and "previous" not in live
    streams[0]["text"] = "Other answer"
    streams[1]["text"] = "Answer"
    assert _preview(app, run, cache)["request"]["text"] == "Answer"


def test_long_thinking_does_not_freeze_the_answer_cursor():
    from lib.presentation.streamlit.workflow_monitor_reader import request_channels

    def replay(run_id, request_id, *, stage, offset):
        field, text = ("reasoning", "r" * 262144) if offset == 0 else ("text", "Visible answer")
        return {"id": request_id, "legacy": False, "offset": offset, "next_offset": offset + 1,
                "events": [{"channel": field, "text": text}], "done": offset == 1, "truncated": False}

    app = SimpleNamespace(read_stream_delta=replay)
    req = request_preview({"id": "long", "stage": "sft", "status": "active", "reasoning_chars": 262145,
                           "text_chars": 14})
    view = request_channels(app, "run", req, {})
    assert view["text"] == "Visible answer"
    assert view["reasoning_truncated"] and len(view["reasoning"]) == 262144


def test_current_answer_is_visible_while_replaying_thoughts_and_never_replaces_newer_deltas():
    from lib.presentation.streamlit.workflow_monitor_reader import request_channels

    def replay(run_id, request_id, *, stage, offset):
        field, text = ("reasoning", "r" * 4000) if offset < 4 else ("text", "Answer continued")
        return {"id": request_id, "legacy": False, "offset": offset, "next_offset": offset + 1,
                "events": [{"channel": field, "text": text}], "done": offset == 4, "truncated": False}

    app, cache = SimpleNamespace(read_stream_delta=replay), {}
    req = request_preview({"id": "long", "stage": "sft", "status": "active", "reasoning_chars": 16000,
                           "text": "Answer"})
    first = request_channels(app, "run", req, cache)
    assert first["text"] == "Answer" and not first["text_truncated"]
    latest = request_channels(app, "run", req, cache)
    assert latest["text"] == "Answer continued" and not latest["text_truncated"]


def test_truncated_json_is_only_projected_after_replaying_its_prefix(workflow):
    from lib.presentation.streamlit.workflow_monitor_reader import request_channels
    app, run = workflow
    raw = json.dumps({"answer": "可见回答", "author_session": "private " * 2000}, ensure_ascii=False)
    writer = StreamJournal(run, stage="sft", role="generation", unit="draft", run_attempt=1)
    writer({"type": "start"})
    writer({"type": "delta", "channel": "reasoning", "text": "单独保留的推理"})
    writer({"type": "delta", "channel": "text", "text": raw})
    writer.completed()
    request, = app.read_streams(run.name)
    preview = request_preview(request, preview_chars=12000)
    assert not preview["text"] and preview["text_truncated"]
    assert preview["reasoning"] == "单独保留的推理" and not preview["reasoning_truncated"]
    assert preview["text_chars"] == len(raw)
    replayed = request_channels(app, run.name, preview, {})
    assert replayed["text"] == "可见回答" and not replayed["truncated"]
    page = history(app, run.name)
    assert "private" not in str(page)
    stream = next(row for row in page["rows"] if row.get("stream_id") == request["id"])
    full = detail(app, run.name, stream["id"])
    assert full["text"] == "可见回答" and not full["truncated"] and "private" not in str(full)


def test_summary_pairs_a_verdict_by_candidate_and_target_and_recovers_a_long_question(workflow):
    app, run = workflow
    folder = run / "stage-results"
    folder.mkdir()
    reviewed = {"id": "one", "messages": [
        {"role": "system", "content": "private"},
        {"role": "user", "content": "材料" * 1200 + "\n\n最后的问题？"},
        {"role": "assistant", "content": "本稿回答", "reasoning_content": "本稿推理"}],
        "review_repair": {"status": "accepted", "grade": "A", "score": 0.9,
                          "verdict": {"reason": "与资料一致"}}}
    other = {"id": "two", "messages": [{"role": "user", "content": "别的问题"},
                                         {"role": "assistant", "content": "另一个回答"}]}
    (folder / "sft.jsonl").write_text("".join(json.dumps(row) + "\n" for row in (reviewed, other)), encoding="utf8")
    (folder / "multiturn.jsonl").write_text(json.dumps({**other, "id": "one"}) + "\n", encoding="utf8")
    preview = summary(app, run.name)
    assert (preview["unit"], preview["stage"]) == ("one", "sft")
    assert (preview["question"], preview["answer"], preview["reasoning"]) == (
        "最后的问题？", "本稿回答", "本稿推理")
    assert (preview["grade"], preview["score"], preview["review"]) == ("A", 0.9, "与资料一致")


def test_unreviewed_candidate_never_inherits_a_neighbouring_question_or_grade():
    items = [{"kind": "user", "unit_id": "other", "stage": "sft", "text": "别的问题"},
             {"kind": "assistant", "unit_id": "new", "stage": "sft", "text": "文" * 1400}]
    preview = summary(SimpleNamespace(conversation=lambda *args, **kwargs: {"items": items}), "run")
    assert preview["answer"] == "文" * 1000 and not preview["question"]
    assert preview["score"] is None and not preview["grade"] and not preview["decision"]


def test_unavailable_run_and_empty_history_have_no_invented_sample(workflow):
    app, run = workflow
    empty = summary(app, run.name)
    assert not any(empty.values())
    assert summary(app, "b" * 32) == empty
    assert streams(app, "b" * 32) == []
    assert history(app, "b" * 32)["unavailable"]
    assert detail(app, run.name, "missing-item") is None


def test_repaired_grade_uses_revised_answer_and_all_paragraphs_of_the_followup(workflow):
    app, run = workflow
    folder = run / "stage-results"
    folder.mkdir()
    question = "前文\n\n用户消息：\n另一个对照没数值。\n\n这个差值要写吗？"
    user = {"role": "user", "content": question}
    draft = {"id": "draft", "messages": [user, {"role": "assistant", "content": "首稿"}]}
    revision = {"id": "revised", "reviewed_first_draft": {"record": draft},
                "messages": [user, {"role": "assistant", "content": "修订后", "reasoning_content": "复算依据"}],
                "review_repair": {"status": "accepted", "grade": "A", "verdict": {"reason": "差值已改正"}}}
    (folder / "sft.jsonl").write_text(json.dumps(revision) + "\n", encoding="utf8")
    preview = summary(app, run.name)
    assert preview["revised"] and preview["question"] == "另一个对照没数值。\n\n这个差值要写吗？"
    assert (preview["answer"], preview["reasoning"], preview["grade"]) == ("修订后", "复算依据", "A")
    assert preview["ids"]["answer"] == preview["ids"]["question"]
    revised = detail(app, run.name, preview["ids"]["question"])
    assert revised["question"] == question and revised["text"] == "修订后"
    assert "首稿" in [item["text"] for item in app.conversation(run.name)["items"]]


def test_followup_recovers_its_own_opening_and_full_reasoning_without_a_separate_sft_record(workflow):
    from lib.presentation.streamlit.workflow_monitor_reader import read_pane
    app, run = workflow
    folder = run / "stage-results"
    folder.mkdir()
    reasoning = "核对初始条件。" * 400 + "首轮推理末尾"
    dialogue = {"id": "followup", "sft_followup": {"version": 1, "opening_id": "original-sft"},
                "messages": [{"role": "user", "content": "检查前先做什么？"},
                             {"role": "assistant", "content": "先断电。", "reasoning_content": reasoning},
                             {"role": "user", "content": "接下来呢？"},
                             {"role": "assistant", "content": "确认断电。", "reasoning_content": "再次核对。"}],
                "review_repair": {"status": "accepted", "grade": "A", "verdict": {"reason": "整段已核对"}}}
    other = {"id": "another", "messages": [{"role": "user", "content": "别的问题"},
                                           {"role": "assistant", "content": "别的回答"}],
             "review_repair": {"status": "rejected", "verdict": {"reason": "别的评语"}}}
    # A batch with more verdicts than a page must still show the opening.
    neighbours = [dict(other, id=f"another-{i:03d}") for i in range(90)]
    (folder / "multiturn.jsonl").write_text(
        "".join(json.dumps(row) + "\n" for row in [*neighbours, dialogue]), encoding="utf8")
    sample = summary(app, run.name)
    first, second = sample["turns"]
    assert (sample["unit"], sample["grade"], sample["review"]) == ("followup", "A", "整段已核对")
    assert (first["question"], first["answer"]) == ("检查前先做什么？", "先断电。")
    assert (second["question"], second["answer"], second["reasoning"]) == ("接下来呢？", "确认断电。", "再次核对。")
    assert "reasoning" in first["truncated_fields"]
    pane = {"run": {"id": run.name}, "sample": sample}
    full = read_pane(app, {}, pane, "message", first["ids"]["reasoning"])["item"]
    assert (full["text"], full["reasoning"]) == ("先断电。", reasoning)


def test_changed_dialogue_id_only_marks_the_edited_turn_and_keeps_other_answers(workflow):
    app, run = workflow
    folder = run / "stage-results"
    folder.mkdir()
    messages = [{"role": "system", "content": "内部要求"},
                {"role": "user", "content": "首问"}, {"role": "assistant", "content": "首答"},
                {"role": "user", "content": "追问"},
                {"role": "assistant", "content": "", "tool_calls": [
                    {"id": "lookup", "function": {"name": "search_source", "arguments": "{}"}}]},
                {"role": "tool", "tool_call_id": "lookup", "content": "内部回执"},
                {"role": "assistant", "content": "旧答", "reasoning_content": "旧依据"},
                {"role": "user", "content": "末问"}, {"role": "assistant", "content": "末答"}]
    revision = {"id": "new", "reviewed_first_draft": {"record": {"id": "old", "messages": messages}},
                "messages": [*messages[:6], {"role": "assistant", "content": "新答", "reasoning_content": "新依据"},
                             *messages[7:]],
                "native_generation": {"author_session": {"messages": [{"role": "user", "content": "内部示例"}]}},
                "review_repair": {"status": "accepted", "grade": "A"}}
    (folder / "multiturn.jsonl").write_text(json.dumps(revision) + "\n", encoding="utf8")
    sample = summary(app, run.name)
    assert sample["unit"] == "new"
    assert [(turn["question"], turn["answer"], turn["revised"]) for turn in sample["turns"]] == [
        ("首问", "首答", False), ("追问", "新答", True), ("末问", "末答", False)]
    assert sample["turns"][1]["reasoning"] == "新依据" and "内部" not in str(sample["turns"])


def test_monitor_follows_real_history_cursor_to_earlier_turns(workflow):
    from lib.presentation.streamlit.workflow_monitor_reader import read_pane
    app, run = workflow
    folder = run / "stage-results"
    folder.mkdir()
    turns = [{"role": role, "content": f"{role} {number}"} for number in range(24)
             for role in ("user", "assistant")]
    (folder / "multiturn.jsonl").write_text(json.dumps({"id": "one", "messages": turns}) + "\n", encoding="utf8")
    preview = summary(app, run.name)
    assert [turn["question"] for turn in preview["turns"]] == [f"user {number}" for number in range(24)]
    recent = history(app, run.name)
    assert recent["before"] and recent["rows"][-1]["text"] == "assistant 23"
    earlier = history(app, run.name, before=recent["before"])
    assert earlier["before"] is None
    state, pane = {}, {"run": {"id": run.name}}
    assert read_pane(app, state, pane, "older") is None
    assert read_pane(app, state, pane, "history")["page"]["rows"] == recent["rows"]
    assert read_pane(app, state, pane, "older")["page"]["rows"] == earlier["rows"]
    assert read_pane(app, state, pane, "message", recent["rows"][-1]["id"]) is None
    assert read_pane(app, state, pane, "newer")["page"]["rows"] == recent["rows"]
    rows = earlier["rows"] + recent["rows"]
    assert [row["text"] for row in rows if row["kind"] != "task"] == [turn["content"] for turn in turns]
    assert len({row["id"] for row in rows}) == len(rows)


def test_summary_expands_the_original_author_and_reviewer_independently(workflow):
    app, run = workflow
    folder = run / "stage-results"
    folder.mkdir()
    long = {key: key * 1800 + "末尾" for key in ("问", "答", "思", "评", "审")}
    record = {"id": "one", "messages": [{"role": "user", "content": long["问"]},
              {"role": "assistant", "content": long["答"], "reasoning_content": long["思"]}],
              "review_observation": {"response_details": {"reasoning_content": long["审"]}},
              "review_repair": {"status": "accepted", "score": 0, "grade": "B",
                                "verdict": {"reason": long["评"], "scores": {"correctness": 5}},
                                "attempts": [{"internal": "private"}]}}
    (folder / "sft.jsonl").write_text(json.dumps(record) + "\n", encoding="utf8")
    sample = summary(app, run.name)
    assert sample["truncated"] and set(sample["truncated_fields"]) == {
        "question", "answer", "reasoning", "review", "review_reasoning"}
    ids = sample["ids"]
    assert ids["answer"] == ids["reasoning"] != ids["review"]
    assert ids["review"] == ids["review_reasoning"] == ids["scores"] == ids["score"]
    assert sample["scores"] == {"correctness": 5}
    question, author, verdict = [detail(app, run.name, ids[key]) for key in ("question", "answer", "review")]
    assert question["text"] == long["问"] and not question["truncated"]
    assert (author["text"], author["reasoning"]) == (long["答"], long["思"])
    assert (verdict["text"], verdict["reasoning"]) == (long["评"], long["审"])
    assert not verdict["truncated"] and "private" not in str(verdict)


def test_tool_arguments_are_never_used_as_assistant_or_review_text():
    item = {"id": "request", "kind": "review", "channel": "tool_call", "tool": "submit_guided_review",
            "content": "", "text": "submit_guided_review · private", "detail": "private",
            "reasoning": "已复算"}
    app = SimpleNamespace(conversation=lambda *args, **kwargs: {"items": [item]})
    row = detail(app, "run", "request")
    assert not row["text"] and row["reasoning"] == "已复算" and "private" not in str(row)
    assert detail(app, "run", "other-request") is None


def test_watch_filter_distinguishes_delegation_from_a_worker_or_past_read():
    from lib.presentation.streamlit.workflow_monitor import visible_page
    from lib.presentation.streamlit.workflow_monitor_data import active_watchers

    watching = dict(actor="reader", parent_actor="lead", action="runs.supervise", status="running")
    others = [dict(watching, status="completed"), dict(watching, status="interrupted"),
              dict(watching, action="runs.execute"), dict(watching, parent_actor="")]
    assert not active_watchers(others, active=True)
    assert not active_watchers([watching], active=False)
    names = active_watchers([watching, *others, watching], active=True)
    assert names == ["reader"]
    rows = [dict(id="a", status="active"), dict(id="b", status="active", watchers=names)]
    choice = dict(page=0, pins=["a"], order=[], filter="watching", query="Reader")
    page, counts, matches, _ = visible_page(rows, choice, 2)
    assert page == rows[1:] and matches == counts["watching"] == 1 and counts["active"] == 2


def test_monitor_keeps_live_positions_across_updates_and_honours_pin_filter_and_page():
    from lib.presentation.streamlit.workflow_monitor import visible_page

    state = dict(page=0, pins=[], order=[], filter="all", query="")
    rows = [dict(id=name, status="active") for name in ("a", "b", "c")]
    rows.append(dict(id="d", status="cancelled"))
    visible_page(rows, state, 2)
    page, counts, matches, pages = visible_page(rows[::-1], state, 2)
    assert [row["id"] for row in page] == ["a", "b"]
    assert (matches, pages, counts["active"], counts["attention"], counts["cancelled"]) == (4, 2, 3, 0, 1)
    state.update(pins=["d"])
    assert [r["id"] for r in visible_page(rows, state, 2)[0]] == ["d", "a"]
    state.update(page=1, filter="active", query="B")
    assert visible_page(rows, state, 2)[0] == [rows[1]] and state["page"] == 0
    rows.extend([dict(id="e", status="needs_attention"), dict(id="f", status="failed")])
    state.update(query="", filter="attention")
    selected, counts, _, _ = visible_page(rows, state, 2)
    assert [r["id"] for r in selected] == ["e"] and counts["errors"] == 1


def test_monitor_watch_is_an_exact_scope_and_link_changes_clear_detail(monkeypatch):
    from lib.presentation.streamlit import workflow_monitor as monitor

    first, other = "a" * 32, "b" * 32
    reads = []
    runs = [dict(id=first, status="running", task_group="Main", name="Batch", targets=["sft"],
                 production={"goals": {"sft": {"goal": 1000, "eligible": 94}}}),
            dict(id=other, status="running", task_group="Main", name=first, targets=["sft"])]
    app = SimpleNamespace(task_runs=lambda: runs, is_active=lambda rid: reads.append(rid) or True,
                          read_streams=lambda rid: reads.append(rid) or [],
                          activity=lambda rid: reads.append(rid) or [])
    ui = SimpleNamespace(session_state={"ws": "ws", "nav": "工作监看"}, query_params={"watch": first})
    monkeypatch.setattr(monitor, "st", ui)
    state = monitor._grid_state("ws")
    state["view"] = view = monitor._snapshot(app, state)
    assert view["counts"]["all"] == view["counts"]["active"] == view["matches"] == 1
    assert view["panes"][0]["run"]["production"] == {"eligible": 94, "target": 1000}
    assert view["groups"] == [] and view["query"] == "" and set(reads) == {first}
    ui.session_state["widget"] = dict(action="process", watch=first, scope="", value=first)
    monitor._action(app, "ws", "widget", state)
    assert ui.session_state["monitor-detail:ws"] == (first, "", "")
    state["tasks"].update(query="old", filter="errors")
    ui.query_params["watch"] = other
    state = monitor._grid_state("ws")
    assert "monitor-detail:ws" not in ui.session_state
    assert monitor._snapshot(app, state)["panes"][0]["id"] == other
    ui.query_params["watch"] = "c" * 32
    assert monitor._snapshot(app, monitor._grid_state("ws"))["counts"]["all"] == 0


def test_monitor_group_filters_before_status_counts_and_resets_search(monkeypatch):
    from lib.presentation.streamlit import workflow_monitor as monitor

    rows = [dict(id=str(i), targets=["sft"], name="Batch", task_group="Main" if i < 4 else "Other",
                 status=status, attention_kind="manual" if status == "needs_attention" else "")
            for i, status in enumerate(["queued", "needs_attention", "failed", "cancelled", "completed"])]
    app = SimpleNamespace(task_runs=lambda: rows, is_active=lambda _: False)
    ui = SimpleNamespace(session_state={"ws": "ws", "nav": "工作监看"}, query_params={})
    monkeypatch.setattr(monitor, "st", ui)
    state = monitor._grid_state("ws")
    state["tasks"].update(query="old", filter="completed")
    state["view"] = monitor._snapshot(app, state)
    ui.session_state["widget"] = dict(scope="", action="group", value="Main")
    monitor._action(app, "ws", "widget", state)
    view = monitor._snapshot(app, state)
    assert view["group"] == "Main" and view["matches"] == view["counts"]["all"] == 4
    assert view["counts"]["completed"] == 0
    assert all(view["counts"][key] == 1 for key in ("active", "attention", "errors", "cancelled"))
    assert next(p["run"] for p in view["panes"] if p["id"] == "1")["status_label"] == "待人工审核"


@pytest.mark.parametrize("action", ["manage", "all_runs"])
def test_monitor_returns_to_all_or_opens_the_watched_run(monkeypatch, action):
    from lib.presentation.streamlit import task_management_page as management, workflow_monitor as monitor

    class Rerun(Exception):
        pass

    def rerun():
        raise Rerun

    rid = "a" * 32
    ui = SimpleNamespace(session_state={"ws": "ws", "nav": "工作监看"}, rerun=rerun,
                         query_params={"watch": rid, "page": "工作监看"})
    monkeypatch.setattr(monitor, "st", ui)
    monkeypatch.setattr(management, "st", ui)
    state = monitor._grid_state("ws")
    state.update(view={"scope": "", "counts": {"all": 1}}, paused=True)
    ui.session_state["widget"] = dict(scope="", watch=rid, action=action)
    monitor._action(None, "ws", "widget", state)
    destinations = []
    with pytest.raises(Rerun):
        monitor._grid.__wrapped__(None, "ws", destinations.append)
    assert "watch" not in ui.query_params
    if action == "manage":
        assert destinations == ["任务管理"]
        assert ui.session_state["task-center-run:ws"] == ui.session_state["task-center-locate:ws"] == rid
    else:
        assert not destinations and not monitor._grid_state("ws")["watch"]
