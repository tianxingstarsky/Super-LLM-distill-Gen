"""Review the author's actual edits, then inspect the assembled draft before release."""
import json
from types import SimpleNamespace

import pytest

from lib.bootstrap import review_evolution
from lib.contexts.review.application.review_candidate import ReviewCandidate
from lib.contexts.review.contracts import goal_example, guided_release_valid
from lib.contexts.workflows.application.generate_directed_sft import GenerateDirectedSft
from lib.contexts.workflows.application.production_lead import LeadProduction
from lib.contexts.workflows.domain.dialogue import dialogue_digest
from lib.contexts.workflows.domain.goal_conversation import review_history_messages
from lib.contexts.workflows.infrastructure.production_lead import freeze_run_options
from lib.model_protocols import _paired_tools
from lib.prompts.reading_editor import reading_editor_v1
from test_generation_node_use_cases import ANSWER, TEXT, directed_source
from test_guided_review import grade, mock_llm_server, setup_guided


def reading_basis():
    return {"statements": [{"quotes": ["设备维护前必须断电"], "kind": "explicit",
                            "derivation": "维护前说明断电应在检查之前。", "conclusion": "先断电。"}]}


def annotations():
    return {"claims": [{"quote": "否则一定会烧毁设备。", "sources": ["S1"],
                        "derivation": "操作顺序没有说明事故必然发生。",
                        "probe": "违反规程也可能没有烧毁设备。", "finding": "unsupported"}]}


@pytest.fixture
def edited_reading(setup_guided, monkeypatch):
    port, _, grades, author = setup_guided
    monkeypatch.setenv("DATAFORGE_READING_WRITER", "adaptive")
    port.recipe.update(targets=["sft"], sources=["page"], reading_excerpt_policy_version=1)
    port.recipe["qa_director"]["learning_goal"] = "document_reading"
    port.recipe["review_repair"].update(paired_answers=True, goal_review=1)
    port.recipe["guided_review"].update(version=2)
    freeze_run_options(port.recipe, objective="解释操作顺序", reading_composition=True)
    unit = directed_source()
    unit["qa_contract"].update(learning_goal="document_reading", visible_context=TEXT)
    submissions = iter([
        {"reasoning": "原文说“<q>设备维护前必须断电</q>”。检查线路前要先断电。", "answer": "断电。"},
        {"reader_check": "补全顺序。", "edits": [
            {"target": "R2", "action": "append", "text": "否则一定会烧毁设备。"},
            {"target": "A1", "action": "replace", "text": ANSWER}]},
        {"reader_check": "顺序正确。", "edits": []},
    ])

    def reading_turn(key, messages, tools):
        call = {"id": str(key[-1]), "type": "function", "function": {
            "name": tools[0]["function"]["name"], "arguments": json.dumps(next(submissions))}}
        return {"assistant": {"role": "assistant", "tool_calls": [call]}, "author_session": {"messages": messages}}

    author.reading_attention = lambda: None
    author.reading_messages = lambda task, instruction: task["prompt"]
    author.reading_turn = reading_turn
    first, = GenerateDirectedSft(author, port.recipe).execute(unit)
    assert first["status"] == "eligible"
    downstream = review_evolution.review_evolution_tool_transport(port)
    port.reading_packets = []

    def send(key, role, messages, tools, **kwargs):
        name = tools[0]["function"]["name"]
        if name not in {"record_reading_basis", "trace_reading_claims"}:
            reply = downstream.prepared_tool_turn(key, role, messages, tools, **kwargs)
            reply["assistant"]["tool_calls"][0]["id"] = f"verdict-{len(port.submissions)}"
            return reply
        port.reading_packets.append((messages, tools))
        arguments = reading_basis() if name == "record_reading_basis" else annotations()
        return {"assistant": {"role": "assistant", "content": "", "tool_calls": [
            {"id": name, "type": "function", "function": {
                "name": name, "arguments": json.dumps(arguments)}}]}}

    monkeypatch.setattr(review_evolution, "review_evolution_tool_transport",
                        lambda runtime: SimpleNamespace(prepared_tool_turn=send))
    return port, first, grades, author


def test_restore_keeps_the_improved_answer_and_rechecks_the_full_draft(edited_reading):
    port, first, grades, author = edited_reading
    before = "检查线路前要先断电。"
    after = before + "否则一定会烧毁设备。"
    reason = "原文只要求先断电，无法断言一定烧毁设备。"
    restore = goal_example(grade(False, reason=reason), track_issues=True)
    restore.update(action="restore", restore=["R2"], correction=[],
                   checks=[dict(premise="U1.2", inference="R1.3", claim="A1.1", test=reason)],
                   watch=[dict(impact="material", references=["R1.3"], concern=reason)])
    release = goal_example(grade(True), track_issues=True)
    release["checks"] = [dict(premise="U1.2", inference="R1.2", claim="A1.1", test="先断电再检查，顺序正确。")]
    grades.extend([restore, release])
    initial_calls = len(author.calls)
    final, = ReviewCandidate(port, port.recipe).execute({"target": "sft", "record": first})

    initial, recheck = [json.loads(turns[-1]["content"]) for _, turns in port.submissions]
    (blind, tools), (annotation, _) = port.reading_packets
    assert [m["role"] for m in blind] == ["system", "user"]
    assert json.loads(blind[-1]["content"]) == {"assessment": "independent_reading",
        "user": initial["candidate"]["turns"][0]["user"], "source_access": initial["source_access"]}
    assert after not in json.dumps([blind, tools], ensure_ascii=False)
    assert "submit_guided_review" not in str(tools)
    assert "draft_changes" not in str(annotation)
    receipt = annotation[-2]
    assert receipt["role"] == "tool" and receipt["tool_call_id"] == "record_reading_basis"
    location = json.loads(receipt["content"])["citations"][0]["locations"][0]["reader"]
    assert location["ok"] and location["quote"] == "设备维护前必须断电"
    trace = json.loads(port.submissions[0][1][-2]["content"])["annotations"][0]
    assert trace["locations"][0]["refs"] == ["R1.3"] and trace["premises"]["S1"] == location["refs"]
    assert json.loads(port.submissions[0][1][-2]["content"])["contrasts"] == [
        {"claim": 1, "probe": annotations()["claims"][0]["probe"]}]
    for attempt in final["guided_review"]["attempts"]:
        receipt = attempt["observation"]["checkpoint"]
        assert receipt["kind"] == "review_observation"
        assert receipt["checkpoint_sha256"] == dialogue_digest(receipt["key"])
    attempts = final["guided_review"]["attempts"][:1]
    annotated = port.submissions[0][1][-2]["content"]
    assert annotated in [t.get("content") for t in review_history_messages(attempts)]
    assert annotated not in [t.get("content") for t in review_history_messages(attempts, stop="accepted")]
    assert initial["draft_changes"]["R2"]["before"] == before
    assert initial["draft_changes"]["R2"]["after"] == after
    assert initial["draft_changes"]["A1"]["after"] == ANSWER
    assert "draft_changes" not in recheck
    draft = first["native_generation"]["reading_composition"]["draft"]
    assert "".join(recheck["candidate"]["turns"][0]["reasoning"].values()) == draft["reasoning"]
    assert "".join(recheck["candidate"]["turns"][0]["answer"].values()) == ANSWER
    assert final["messages"][-1] == {"role": "assistant", "reasoning_content": draft["reasoning"], "content": ANSWER}
    assert len(author.calls) == initial_calls and not grades
    config = port.recipe["review_repair"]
    assert guided_release_valid(final, port.payload("sft", final), config)
    final["guided_review"]["attempts"][0]["revision"]["passage_edit"]["after"] = "0" * 64
    final["review_repair"]["guided_sha256"] = dialogue_digest(final["guided_review"])
    assert not guided_release_valid(final, port.payload("sft", final), config)


def test_graded_reading_lead_repairs_one_claim_directly_and_checks_the_revision(edited_reading):
    port, first, grades, author = edited_reading
    port.recipe["review_repair"].update(admission_version=1, score_threshold=.8)
    port.recipe["guided_review"]["admission"] = {"version": 1}
    freeze_run_options(port.recipe, objective="解释操作顺序", reading_composition=True)
    reason = "断电是操作要求，违规不必然导致烧毁。"
    replace = "违规操作会带来风险，但不能断定一定烧毁设备。"
    repair = goal_example(grade(False, reason=reason), track_issues=True)
    repair.update(action="repair", watch=[dict(impact="material", references=["R1.3"], concern=reason)],
                  correction=[dict(turn=1, anchor="@U1.2", defect="@R1.3",
                  retain="@R1.2", guidance=reason, replacement=replace, also_repair=[])],
                  checks=[dict(premise="U1.2", inference="R1.3", claim="A1.1", test=reason)])
    del repair["reason"]
    release = goal_example(grade(True), track_issues=True)
    release.update(restore=[], watch=[dict(impact="resolved", references=["A1.1"], concern="顺序与原文相符。")],
                   checks=[dict(premise="U1.2", inference="R1.3", claim="A1.1",
                                           test="保留断电顺序，风险提示已修正。")])
    release["checks"] = json.dumps(release["checks"])
    grades.extend([repair, release])
    initial_calls = len(author.calls)
    final, = ReviewCandidate(port, port.recipe).execute({"target": "sft", "record": first})
    assert not port.reading_packets and len(port.submissions) == 2 and len(author.calls) == initial_calls
    assert final["messages"][-1]["reasoning_content"].endswith("检查线路前要先断电。" + replace)
    assert final["answer"] == ANSWER
    assert final["guided_review"]["attempts"][0]["revision"]["passage_edit"]["editor"] == "lead"
    assert guided_release_valid(final, port.payload("sft", final), port.recipe["review_repair"])


def test_stale_composition_is_not_offered_for_restore(edited_reading):
    port, first, grades, _ = edited_reading
    first["native_generation"]["reading_composition"]["content_sha256"] = "0" * 64
    grades.append(goal_example(grade(True), track_issues=True))
    port.review_once("sft", first, port.evidence(first), "guided_review_v1")
    assert "draft_changes" not in json.loads(port.submissions[0][1][-1]["content"])


@pytest.mark.parametrize("choice", ["auto", "required"])
def test_lead_consults_source_and_python_in_place_before_deciding(edited_reading, monkeypatch, choice):
    port, first, _, _ = edited_reading
    port.recipe["production_lead"]["goal"]["reading_composition"]["tool_choice"] = choice
    receipt = {"status": "executed", "output": "3"}
    calls = []
    code = "print(1 + 2)"
    monkeypatch.setattr(review_evolution, "run_review_python", lambda code: calls.append(code) or receipt)
    decision = goal_example(grade(True), track_issues=True)
    decision["checks"] = [dict(premise="U1.2", inference="R1.2", claim="A1.1", test="核对原文。")]
    steps = iter([
        [("search_source", {"query": "断电", "mode": "rag"}), ("check_python", {"code": code})],
        [("record_reading_basis", {"statements": [*reading_basis()["statements"], {
            "quotes": [], "kind": "uncertain", "conclusion": "是否烧毁未知。"}]})],
        [("amend_reading_basis", {"S2": {"quotes": [], "kind": "uncertain",
                                        "derivation": "操作要求未说明后果。", "conclusion": "是否烧毁未知。"}})],
        [("read_source", {"start": 0, "length": 300})],
        [("trace_reading_claims", annotations())],
        [("submit_guided_review", decision)],
    ])
    packets = []

    def send(key, role, messages, tools, **kwargs):
        assert kwargs["strict"] and kwargs["model_stage"] == "review"
        assert kwargs.get("require_tool", False) == (choice == "required" and len(tools) == 1)
        if len(packets) == 2:
            assert set(tools[0]["function"]["parameters"]["properties"]) == {"S2"}
            assert json.loads(messages[-1]["content"])["invalid_items"].keys() == {"S2"}
            assert "烧毁设备" not in str(messages)
        elif len(packets) == 3:
            assert json.loads(messages[-2]["content"])["amended"] == ["S2"]
            assert tools[0]["function"]["name"] == "trace_reading_claims"
            assert "read_source" in {t["function"]["name"] for t in tools}
        elif len(packets) == 4:
            assert json.loads(messages[-1]["content"])["text"] == TEXT
            assert tools[0]["function"]["name"] == "trace_reading_claims"
        else:
            submission = "record_reading_basis" if len(packets) < 2 else "submit_guided_review"
            assert {t["function"]["name"] for t in tools} == {"search_source", "read_source", "check_python", submission}
        packets.append(messages)
        return {"assistant": {"role": "assistant", "content": "登记证据。" if len(packets) == 2 else "", "tool_calls": [
            {"id": f"tool-{i}", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}
            for i, (name, args) in enumerate(next(steps))]}}

    monkeypatch.setattr(review_evolution, "review_evolution_tool_transport",
                        lambda runtime: SimpleNamespace(prepared_tool_turn=send))
    observation = port.review_once("sft", first, port.evidence(first), "guided_review_v1")
    basis = observation["response_details"]["reading_basis_history"]
    assert [t["role"] for t in basis] == ["user", "assistant", "tool", "tool", "assistant", "tool",
                                          "assistant", "tool", "user", "assistant", "tool", "assistant", "tool"]
    turns = basis[1:4] + basis[9:11] + observation["response_details"]["leader_turns"]
    assert [t["role"] for t in turns] == ["assistant", "tool", "tool", "assistant", "tool", "assistant"]
    assert json.loads(turns[1]["content"])["hits"][0]["text"] in TEXT
    assert json.loads(turns[2]["content"]) == receipt
    assert json.loads(turns[4]["content"])["text"] == TEXT
    assert turns[0]["tool_calls"][0]["id"] == turns[3]["tool_calls"][0]["id"]
    # Wire ids are scoped without rewriting the provider's original receipts.
    sent = packets[-1]
    ids = [c["id"] for m in sent for c in m.get("tool_calls", [])]
    assert sent[-3]["tool_calls"][0]["id"] == sent[-2]["tool_call_id"]
    assert len(ids) == len(set(ids))
    assert observation["raw_response"] == decision and calls == [code]

@pytest.mark.parametrize("decision", ["A", "B", "hold", "rollback"])
def test_editor_owns_admission_after_local_edit(edited_reading, monkeypatch, decision):
    port, first, _, author = edited_reading
    cfg = port.recipe["review_repair"]
    cfg.update(admission_version=1, reading_admission_version=1, score_threshold=1.0)
    port.recipe["guided_review"]["admission"] = {"version": 1}
    freeze_run_options(port.recipe, objective="解释操作顺序", reading_composition=True)
    reading = port.recipe["production_lead"]["goal"]["reading_composition"]
    reading["reference_editor"] = {**reading_editor_v1(), "draft_review": reading["reference_editor"]["draft_review"]}
    reason = "注意到风险并不等于事故必然发生。"
    fixed = "带电检查可能造成损坏。"
    plan = [("edit_passage", dict(anchor="U1.1, U1.2", defect="R1.3", retain="R1.2", replacement=fixed, reason=reason))]
    if decision == "rollback":
        plan.append(("rollback", dict(restore=["previous"], reason="撤回未经确认的改动。")))
    if decision in ("hold", "rollback"):
        plan.append(("hold", dict(reason="原文没有提供事故概率。")))
    else:
        plan.extend([("compare_revision", {}), ("learn", dict(lesson="区分操作要求和事故概率。")),
                     ("admit", dict(grade=decision, reason=reason, checks=[
                         dict(premise="U1.1, U1.2", inference="R1.3", claim="A1.1", test=reason)]))])

    def issue(key, role, messages, tools, **kwargs):
        assert plan, messages[-1]
        name, args = plan.pop(0)
        offered = {t["function"]["name"] for t in tools}
        assert name in offered and "submit_guided_review" not in offered
        assert kwargs["require_tool"]
        return {"assistant": {"role": "assistant", "content": "", "tool_calls": [
            {"id": "edit_" + name, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]}}

    monkeypatch.setattr(review_evolution, "review_evolution_tool_transport",
                        lambda _: SimpleNamespace(prepared_tool_turn=issue))
    count = len(author.calls)
    final, = ReviewCandidate(port, port.recipe).execute({"target": "sft", "record": first})
    assert not plan and len(author.calls) == count
    receipt = final["review_repair"]
    assert receipt["score"] is None
    if decision in ("hold", "rollback"):
        assert final["status"] == "quarantined" and "grade" not in receipt
        if decision == "rollback":
            assert final["messages"] == first["messages"]
        return
    assert final["messages"][-1]["reasoning_content"].endswith(fixed)
    assert [c["premise"] for c in final["review_observation"]["checks"]] == ["U1.1", "U1.2"]
    assert receipt["grade"] == decision and "scores" not in receipt["verdict"]
    assert final["review_observation"]["memory_proposal"]["status"] == "proposed"
    assert guided_release_valid(final, port.payload("sft", final), cfg)
    receipt["grade"] = "S"
    assert not guided_release_valid(final, port.payload("sft", final), cfg)


@pytest.fixture
def editor_session(edited_reading, monkeypatch):
    port, first, _, _ = edited_reading
    port.recipe["review_repair"].update(admission_version=1, reading_admission_version=1)
    port.recipe["guided_review"]["admission"] = {"version": 1}
    freeze_run_options(port.recipe, objective="解释操作顺序", reading_composition=True)
    port.production_lead = LeadProduction(port.recipe, SimpleNamespace(
        history_capacity=lambda *_: None, review_discussion=lambda *_: []))
    plan, requests = [], []

    def issue(key, role, messages, tools, **kwargs):
        _paired_tools(messages)
        offered = {t["function"]["name"] for t in tools}
        if "record_reading_basis" in offered:
            calls = [("record_reading_basis", {"judgment": "检查前须断电，未给出事故概率。"})]
        else:
            requests.append(messages)
            calls = plan.pop(0)
        assert all(name in offered for name, _ in calls)
        return {"assistant": {"role": "assistant", "content": "", "reasoning_content": "核实后果。",
                "tool_calls": [{"id": name, "type": "function", "function": {
                    "name": name, "arguments": json.dumps(args)}} for name, args in calls]}}

    monkeypatch.setattr(review_evolution, "review_evolution_tool_transport",
                        lambda _: SimpleNamespace(prepared_tool_turn=issue))
    return port, first, plan, requests


def test_editor_learns_and_edits_in_one_turn_then_rechecks_the_actual_revision(editor_session):
    port, first, plan, requests = editor_session
    reason = "原文要求断电，未说一定烧毁。"
    lesson = ("learn", {"lesson": "分清操作要求与事故概率。"})
    plan.extend([
        [lesson, ("edit_passage", dict(anchor="U1.2", defect="R1.3", retain="R1.2",
                                       replacement="带电检查有风险。", reason=reason))],
        [("admit", dict(grade="A", reason=reason, checks=[
            dict(premise="U1.2", inference="R1.3", claim="A1.1", test=reason)])), lesson],
    ])
    final, = ReviewCandidate(port, port.recipe).execute({"target": "sft", "record": first})
    assert not plan and len(requests) == 2
    initial, revised = final["guided_review"]["attempts"]
    original, proposed = initial["observation"]["response_details"]["leader_turns"]
    assert original["reasoning_content"] == "核实后果。"
    assert [call["id"] for call in original["tool_calls"]] == ["learn", "edit_passage"]
    assert proposed["tool_call_id"] == "learn"
    assert json.loads(proposed["content"]) == {"status": "proposed", "adopted": False}
    assert requests[-1][-4:-2] == [original, proposed]
    outcome = requests[-1][-2]
    assert outcome["tool_call_id"] == "edit_passage"
    assert json.loads(outcome["content"])["applied_edit"] == initial["revision"]["passage_edit"]
    assert revised["observation"]["raw_response"]["lessons"] == [lesson[1]["lesson"]]
    assert guided_release_valid(final, port.payload("sft", final), port.recipe["review_repair"])
    proposed["tool_call_id"] = "edit_passage"
    assert not review_history_messages([initial])


def test_editor_can_correct_joint_claim_ids_in_the_same_conversation(editor_session):
    port, first, plan, requests = editor_session
    check = dict(premise="U1.2", inference="R1.2 R1.3", claim="A1.1 A1.2", test="对照动作与后果。")
    plan.extend([
        [("admit", dict(grade="A", reason="核对了后果。", checks=[check]))],
        [("hold", {"reason": "需要重新确认关联的后果。"})],
    ])
    observation = port.review_once("sft", first, port.evidence(first), "guided_review_v1")
    assert not plan and len(requests) == 2
    feedback = json.loads(requests[-1][-1]["content"])["unresolved"]
    assert {f["path"] for f in feedback["fields_to_correct"]} == {
        "$.checks[0].inference", "$.checks[0].claim"}
    assert "一个当前稿的编号" in feedback["reference"]
    assert observation["raw_response"]["command"] == "hold"


@pytest.mark.parametrize("defer", [None, "invalid", "read_source", "two_actions", "frozen"])
def test_editor_requires_one_valid_decision_and_sees_any_new_evidence(editor_session, defer):
    port, first, plan, requests = editor_session
    fields = dict(anchor="U1.2", defect="R1.3", retain="R1.2", also_repair=[], reason="原文未断言后果。")
    delegate = ("delegate_revision", fields)
    lesson = ("learn", {"lesson": "核查原文是否给出后果。"})
    plan.append([lesson, delegate])
    if defer == "frozen":
        port.recipe["production_lead"]["goal"]["reading_composition"]["reference_editor"] = reading_editor_v1()
    elif defer == "invalid":
        plan[0][1] = ("delegate_revision", {**fields, "defect": "R1.999"})
    elif defer == "read_source":
        plan[0].append(("read_source", {"start": 0, "length": 300}))
    elif defer == "two_actions":
        plan[0].append(("hold", {"reason": "缺少事故概率。"}))
    if defer:
        plan.append([delegate])
    observation = port.review_once("sft", first, port.evidence(first), "guided_review_v1")
    assert not plan and len(requests) == (2 if defer else 1)
    assert observation["raw_response"]["command"] == "delegate_revision"
    assert observation["raw_response"]["lessons"] == [lesson[1]["lesson"]]
    assert observation["response_details"]["reading_selection"]["defect"] == "R1.3"
    if defer:
        receipts = {m["tool_call_id"]: json.loads(m["content"]) for m in requests[-1] if m["role"] == "tool"}
        assert receipts["learn"] == {"status": "proposed", "adopted": False}
        if defer == "invalid":
            assert "unresolved" in receipts["delegate_revision"]
        else:
            assert not receipts["delegate_revision"]["ok"]
        if defer == "read_source":
            assert receipts["read_source"]["text"] == TEXT
