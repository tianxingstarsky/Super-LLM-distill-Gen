"""Monitor summaries use the same persisted records as the full task inspector."""
import json
from types import SimpleNamespace

import pytest
from filelock import FileLock

from lib.bootstrap.workflows import workflow_application
from lib.infrastructure.workflow_stream_journal import StreamJournal
from lib.io_utils import atomic_json
from lib.presentation.streamlit.workflow_monitor_data import (
    inventory, publication_info, published_record, streams, summary,
)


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
    app = SimpleNamespace(task_runs=lambda: runs, is_active=lambda value: value in {"live", "old"})
    cards = inventory(app)
    assert [(row["id"], row["status"]) for row in cards] == [
        ("live", "running"), ("old", "running"), ("queued", "queued"), ("stale", "interrupted")]
    assert [row["active"] for row in cards] == [True, True, False, False]
    assert (cards[0]["stage"], cards[0]["done"], cards[0]["total"], cards[0]["calls"]) == ("sft", 1, 3, 5)


@pytest.fixture
def workflow(tmp_path):
    run = tmp_path / "workflows" / ("a" * 32)
    run.mkdir(parents=True)
    atomic_json(run / "state.json", {"attempt": 1})
    atomic_json(run / "recipe.json", {"brief": "任务目标", "node_prompt_system": "private"})
    return workflow_application(tmp_path, tmp_path), run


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
        for writer in writers:
            writer.interrupted()
    assert len({row["id"] for row in previews}) == 2
    assert {row["text"] for row in previews} == {"正式回答", "文" * 1200}
    assert all(row["unit"] == "shared" and row["status"] == "active"
               and row["reasoning"] == "思" * 1200 for row in previews)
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
    assert "首稿" in [item["text"] for item in app.conversation(run.name)["items"]]


def test_monitor_keeps_live_positions_across_updates_and_honours_pin_filter_and_page():
    from lib.presentation.streamlit.workflow_monitor import visible_page

    state = dict(page=0, pins=[], order=[], filter="all", query="")
    rows = [dict(id=name, status="active") for name in ("a", "b", "c")]
    rows.append(dict(id="d", status="cancelled"))
    visible_page(rows, state, 2)
    page, counts, matches, pages = visible_page(rows[::-1], state, 2)
    assert [row["id"] for row in page] == ["a", "b"]
    assert (matches, pages, counts["active"], counts["attention"]) == (4, 2, 3, 1)
    state.update(pins=["d"])
    assert [r["id"] for r in visible_page(rows, state, 2)[0]] == ["d", "a"]
    state.update(page=1, filter="active", query="B")
    assert visible_page(rows, state, 2)[0] == [rows[1]] and state["page"] == 0
