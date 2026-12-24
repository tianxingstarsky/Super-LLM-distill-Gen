"""Recorded tools remain immutable; the one author is neither replay nor judge."""
from copy import deepcopy
import json
from types import SimpleNamespace

import pytest

from lib.contexts.workflows.application.optimize_recorded_agent import OptimizeRecordedAgent
from lib.contexts.workflows.domain.agent_trajectory_optimization import (
    AGENT_OPTIMIZATION_TOOL, agent_optimization_input, apply_agent_optimization,
    recorded_action_pairs, recorded_edit_readbacks, recorded_agent_issue, valid_agent_optimization_record,
)
from lib.contexts.workflows.domain.production_rounds import quality_assessment_valid
from lib.contexts.workflows.infrastructure.google_reasoning_bank import recorded_episode
from lib.infrastructure import training_workflow as engine


@pytest.fixture(scope="session", autouse=True)
def mock_llm_server():
    yield  # All author/model/memory ports below are in-memory protocol fixtures.


def unit():
    return {"id": "one", "source_id": "source", "kind": "conversation", "status": "ready", "tools": [], "messages": [
        {"role": "system", "content": ""}, {"role": "user", "content": "查询这个订单的状态。"},
        {"role": "assistant", "content": None, "reasoning_content": "先按原记录查询。", "tool_calls": [{
            "id": "call-a", "type": "function", "function": {"name": "external_order_lookup", "arguments": '{"id":"one"}'}}]},
        {"role": "tool", "tool_call_id": "call-a", "content": '{"status":"pending"}'},
        {"role": "assistant", "content": "订单仍在处理中。", "reasoning_content": "结论取决于刚才查询的结果。需要保留原条件。"}]}


def submission(**updates):
    patch = {"status": "unchanged", "edits": [], "missing_reasoning": "", "issues": [], "flow_suggestions": []}
    patch.update(updates)
    return {"role": "assistant", "content": "", "reasoning_content": "编辑器自己的原生思考，不能代替源推理。",
        "tool_calls": [{"id": "edit", "type": "function", "function": {
            "name": AGENT_OPTIMIZATION_TOOL, "arguments": json.dumps(patch, ensure_ascii=False)}}]}


def test_local_edit_keeps_answer_every_tool_byte_and_source_reasoning():
    original = unit()
    saved = deepcopy(original)
    response = submission(status="edited", edits=[{"old_text": "刚才查询", "new_text": "本轮已记录查询"}],
        flow_suggestions=[{"description": "新的查询策略需要另行验证。", "message_indexes": [2, 3]}])
    messages, receipt = apply_agent_optimization(original, agent_optimization_input(original), response)
    assert original == saved
    assert messages[:-1] == original["messages"][:-1]
    assert messages[-1]["content"] == original["messages"][-1]["content"]
    assert messages[-1]["reasoning_content"] == "结论取决于本轮已记录查询的结果。需要保留原条件。"
    assert receipt["semantic_status"] == "not_assessed" and receipt["source_outcome"] == "unknown"
    assert receipt["flow_suggestions"][0]["status"] == "requires_verification"
    assert receipt["flow_suggestions"][0]["executed"] is False
    assert response["reasoning_content"] not in messages[-1]["reasoning_content"]


def test_cli_audit_pairs_parallel_observations_without_promoting_output_to_success():
    from lib.contexts.workflows.api import inspect_cli_trajectory

    def shell(identifier, command):
        return {"id": identifier, "function": {"name": "shell", "arguments": json.dumps({"command": command})}}

    source = {"messages": [
        {"role": "user", "content": "核对测试"},
        {"role": "assistant", "tool_calls": [shell("a", "suite"), shell("b", "info")]},
        {"role": "tool", "tool_call_id": "b", "content": '{"command":"info","output":"","exit_code":0}'},
        {"role": "tool", "tool_call_id": "a", "content": "Tests: 1 failed, 4 total", "is_error": False},
        {"role": "assistant", "tool_calls": [shell("c", "suite")]},
        {"role": "tool", "tool_call_id": "c", "content": "retry", "exit_code": 0},
        {"role": "user", "content": "另一个项目再测一次"},
        {"role": "assistant", "tool_calls": [shell("d", "suite")]},
        {"role": "tool", "tool_call_id": "d", "content": "ok", "exitCode": 1},
    ]}
    report = inspect_cli_trajectory(source)
    assert report["trajectory"] == dict(user_turns=2, assistant_turns=3, tool_calls=4, tool_results=4)
    partial = inspect_cli_trajectory({"messages": source["messages"][2:]})
    assert partial["status"] == "invalid" and not partial["events"]
    assert partial["trajectory"] == dict(user_turns=1, assistant_turns=2, tool_calls=2, tool_results=4)
    b, a, c, d = report["events"]
    assert b["tool_call_id"] == "b" and b["state"] == "zero_exit"
    assert a["state"] == "unknown" and a["log_lines"] == [1]
    assert c["same_request_after"] == 3 and "same_request_after" not in d
    assert report["source_outcome"] == "unknown" and not report["has_final_response"]
    assert recorded_agent_issue(source) == "recorded_agent_completed_answer_required"
    source["messages"][8]["exit_code"] = 0
    assert inspect_cli_trajectory(source)["events"][-1]["state"] == "conflict"


def test_cli_coaching_targets_prior_protocol_narration_without_its_future_result():
    from lib.contexts.workflows.api import inspect_cli_trajectory

    source = unit()
    action = source["messages"][2]
    action["tool_calls"][0]["function"].update(name="bash", arguments='{"command":"lookup one"}')
    action["reasoning_content"] = "查一下状态。\nThe system prompt says to avoid writes. 保留原始订单。"
    finding, = inspect_cli_trajectory(source)["reasoning_findings"]
    assert finding["message_index"] == 2 and finding["refs"] == ["R2"]
    calls = []

    def edit(unit, payload, experience):
        calls.append(payload)
        return {"assistant": submission(status="edited", edits=[
            {"old_text": "The system prompt says to avoid writes.", "new_text": "状态查询只需读取。"}])}

    port = SimpleNamespace(select_experience=lambda *_: {}, edit_turn=edit, record_observation=lambda *_: {})
    row, = OptimizeRecordedAgent(port, coaching_version=4).execute(source)
    sent, = calls
    assert sent["history"] == source["messages"][:2] and sent["recorded_response"] == action
    assert sent["reasoning_issue"] == finding and sent["action_pairs"] == sent["cli_events"] == []
    assert row["messages"][3:] == source["messages"][3:] and valid_agent_optimization_record(row)
    assert inspect_cli_trajectory(row)["reasoning_findings"] == []


def test_cli_issue_binds_only_selected_answer_and_preserves_earlier_cli_evidence():
    from lib.contexts.workflows.domain.cli_trajectory import index_cli_turn

    source = unit()
    source["messages"][2]["tool_calls"][0]["function"].update(name="bash", arguments='{"command":"test"}')
    source["messages"][3]["content"] = '{"command":"test","exit_code":1,"output":"failure"}'
    source["messages"][4]["content"] = "检查结束。\n全部通过。"
    assert "cli_events" not in index_cli_turn(agent_optimization_input(source, message_index=2))
    payload = index_cli_turn(agent_optimization_input(source))
    assert payload["cli_events"][0]["state"] == "nonzero_exit"
    issue = {"quote": "A2", "reason": "上次命令返回 1，尚未复验。"}
    with pytest.raises(ValueError, match="requires_repair"):
        apply_agent_optimization(source, payload, submission(issues=[issue]))
    with pytest.raises(ValueError, match="invalid_schema"):
        apply_agent_optimization(source, payload, submission(status="needs_content_repair",
            issues=[dict(issue, quote="A3")]))
    messages, receipt = apply_agent_optimization(source, payload,
        submission(status="needs_content_repair", issues=[issue]))
    assert messages == source["messages"] and receipt["issues"][0]["quote"] == "全部通过。"


@pytest.mark.parametrize("updates,error", [
    ({"final_answer": "新的错误答案"}, "invalid_schema"),
    ({"flow_suggestions": [{"description": "引用不存在的未来观察", "message_indexes": [5]}]}, "future_reference"),
    ({"status": "edited", "edits": [{"old_text": "结论取决于刚才查询的结果。需要保留原条件。", "new_text": "整段替换"}]}, "full_rewrite_forbidden"),
])
def test_forbidden_mutations_and_whole_rewrite_fail_atomically(updates, error):
    source = unit()
    saved = deepcopy(source)
    with pytest.raises(ValueError, match=error):
        apply_agent_optimization(source, agent_optimization_input(source), submission(**updates))
    assert source == saved


def test_missing_reasoning_only_explicit_fill_and_direct_exclude_makes_no_calls():
    source = unit()
    source["messages"][-1].pop("reasoning_content")
    source.pop("status")  # Direct application callers must receive the same exclude policy.
    response = submission(status="edited", missing_reasoning="记录中的查询结果表明订单还在处理中。")
    with pytest.raises(ValueError, match="missing_reasoning_policy"):
        apply_agent_optimization(source, agent_optimization_input(source), response)
    payload = agent_optimization_input(source, {"version": 3, "mode": "fill_missing"})
    messages, receipt = apply_agent_optimization(source, payload, response)
    assert messages[-1]["reasoning_content"] == "记录中的查询结果表明订单还在处理中。"
    assert receipt["reasoning_origin"] == "synthetic_explanation"
    rows = OptimizeRecordedAgent(object(), {"version": 3, "mode": "exclude"}).execute(source)
    assert rows[0]["status"] == "skipped" and rows[0]["reason"] == "conversation_reasoning_missing"


def test_source_protocol_accepts_unknown_tools_long_observations_and_rejects_bad_pairing():
    source = unit()
    source["messages"][3]["content"] = "记录中的长观察。" * 20000
    assert recorded_agent_issue(source) is None
    source["messages"][3]["tool_call_id"] = "future-call"
    assert recorded_agent_issue(source) == "recorded_agent_unpaired_tool_observation"


def test_edit_evidence_binds_exact_lines_to_later_read_even_when_parallel_returns_are_reversed():
    def action(identifier, name, **params):
        return {"id": identifier, "function": {"name": name, "arguments": json.dumps({"filePath": "a", **params})}}

    response = "<path>a</path>\n<type>file</type>\n<content>\n62: ops=:?\n63: punct=.;\n</content>"
    source = unit()
    source["messages"][2:4] = [
        {"role": "assistant", "tool_calls": [action("write", "edit", oldString="ops=?\npunct=.:;",
                                                    newString="ops=:?\npunct=.;")]},
        {"role": "tool", "tool_call_id": "write", "content": "Applied."},
        {"role": "assistant", "tool_calls": [action("other", "read", filePath="b"), action("file", "read")]},
        {"role": "tool", "tool_call_id": "file", "content": response},
        {"role": "tool", "tool_call_id": "other", "content": response},
    ]
    prefix = agent_optimization_input(source, message_index=4)["history"]
    assert not recorded_edit_readbacks(prefix, recorded_action_pairs(prefix))
    history = agent_optimization_input(source)["history"]
    pairs = recorded_action_pairs(history)
    assert recorded_edit_readbacks(history, pairs) == [{"edit_action": 2, "edit_id": "write",
            "read_observation": 5, "matched": "newString", "lines": [62, 63]}]
    answer = "Before `punct=.:;`\nAfter `punct=.;`"
    match, = recorded_edit_readbacks(history, pairs, answer=answer)
    assert match["also_in_answer"] == [{"answer_line": 2, "literal": "punct=.;"}]
    history[5]["content"] = response.replace("63:", "64:")
    assert not recorded_edit_readbacks(history, pairs)


def test_author_commentary_stays_in_receipt_and_never_substitutes_for_a_valid_patch():
    message = submission(status="edited", edits=[{"old_text": "刚才查询", "new_text": "本次查询"}])
    message["content"] = "This is editor commentary, not a sample."
    port = SimpleNamespace(select_experience=lambda *_: {}, edit_turn=lambda *_: {"assistant": message},
                           record_observation=lambda *_: {})
    optimizer = OptimizeRecordedAgent(port, coaching_version=3)
    row, = optimizer.execute(unit())
    assert row["status"] == "eligible" and valid_agent_optimization_record(row)
    assert row["agent_optimization"]["author_response"]["assistant"] == message
    assert message["content"] not in json.dumps(row["messages"])
    assert OptimizeRecordedAgent(port).execute(unit())[0]["status"] == "needs_attention"
    message["tool_calls"] = []
    assert optimizer.execute(unit())[0]["status"] == "needs_attention"


def test_visual_guidance_uses_actual_frame_and_cannot_cross_versions_or_leak_into_earlier_steps(tmp_path):
    from hashlib import sha256
    from PIL import Image
    from lib.contexts.workflows.infrastructure.agent_render_advice import bound_author_image, inspect_agent_render

    original = unit()
    svg = '<svg xmlns="http://www.w3.org/2000/svg"><text fill="white">甲</text></svg>'
    original["messages"][-1]["content"] = svg
    frame = tmp_path / "frame.png"
    Image.new("RGB", (16, 16), "white").save(frame)
    requests = []
    observations = {"preserve": [], "defects": [{"location": "左上", "observed": "字不可读",
        "impact": "读不到标题", "change": "调整已有标题颜色", "recheck": "检查对比度"}], "unverified": []}

    def request(body):
        requests.append(body)
        return {"model": "local", "choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [
            {"function": {"name": "submit_visual_advice", "arguments": json.dumps(observations)}}]}}]}

    endpoint = SimpleNamespace(http=lambda _: {"modalities": {"vision": True}}, root="local", model="local",
                               cap=32768, request=request)
    options = dict(directory=tmp_path, image=frame.name, output=tmp_path / "reviews", kind="graphic",
                   artifact_sha256=sha256(svg.encode()).hexdigest(), image_sha256=sha256(frame.read_bytes()).hexdigest())
    advice = inspect_agent_render(endpoint, original, **options)
    assert inspect_agent_render(endpoint, original, **options) == advice and len(requests) == 1
    # Strata maps Qwen's high setting to xhigh, including visual tool calls.
    assert requests[0]["chat_template_kwargs"] == {"reasoning_effort": "high"}
    view = requests[0]["messages"][-1]["content"]
    assert '"text": "甲"' in view[0]["text"] and view[1]["image_url"]["url"].startswith("data:image/png;")
    assert "pending" not in view[0]["text"]
    study = {"question": "inspect a separate poster", "explanation": "example-only scenery",
             "image": "unrelated.png", "criterion": "Check contact points"}
    inspection = {"sha256": options["artifact_sha256"], "png_sha256": options["image_sha256"],
                  "labels": [{"text": "甲", "contrast": {"weakPixels": 179}}]}
    studied = inspect_agent_render(endpoint, original, **options, studies=[study], inspection=inspection)
    context = json.dumps(requests[-1]["messages"])
    assert studied["study_count"] == 1 and studied["request_sha256"] != advice["request_sha256"]
    assert "Check contact points" in context and "weakPixels" in context
    assert "example-only scenery" not in context and context.count("data:image/") == 1
    from lib.contexts.workflows.infrastructure.agent_render_advice import visual_study_dialogue
    example = {**study, "image": frame.name, "image_sha256": options["image_sha256"]}
    question, explanation = visual_study_dialogue(tmp_path, [example])
    assert question["content"][1] == view[1] and explanation["content"] == study["explanation"]
    with pytest.raises(ValueError, match="image_mismatch"):
        visual_study_dialogue(tmp_path, [{**example, "image_sha256": "stale"}])
    with pytest.raises(ValueError, match="inspection_mismatch"):
        inspect_agent_render(endpoint, original, **options, inspection={**inspection, "png_sha256": "old"})
    payloads = []
    port = SimpleNamespace(select_experience=lambda *_: {}, record_observation=lambda *_: {},
        edit_turn=lambda _, payload, __: payloads.append(payload) or {"assistant": submission()})
    author = OptimizeRecordedAgent(port)
    row, = author.execute(original, visual_advice=advice)
    assert row["reason"] == "agent_visible_defect_reported" and row["messages"] == original["messages"]
    assert payloads[0]["visual_advice"] == observations
    client = SimpleNamespace(base_url="http://localhost:8080/v1", model="local")
    assert bound_author_image(client, tmp_path, frame.name, payloads[0]) == view[1]["image_url"]["url"]
    with pytest.raises(ValueError, match="frame_required"):
        bound_author_image(client, None, None, payloads[0])
    Image.new("RGB", (16, 16), "black").save(frame)
    with pytest.raises(ValueError, match="image_mismatch"):
        bound_author_image(client, tmp_path, frame.name, payloads[0])
    assert author.execute(original, message_index=2, visual_advice=advice)[0]["status"] == "quarantined"
    original["messages"][-1]["content"] = svg.replace("white", "black")
    assert author.execute(original, visual_advice=advice)[0]["status"] == "quarantined"
    assert len(payloads) == 1
    with pytest.raises(ValueError, match="artifact_mismatch"):
        inspect_agent_render(endpoint, original, **options)


def test_motion_review_preserves_frame_order_detail_and_editor_pixels(tmp_path):
    from hashlib import sha256
    from PIL import Image
    from lib.contexts.workflows.infrastructure.agent_render_advice import (
        attach_render_views, bound_author_image, inspect_agent_render,
    )

    original = unit()
    artifact = sha256(original["messages"][-1]["content"].encode()).hexdigest()
    frames = []
    for i, color in enumerate(("white", "black", "white")):
        file = tmp_path / f"host-{i}.png"
        Image.new("RGB", (16, 16), color).save(file)
        frames.append(dict(artifact_sha256=artifact, image=file.name,
                           image_sha256=sha256(file.read_bytes()).hexdigest(), time_ms=i * 500))
    frames[1]["detail"] = dict(frames[0], region="hinge")
    requests = []

    def request(body):
        requests.append(body)
        findings = dict(preserve=["base"], defects=[], unverified=["speed"])
        call = dict(function=dict(name="submit_visual_advice", arguments=json.dumps(findings)))
        return dict(model="local", choices=[dict(finish_reason="tool_calls", message=dict(tool_calls=[call]))])

    endpoint = SimpleNamespace(http=lambda _: {"modalities": {"vision": True}}, root="local",
                               model="local", cap=32768, request=request, base_url="http://localhost")
    options = dict(directory=tmp_path, image=frames[0]["image"], output=tmp_path / "reviews",
                   artifact_sha256=artifact, image_sha256=frames[0]["image_sha256"], kind="motion_3d")
    advice = inspect_agent_render(endpoint, original, frames=frames, **options)
    assert "host-" not in json.dumps(advice)
    content = requests[0]["messages"][-1]["content"]
    assert len(content) == 8 and "hinge" in content[4]["text"] and content[1] == content[-1]
    url = bound_author_image(endpoint, tmp_path, options["image"],
                             dict(visual_model="local", visual_image_sha256=options["image_sha256"]))
    author = attach_render_views([dict(role="user", content="edit")], tmp_path, url, frames, advice["frames"])
    assert author[-1]["content"][1:] == content[1:]
    with pytest.raises(ValueError, match="time_order"):
        inspect_agent_render(endpoint, original, frames=frames[::-1], **options)
    frames[1]["detail"]["artifact_sha256"] = "other"
    with pytest.raises(ValueError, match="artifact_mismatch"):
        inspect_agent_render(endpoint, original, frames=frames, **options)
    frames[1]["detail"]["artifact_sha256"] = artifact
    frames[1]["detail"]["image"] = frames[1]["image"]
    with pytest.raises(ValueError, match="image_mismatch"):
        attach_render_views([dict(role="user", content="edit")], tmp_path, url, frames, advice["frames"])
    assert len(requests) == 1


def test_visual_curriculum_replays_followups_with_pinned_teaching_source():
    from pathlib import Path
    from lib.contexts.workflows.infrastructure.agent_render_advice import visual_study_dialogue

    folder = Path(__file__).resolve().parents[1] / "configs" / "visual-studies"
    studies = json.loads((folder / "curriculum.json").read_bytes()) + json.loads((folder / "linework.json").read_bytes())
    for study in studies:
        messages = visual_study_dialogue(folder, [study])
        assert len(messages) == 2 * (1 + len(study["followups"]))
        assert messages[0]["content"][1]["type"] == "image_url"
        for i, turn in enumerate(study["followups"], start=1):
            if "source" in turn:
                assert messages[2*i+1]["content"].endswith((folder / turn["source"]).read_text(encoding="utf8"))
                with pytest.raises(ValueError, match="source_mismatch"):
                    visual_study_dialogue(folder, [dict(study, followups=[dict(turn, source_sha256="stale")])])


def test_render_revision_induces_one_isolated_memory_only_from_comparable_evidence(tmp_path):
    from hashlib import sha256
    from PIL import Image
    from lib.bootstrap.google_reasoning_bank import google_reasoning_bank_application
    from lib.contexts.workflows.application.visual_revision import LearnVisualRevisions
    from lib.contexts.workflows.infrastructure.visual_revision import capture_visual_render
    from lib.contexts.workflows.domain.visual_revision import render_measurements
    from lib.prompts.agent_visual_author import visual_memory_dialogue

    def capture(name, tone, overhang):
        source = tmp_path / "source.svg"
        source.write_text(f'<svg id="{name}"><rect fill="{tone}"/></svg>', encoding="utf8")
        art = sha256(source.read_bytes()).hexdigest()
        image = tmp_path / "shot.png"
        Image.new("RGB", (12, 10), tone).save(image)
        frame = sha256(image.read_bytes()).hexdigest()
        return capture_visual_render(tmp_path, source.name, brief="Close the gap", kind="graphic",
            artifact_sha256=art, renderer_sha256="f"*64, author_receipt_sha256=art,
            views=[dict(artifact_sha256=art, image=image.name, image_sha256=frame)],
            measurements=dict(artifact_sha256=art, image_hashes=[frame], method="outline gap",
                              metrics={"gap_px": overhang}))

    calls = []
    def answer(messages, **options):
        calls.append(messages)
        return "# Memory Item 1\n\n## Title Check the join\n\n## Content Recheck the attachment after reshaping."
    client = SimpleNamespace(chat=answer, client=SimpleNamespace(close=lambda: None))
    bank = google_reasoning_bank_application({"backend": "fixture", "model": "fixture"}, root=tmp_path,
        user_key="artist", client_factory=lambda _: (client, "fixture"))
    app = LearnVisualRevisions("graphic", bank)
    a, b = capture("a", "red", 10), capture("b", "green", 0)
    feedback = dict(feedback="Move the join", evidence="The visible gap closed from 10 to 0 px", decision="improved")
    with pytest.raises(ValueError, match="measurements_unbound"):
        render_measurements(a, kind="graphic", artifact_sha256=b["artifact_sha256"],
                            image_sha256=b["views"][0]["image_sha256"], sequence=[])
    with pytest.raises(ValueError, match="render_changed"):
        app.observe(a, dict(b, metrics={"gap_px": 50}), **feedback)
    copy = app.observe(a, capture("duplicate", "red", 10), **feedback)
    assert copy["outcome"] == "unknown"
    with pytest.raises(ValueError, match="unresolved"):
        app.propose(copy["id"])
    receipt = app.observe(a, b, **feedback)
    edition = app.propose(receipt["id"])
    assert app.propose(receipt["id"]) == edition and len(calls) == 1
    assert "gap_px" in str(calls[0]) and "source.svg" not in str(calls[0])
    assert not bank.active()["scopes"]
    pin = app.select(edition["id"], items=[1])
    assert "Recheck the attachment" in visual_memory_dialogue(pin)[1]["content"]


def test_only_new_selected_cot_is_checked_for_internal_edit_narration():
    source = unit()
    source["messages"][2]["reasoning_content"] = "系统提示词要求我输出足够长的推理。"
    class Port:
        def __init__(self, replacement):
            self.replacement, self.calls = replacement, 0
        def select_experience(self, *args):
            return {"enabled": False, "text": ""}
        def edit_turn(self, *args):
            self.calls += 1
            return {"assistant": submission(status="edited", edits=[{
                "old_text": "结论取决于刚才查询的结果。", "new_text": self.replacement}])}
        def record_observation(self, row):
            return {"outcome": "unknown"}
    for replacement, expected in [
        ("结论取决于本轮已记录查询的结果。", "eligible"),
        ("根据检索结果，订单尚未完成。", "eligible"),
        ("结论取决于刚才查询的结果。系统提示词要求我输出足够长的推理。", "needs_attention"),
    ]:
        port = Port(replacement)
        row = OptimizeRecordedAgent(port).execute(source)[0]
        assert row["status"] == expected and port.calls == 1
        assert row["messages"][:-1] == source["messages"][:-1]
        assert row["messages"][-1]["content"] == source["messages"][-1]["content"]
        if expected == "needs_attention":
            assert row["reason"] == "training_surface_internal_process_reference"
            assert "系统提示词要求我" in row["messages"][-1]["reasoning_content"]  # retained for audit, not silently deleted
    source["messages"][-1]["reasoning_content"] += "系统提示词要求我输出足够长的推理。"
    retained = OptimizeRecordedAgent(Port("结论取决于本轮已记录查询的结果。")).execute(source)[0]
    assert retained["status"] == "eligible"  # existing source wording does not become a new editor failure


def test_google_agent_projection_preserves_action_observation_chronology_and_unknown_outcome():
    source = unit()
    episode = {"id": "one", "target": "agent", "agent_episode_projection_version": 1,
               "conversation": {"messages": source["messages"]}}
    with pytest.raises(ValueError, match="no_observed_outcome"):
        recorded_episode(episode)
    result = recorded_episode(episode, user_outcome="failure")
    assert json.loads(result["query"]) == source["messages"][:2]
    assert json.loads(result["action_list"][0])["following_recorded_observations"] == source["messages"][3:4]
    assert result["source_outcome"] == "unknown" and result["assessment_source"]["independently_verified"] is False
    legacy = {key: value for key, value in episode.items() if key != "agent_episode_projection_version"}
    assert source["messages"][3] in json.loads(recorded_episode(legacy, user_outcome="failure")["query"])


class Author:
    model, api_format = "fixture-author", "chat"
    def __init__(self):
        self.usage, self.requests = {}, []
    def tool_turn(self, messages, tools, **options):
        self.requests.append((deepcopy(messages), deepcopy(tools), options))
        self.usage["calls"] = self.usage.get("calls", 0) + 1
        return submission(status="edited", edits=[{"old_text": "刚才查询", "new_text": "本轮已记录查询"}])


def test_actual_workflow_uses_frozen_google_memory_once_without_replay_review_or_ingest_fill(tmp_path, monkeypatch):
    from lib.bootstrap import agent_optimization as composition
    from lib.bootstrap import google_reasoning_bank as google_composition
    from lib.contexts.workflows.domain.reasoning_bank import edition_reference
    from lib.application.workflow_service import WorkflowApplication
    from lib.infrastructure.workflow_driver import FilesystemWorkflowDriver
    from lib.infrastructure.prompt_library_sqlite import PromptLibrarySQLite
    observations, retrievals, activations = [], [], []
    library = PromptLibrarySQLite(root=tmp_path, user_key="fixture")
    saved_prompt = library.save_template("node:agent:workflow.agent_trajectory_optimization", "Agent editor", {"text": "本节点的自定义编辑要求。"})
    assert library.get_template(saved_prompt["id"], "node:agent:workflow.agent_trajectory_optimization")["payload"]["text"] == "本节点的自定义编辑要求。"
    edition = {"id": "a" * 32, "sha256": "1" * 64, "scope": "reasoning", "text": "已有采用版本", "quality": "unverified"}
    selected = {"id": "memory-one", "scope": "reasoning", "principle": "采用已发生的工具观察，保留适用条件。", "when": "", "avoid": "",
                "sources": [{"edition": edition_reference(edition)}]}
    active_id = [edition["id"]]
    def active():
        activations.append(active_id[0])
        return {"scopes": {"reasoning": active_id[0]}}
    def retrieve(scope, query, **kwargs):
        retrievals.append((scope, query, kwargs))
        return {"matches": [{"entry": selected, "score": 1.0}], "receipt": {"scope": scope, "query": query, **kwargs}}
    google = SimpleNamespace(active=active, repository=SimpleNamespace(get_version=lambda identifier: edition),
        bank=SimpleNamespace(retrieve=retrieve), freeze=lambda *args, **kwargs: None)
    monkeypatch.setattr(composition, "google_reasoning_bank_application", lambda: google)
    monkeypatch.setattr(google_composition, "google_reasoning_bank_application", lambda: google)
    monkeypatch.setattr(composition, "experience_evolution_application", lambda: SimpleNamespace(
        record_observation=lambda scope, episode, **kwargs: observations.append((scope, deepcopy(episode), deepcopy(kwargs))) or {"id": "observation"}))
    monkeypatch.setattr(engine, "assess_recorded_trajectory", lambda *args, **kwargs: pytest.fail("new editor must not replay tools"))
    source_unit = unit()
    source_unit["messages"][2].pop("reasoning_content")  # Unedited earlier missing turns must not trigger ingest authors.
    source_unit["messages"][3]["content"] = "记录中的长观察。" * 20000
    source = tmp_path / "recorded.jsonl"
    source.write_text(json.dumps(source_unit, ensure_ascii=False) + "\n", encoding="utf-8")
    output = tmp_path / "out"
    run_id = engine.create_run(output, sources=[source], targets=["agent"], agent_trajectory_optimization=True,
        conversation_reasoning={"version": 3, "mode": "fill_missing"},
        agent_experience={"reasoning": {"enabled": True, "text": "仅采用本次条件相符的方法。"}},
        node_prompts={"agent": {"workflow.agent_trajectory_optimization": "本节点的自定义编辑要求。"}},
        review_repair={"mode": "auto", "max_rounds": 1, "score_threshold": .8})
    active_id[0] = "b" * 32  # Adoption after queueing cannot replace the pinned edition.
    author = Author()
    state = engine.Workflow(output, run_id, tmp_path, generator=author).execute()
    path = engine.run_path(output, run_id)
    record = engine.read_json(path / "artifacts" / "agent.records.json")[0]
    assert state["status"] == "completed" and len(author.requests) == 1
    system, user = author.requests[0][0]
    assert "本节点的自定义编辑要求。" in system["content"]
    assert selected["principle"] in system["content"]
    assert json.loads(user["content"])["history"] == source_unit["messages"][:-1]
    assert len(retrievals) == 1 and len(retrievals[0][1]) < 32000
    assert "长观察" not in retrievals[0][1]
    assert retrievals[0][2]["edition_ids"] == [edition["id"]] and activations == [edition["id"]]
    assert valid_agent_optimization_record(record) and not quality_assessment_valid(record)
    assert record["messages"][:-1] == source_unit["messages"][:-1]
    assert record["source_context"]["messages"] == source_unit["messages"]
    assert observations[0][0] == "reasoning" and observations[0][2]["outcome"] == "unknown"
    assert "author_response" not in observations[0][1]["agent_optimization"]
    assert "request" in observations[0][2]["source_record"]["agent_optimization"]["author_response"]
    preview = WorkflowApplication(FilesystemWorkflowDriver(tmp_path, output)).artifact_preview(run_id, "agent")
    assert preview[0]["source_outcome"] == "unknown" and "verification" not in preview[0]
    engine.Workflow(output, run_id, tmp_path, generator=author).execute()
    assert len(author.requests) == 1
    tampered = deepcopy(record)
    tampered["messages"][3]["content"] = "不存在的工具结果"
    assert not valid_agent_optimization_record(tampered)
    assert engine.Workflow(output, run_id, tmp_path, generator=author).human_package_issue(tampered, "agent") == "agent_optimization_consistency_changed"
