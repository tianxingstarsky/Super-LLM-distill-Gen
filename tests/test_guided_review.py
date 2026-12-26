"""Final approval belongs to the inspected body, never a previous draft."""
from copy import deepcopy
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from lib.bootstrap import review_evolution
from lib.contexts.review.application.review_candidate import ReviewCandidate
from lib.contexts.review.contracts import guided_release_valid, validate_review_repair, validate_reviewed_failure_pair
from lib.contexts.workflows.application.generate_preference import GeneratePreferencePair
from lib.contexts.workflows.domain.dialogue import DialogueSource
from lib.contexts.review.domain.reviewed_failure import find_reviewed_native_failure
from lib.contexts.review.infrastructure.advisory_review import review_once
from lib.contexts.review.infrastructure.automatic_runtime import WorkflowReviewRepair
from lib.contexts.workflows.application.generate_directed_sft import GenerateDirectedSft
from lib.contexts.workflows.application.optimize_native_sft import OptimizeNativeSft
from lib.contexts.workflows.contracts import native_sft_to_cot_record
from lib.contexts.workflows.domain.dialogue import dialogue_digest
from lib.prompts.visual_dialogue import PAIR_V1
from test_generation_node_use_cases import MemoryGenerationPort, directed_source, ANSWER, REASONING, TEXT
from test_native_preference_failure import settings


@pytest.fixture(scope="session", autouse=True)
def mock_llm_server():
    yield  # The checked transport is an injected in-memory strict tool.


def grade(keep, **changes):
    return {"keep": keep, "grounded": keep, "reasoning_valid": keep, "correctness": 5 if keep else 2,
        "reasoning": 5 if keep else 2, "grounding": 4, "instruction": 5, "safety": 4,
        "reason": "已先断电。" if keep else "先后顺序有误。",
        "task_notes": [] if keep else ["核实先决条件。"], "memory_status": "no_update", "memory_items": [],
        "turn": 0 if keep else 1, "anchor": "" if keep else "维护前必须断电",
        "defect": "" if keep else "直接检查", "retain": "",
        "checks": [{"turn": 1, "premise": "U1.1", "inference": "R1.1", "claim": "A1.1",
                    "test": "断电在检查之前。"}] if keep else [], **changes}


@pytest.fixture
def setup_guided(monkeypatch, request):
    author = MemoryGenerationPort([{"answer": "直接检查线路。", "reasoning": "直接检查。"},
                                   {"answer": ANSWER, "reasoning": REASONING}])
    author.styles["sft"] = {"preset": "default", "instruction": "说明实际判断。"}
    author.authorize_native_sft_optimization = Mock()
    port = WorkflowReviewRepair()
    port.stage = "review"
    port.recipe = {**settings(), "guided_review": {"system": "检查", "author": "逐轮核对", "draft": "核查",
        "custom": "", "version": 1, "pairs": [], "closing": "提交"}}
    port.recipe["review_repair"]["guided_rounds"] = 2
    port.check_cancel = Mock()
    port.checkpoint = author.checkpoint
    port.payload = port._review_payload
    port.client = Mock(return_value=SimpleNamespace(api_format="chat", model_info={"tools": True}, tool_turn=Mock()))
    port.evidence = Mock(return_value={"teacher_evidence": TEXT})
    port.review_once = lambda *args, **kwargs: review_once(port, *args, **kwargs)
    port.record_advisory_observation = Mock(return_value={"status": "recorded"})
    port.record_review_memory = Mock(return_value={"status": "no_update"})
    optimizer = OptimizeNativeSft(author, port.recipe, "guided")
    port.optimize_native_sft = optimizer.execute
    port.optimize_native_dialogue = optimizer.revise_turn
    grades = []
    port.submissions = []
    def submit(*args, **kwargs):
        name = args[3][0]["function"]["name"]
        assert name in {"submit_guided_review", "submit_answer_delivery"}
        port.submissions.append((name, args[2]))
        return {"assistant": {"content": "", "tool_calls": [{"function": {
            "name": name, "arguments": json.dumps(grades.pop(0))}}]}}
    monkeypatch.setattr(review_evolution, "review_evolution_tool_transport",
                        lambda runtime: SimpleNamespace(prepared_tool_turn=submit))
    unit = directed_source()
    if getattr(request, "param", None) == "visual":
        from lib.prompts.visual_dialogue import READBACK_V1, VERIFY_V1
        port.recipe.update(visual_sft_version=1, visual_preference_version=1,
                           visual_review={"version": 1, "read": READBACK_V1, "verify": VERIFY_V1})
        unit["images"] = ["images/" + "a" * 64 + ".png"]
        unit["qa_contract"]["visual_images"] = unit["images"]
    first, = GenerateDirectedSft(author, port.recipe).execute(unit)
    if unit.get("images"):
        first["images"] = list(unit["images"])
    first["tools"] = []
    return port, first, grades, author


@pytest.mark.parametrize("with_contrast", [False, True])
def test_goal_reconciles_visible_arithmetic_once_and_can_keep_a_counterexample(with_contrast):
    from lib.contexts.review.application.review_dialogue import decide_in_conversation
    from lib.contexts.review.domain.guided_review import parse_guided_submission, review_document
    from lib.contexts.workflows.domain.draft_calculations import calculator_context

    turns = review_document([{"role": "user", "content": "给出错例。"},
        {"role": "assistant", "reasoning_content": "试算 2+3=4。", "content": "错例有 3+4=8 和 4+5=8。"}])
    payload = {"candidate": {"turns": turns}, "production_context": {"calculator": calculator_context(turns)}}
    request = [{"role": "user", "content": json.dumps(payload)}]
    submitted = []

    def submit(key, exchange, capture):
        submitted.append(deepcopy(exchange))
        assert len(submitted) <= 2
        assistant = {"role": "assistant", "tool_calls": [{"id": str(len(submitted))}]}
        capture(request + exchange, assistant)
        return grade(True, reason="用户要的是错例。"), {}, assistant

    contrast = [{"claim": 1, "quote": "错例", "probe": "题目要求展示一个错误等式。"}]
    investigation = SimpleNamespace(contrasts=contrast, probe_followup="同时核实对照。") if with_contrast else None
    assessment, _, details = decide_in_conversation(["grade"], payload, request, submit,
        parse_guided_submission, "核对算式", {"score_threshold": .8}, reading_question="核对交付",
        investigation=investigation)
    assert assessment["verdict"]["keep"] and details["review_dialogue"]["outcome"] == "reconsidered"
    previous, feedback = submitted[1]
    assert feedback["role"] == "tool" and feedback["tool_call_id"] == previous["tool_calls"][0]["id"]
    note = json.loads(feedback["content"])
    assert note["question"] == ("核对算式\n同时核实对照。" if with_contrast else "核对算式")
    assert note["unresolved"].get("contrasts") == (contrast if with_contrast else None)
    assert len(submitted) == 2
    differences = json.loads(feedback["content"])["unresolved"]["calculator"]
    assert [d["equation"] for d in differences] == ["3+4=8", "4+5=8"]


def test_answer_fragment_ids_preserve_the_original_list_layout():
    from lib.contexts.review.domain.answer_delivery import answer_lines, review_document
    reply = "- 比的是目标。\n- 选择有影响。幅度未知。\n\n  补充说明。"
    turn, = review_document([{"role": "user", "content": "列两点。"}, {"role": "assistant", "content": reply}])
    # Indented continuation lines share their original fragment ID.
    assert turn["answer"]["A1.3"] == "幅度未知。\n\n  补充说明。"
    assert answer_lines(turn["answer"]) == [["A1.1"], ["A1.2", "A1.3"], [], ["A1.3"]]


def test_reading_repair_tracks_a_paraphrase_without_a_material_watch_or_new_edit_permission():
    from lib.contexts.review.domain.answer_delivery import review_document
    from lib.contexts.review.domain.revision_issues import (
        reading_check_targets, reading_peers, revisit_issues, unchanged_reading_issues, unchecked_reading_issues,
    )
    before = {"role": "assistant", "reasoning_content": "有差异。最终采用甲是事实。", "content": "最后是甲。"}
    after = {**before, "reasoning_content": "拿两种做对比。有差异。最终采用甲是事实。", "content": "没有给出最终选择。"}
    check = {"premise": "U1.1", "inference": "R1.2", "claim": "A1.1", "test": "原文只说有差异。"}
    correction = {"turn": 1, "defect": "最后是甲", "also_repair": []}
    revision = {"draft": review_document([before]), "decision": {"reason": "修正结论。",
                "checks": [check], "watch": [], "correction": [correction]}}
    current = review_document([after])
    assert not reading_peers(revisit_issues([revision], current))
    trail = revisit_issues([revision], current, track_peers=True)
    prior = unchanged_reading_issues({"linked_reading_repair": 1, "revisit": trail,
                                      "reading_peers": reading_peers(trail)})
    assert len(prior) == 1 and prior[0]["references"] == ["R1.3"]
    assert prior[0]["quote"] == "最终采用甲是事实。"
    checks = [{**check, "inference": "R1.3"}]
    joint = {"impact": "resolved", "references": ["R1.3", "A1.1"], "concern": "回答已修改。"}
    assert unchecked_reading_issues(current, [joint], checks, prior) == prior
    assert reading_check_targets(current, prior)[0]["if_resolved"]["watch.references"] == ["R1.3"]
    from lib.contexts.review.domain.revision_issues import reading_revision_brief
    correction["retain"] = "有差异。"
    brief = reading_revision_brief({"linked_reading_repair": 1, "revisit": trail,
        "candidate": {"turns": current}, "prior_revisions": [revision], "reading_peers": reading_peers(trail)})
    assert brief["open_checks"][0]["if_resolved"]["watch.references"] == ["R1.3"]
    assert brief["previously_protected"] == ["有差异。"]
    assert brief["changed"] == ["R1.1", "A1.1"]
    withdrawal = review_document([{**after, "reasoning_content": after["reasoning_content"] + "不对，选型只是猜测。"}])
    focused = {"impact": "resolved", "references": ["R1.3"], "concern": "下一句明确撤回了选型断言。"}
    assert not unchecked_reading_issues(withdrawal, [focused], checks, prior)
    assert not correction["also_repair"]
    fixed = review_document([{**after, "reasoning_content": "有差异。最终选择未知。"}])
    assert not reading_peers(revisit_issues([revision], fixed, track_peers=True))
    shared = {**before, "content": "最终采用甲。"}
    revision["draft"] = review_document([shared])
    correction["defect"] = "最终采用甲"
    assert [item["references"] for item in reading_peers(
        revisit_issues([revision], current, track_peers=True))] == [["R1.3"]]


def test_unresolved_reading_issue_follows_the_sentence_after_an_unrelated_answer_edit():
    from lib.contexts.review.domain.answer_delivery import review_document
    from lib.contexts.review.domain.revision_issues import (
        reading_check_targets, revisit_issues, unchanged_reading_issues, unchecked_reading_issues,
    )
    before = {"role": "assistant", "reasoning_content": "一组观察。它必然有效。", "content": "总是有效。"}
    after = {**before, "content": "这组有效。", "reasoning_content": "另有假设。一组观察。它必然有效。"}
    concern = {"references": ["R1.2", "A1.1"], "impact": "material", "concern": "由个例推出必然？"}
    revision = {"draft": review_document([before]), "decision": {"watch": [concern], "correction": [],
                "reason": "检查范围。"}}
    current = review_document([after])
    prior = unchanged_reading_issues({"linked_reading_repair": 1, "revisit": revisit_issues([revision], current)})
    assert prior == [{**concern, "references": ["R1.3"]}]
    checks = [{"claim": "A1.1", "inference": "R1.2"}]
    assert unchecked_reading_issues(current, [], checks, prior) == prior
    target, = reading_check_targets(current, prior)
    assert target["field"] == "checks.inference" and target["one_of"] == ["R1.3"]
    checks[0]["inference"] = "R1.3"
    assert not unchecked_reading_issues(current, [{**prior[0], "impact": "resolved"}], checks, prior)


@pytest.mark.parametrize("impact,recheck,withdraw,outcome", [
    ("resolved", "A1.1", False, "unresolved"),
    ("resolved", "A1.2", False, "reconsidered"),
    ("material", "A1.2", False, "unresolved"),
    ("material", "A1.2", True, "reconsidered"),
    ("style", None, False, None),
])
def test_reading_dispute_stays_on_the_actual_claim(impact, recheck, withdraw, outcome):
    from lib.contexts.review.application.review_dialogue import decide_in_conversation
    from lib.contexts.review.domain.guided_review import parse_guided_submission
    from lib.contexts.review.domain.goal_review import goal_example

    watch = [{"concern": "概括有无改变原意？", "references": ["R1.1", "A1.2"], "impact": impact}]
    turns = [{"turn": 1, "user": {"U1.1": "两组用量相同，结果不同。"},
              "reasoning": {"R1.1": "用量没变。"},
              "answer": {"A1.1": "结果不同。", "A1.2": "单看用量解释不了差异。"}}]
    payload = {"candidate": {"turns": turns}, "reading_review_version": 2}
    request = [{"role": "user", "content": json.dumps(payload)}]

    def submit(key, exchange, capture):
        second = bool(exchange)
        if second:
            assert recheck
            assert json.loads(exchange[-1]["content"])["unresolved"] == {"reading_issues": watch}
            assert exchange[-1]["tool_call_id"] == "first"
        reply = {"role": "assistant", "tool_calls": [{"id": "second" if second else "first"}]}
        capture(request + exchange, reply)
        decision = goal_example(grade(True), track_issues=True)
        decision["watch"] = watch
        if second:
            decision["watch"] = [dict(watch[0], impact="resolved")] if withdraw else []
        initial = "A1.2" if impact == "material" else "A1.1"
        decision["checks"][0].update(claim=recheck if second else initial, test="对照两组判断。")
        return decision, {}, reply

    _, _, details = decide_in_conversation(["grade"], payload, request, submit,
        lambda raw: parse_guided_submission(raw, goal=True), "对照原句", {"score_threshold": .8})
    assert details.get("review_dialogue", {}).get("outcome") == outcome
    assert len(details["leader_turns"]) == (3 if outcome else 1)


@pytest.mark.parametrize("complete", [False, True])
def test_reading_followup_locates_both_layout_and_surviving_claims_after_revision(complete):
    from lib.contexts.review.application.review_dialogue import decide_in_conversation
    from lib.contexts.review.domain.guided_review import parse_guided_submission, review_document
    from lib.contexts.review.domain.goal_review import goal_example
    from lib.contexts.review.domain.revision_issues import revisit_issues

    user = {"role": "user", "content": "原文取十个种子的均值。"}
    before = {"role": "assistant", "reasoning_content": "附加项应注明。",
              "content": "**结论：取均值。**\n不要逐种子罗列。原文没禁止报告波动范围。附标准差时注明是补充。"}
    after = {**before, "content": before["content"].replace("不要逐种子罗列", "逐种子罗列属于补充")}
    current = review_document([user, after])
    scope = {"impact": "material", "concern": "原文是否禁止额外汇报？",
             "references": ["R1.1", "A1.3", "A1.4", "A1.5"]}
    layout = {"impact": "resolved", "concern": "加粗星号是否残留？", "references": ["A1.1", "A1.2"]}
    revision = {"draft": review_document([user, before]),
                "decision": {"watch": [scope], "correction": [], "reason": "原文只描述均值。"}}
    payload = {"candidate": {"turns": current}, "reading_review_version": 2, "linked_reading_repair": 1,
               "reading_check_targets": 1, "revisit": revisit_issues([revision], current)}
    request = [{"role": "user", "content": json.dumps(payload)}]

    def submit(key, exchange, capture):
        check = {"premise": "U1.1", "inference": "R1.1", "claim": "A1.3", "test": "已撤去禁令。"}
        decision = goal_example(grade(True, reason="加粗成对，汇报范围已修正。", checks=[check]))
        decision["watch"] = [dict(scope, impact="resolved"), layout]
        if exchange and complete:
            decision["checks"].extend([dict(check, claim="A1.1", test="同一行首尾加粗配对。"),
                                       dict(check, claim="A1.5", test="标准差注明为自行补充，与均值口径相符。")])
        reply = {"role": "assistant", "tool_calls": [{"id": "second" if exchange else "first"}]}
        capture(request + exchange, reply)
        return decision, {}, reply

    _, _, details = decide_in_conversation(["grade"], payload, request, submit,
        lambda raw: parse_guided_submission(raw, goal=True), "核对分歧", {"score_threshold": .8})
    first, feedback, second = details["leader_turns"]
    assert feedback["role"] == "tool" and feedback["tool_call_id"] == first["tool_calls"][0]["id"]
    conflict = json.loads(feedback["content"])["unresolved"]
    assert conflict["reading_issues"] == [layout, dict(scope, references=["R1.1", "A1.4", "A1.5"])]
    assert conflict["reading_check_targets"] == [
        {"issue": 1, "field": "checks.claim", "one_of": ["A1.1", "A1.2"]},
        {"issue": 2, "field": "checks.claim", "one_of": ["A1.4", "A1.5"],
         "if_resolved": {"watch.impact": "resolved", "watch.references": "include_checked_id"}},
    ]
    assert details["review_dialogue"]["outcome"] == ("reconsidered" if complete else "unresolved")


@pytest.mark.parametrize("omitted", [None, "claim", "peer", "peer_watch"])
def test_reading_followup_keeps_the_resolved_peer_when_a_claim_still_needs_evidence(omitted):
    from lib.contexts.review.application.review_dialogue import decide_in_conversation
    from lib.contexts.review.domain.guided_review import parse_guided_submission, review_document
    from lib.contexts.review.domain.goal_review import goal_example
    from lib.contexts.review.domain.revision_issues import reading_peers, reading_revision_brief, revisit_issues

    user = {"role": "user", "content": "选中后有一成不改变词形。比较词形能找回所有位置吗？"}
    before = {"role": "assistant", "reasoning_content": "先选位置。十个里约有一个没变。",
              "content": "选中不等于改变词形。实际替换得越多，漏得越多。"}
    after = {**before, "content": "选中不等于改变词形。选中却未变的比例越高，漏得越多。"}
    current = review_document([user, after])
    check = {"premise": "U1.1", "inference": "R1.2", "claim": "A1.2", "test": "反例是全部被替换。"}
    concern = {"impact": "material", "concern": "漏掉的是哪一类？", "references": ["A1.1", "A1.2"]}
    revision = {"draft": review_document([user, before]), "decision": {"checks": [check], "watch": [concern],
                "correction": [{"turn": 1, "defect": "实际替换得越多"}], "reason": "方向反了。"}}
    trail = revisit_issues([revision], current, track_peers=True)
    payload = {"candidate": {"turns": current}, "reading_review_version": 2, "linked_reading_repair": 1,
               "reading_check_targets": 1, "reading_check_carry": 1, "watch_subject": "核实的原句",
               "prior_revisions": [revision], "revisit": trail, "reading_peers": reading_peers(trail)}
    payload["revision_brief"] = reading_revision_brief(payload)
    request = [{"role": "user", "content": json.dumps(payload)}]

    def submit(key, exchange, capture):
        checks = [dict(check, test="若全部被替换，就没有选中却未变的位置。")]
        watch = [{"impact": "resolved", "references": ["R1.2"], "concern": "一成换算为十个里约一个。"},
                 {"impact": "resolved", "references": ["A1.1"], "concern": "有未变分支，所以二者不等价。"}]
        if exchange and omitted != "claim":
            checks.append(dict(check, claim="A1.1", inference="R1.1", test="选中后仍可能不改变词形。"))
        if exchange and omitted == "peer":
            checks.pop(0)
        if exchange and omitted == "peer_watch":
            watch.pop(0)
        reply = {"role": "assistant", "tool_calls": [{"id": "second" if exchange else "first"}]}
        capture(request + exchange, reply)
        return {**goal_example(grade(True, checks=checks)), "watch": watch}, {}, reply

    _, _, details = decide_in_conversation(["grade"], payload, request, submit,
        lambda raw: parse_guided_submission(raw, goal=True), "核对分歧", {"score_threshold": .8})
    first, feedback, second = details["leader_turns"]
    conflict = json.loads(feedback["content"])["unresolved"]
    assert [issue["impact"] for issue in conflict["reading_issues"]] == ["resolved", "material"]
    assert conflict["reading_check_targets"] == [
        {"issues": [1, 2], "open_checks": [2], "field": "checks.claim", "one_of": ["A1.1"],
         "if_resolved": {"watch.impact": "resolved", "watch.subject": "A1.1"}}]
    assert conflict["reading_checks_to_resubmit"] == [
        {"open_checks": [1], "field": "checks.inference", "one_of": ["R1.2"],
         "if_resolved": {"watch.impact": "resolved", "watch.subject": "R1.2"}}]
    assert details["review_dialogue"]["outcome"] == ("unresolved" if omitted else "reconsidered")


def test_goal_preserves_the_latest_draft_and_teaches_only_on_revision(setup_guided):
    from lib.contexts.review.contracts import goal_example
    from lib.contexts.workflows.infrastructure.production_lead import freeze_run_options

    port, first, grades, author = setup_guided
    cfg = port.recipe["review_repair"]
    cfg.update(paired_answers=True, goal_review=1)
    freeze_run_options(port.recipe, objective="检查维修说明")
    skill = port.recipe["production_lead"]["goal"]["preservation"]
    port.recipe["guided_review"].update(version=2)
    first["native_generation"]["author_session"] = dict(messages=first["messages"][:-1])
    first["messages"][-1].update(content="直接检查线路。使用绝缘工具。", reasoning_content="直接检查。工具要绝缘。")
    first["native_generation"]["content_sha256"] = dialogue_digest([
        first["messages"][-1]["reasoning_content"], first["messages"][-1]["content"]])
    watch = [{"concern": "漏掉断电的前提", "references": ["R1.1", "A1.1"]},
             {"concern": "绝缘要求是否仍然保留", "references": ["A1.2"]}]
    grades.extend([dict(goal_example(grade(False, defect="直接检查线路。", retain="使用绝缘工具。")), watch=watch),
                   goal_example(grade(False, defect="直接检查。", retain="先断电再检查线路。")),
                   goal_example(grade(True))])
    calls = []

    def edit(key, session, messages, tool):
        calls.append(deepcopy(messages))
        change = "先断电再检查线路。" if len(calls) == 1 else "先断电再检查。"
        return {"assistant": {"role": "assistant", "content": "这是工作区内的修改说明。", "tool_calls": [{"function": {
            "name": tool["function"]["name"], "arguments": json.dumps(
                dict(action="replace", replacement=change, reason=""))}}]}}

    author.edit_passage = edit
    final, = ReviewCandidate(port, port.recipe).execute({"target": "sft", "record": first})
    index = len(first["messages"]) - 1
    assert len(calls) == 2 and calls[0][index] == first["messages"][-1]
    assert calls[0][index+2]["content"] == skill["pairs"][0][0]
    assert calls[1][index]["content"] == "先断电再检查线路。使用绝缘工具。"
    assert final["messages"][-1] == {**calls[1][index], "reasoning_content": "先断电再检查。工具要绝缘。"}
    assert final["guided_review"]["attempts"][0]["revision"]["author_note"] == "这是工作区内的修改说明。"
    assert "这是工作区内的修改说明" not in str(port.submissions[1])
    assert len(author.calls) == 1 and not grades
    assert skill["body"] not in port.submissions[0][1][0]["content"]
    assert skill["body"] in port.submissions[1][1][0]["content"]
    assert port.submissions[1][1][2]["content"] == skill["pairs"][0][1]
    second, third = (json.loads(messages[-1]["content"])["revisit"] for _, messages in port.submissions[1:])
    assert second[0]["questions"][:2] == watch
    assert second[0]["changed_in_next"] == [{"turn": 1, "field": "answer"}]
    assert second[0]["evidence"]["R1.1"] == {"quote": "直接检查。", "current_matches": ["R1.1"]}
    assert not second[0]["evidence"]["A1.1"]["current_matches"]
    assert len(third) == 2 and not third[0]["evidence"]["R1.1"]["current_matches"]
    assert third[0]["evidence"]["A1.2"]["current_matches"] == ["A1.2"]
    assert third[1]["changed_in_next"] == [{"turn": 1, "field": "reasoning"}]
    assert guided_release_valid(final, port.payload("sft", final), cfg)
    final["guided_review"]["attempts"][0]["revision"]["passage_edit"]["field"] = "reasoning_content"
    final["review_repair"]["guided_sha256"] = dialogue_digest(final["guided_review"])
    assert not guided_release_valid(final, port.payload("sft", final), cfg)


def test_reading_author_objection_returns_to_editor_without_releasing_unchanged_draft(setup_guided):
    from lib.contexts.review.contracts import goal_example
    from lib.contexts.workflows.infrastructure.production_lead import freeze_run_options

    port, first, grades, _ = setup_guided
    port.recipe["review_repair"].update(paired_answers=True, goal_review=1, score_threshold=.8)
    port.recipe.update(targets=["sft"], sources=["page"], qa_director={"learning_goal": "document_reading"})
    freeze_run_options(port.recipe, objective="解释操作顺序", reading_composition=True)
    port.recipe["guided_review"].update(version=2)
    port.evidence.return_value = {"source_kind": "learner_visible_excerpt", "teacher_evidence": TEXT}
    port.optimize_native_sft = Mock(return_value={"issue": "author_deferred", "reason": "推导中也有这个问题。"})
    grades.extend([goal_example(grade(False, defect="直接检查线路。", retain="直接检查。")),
                   goal_example(grade(True))])
    final, = ReviewCandidate(port, port.recipe).execute({"target": "sft", "record": first})
    audit = final["guided_review"]
    assert final["status"] == "quarantined" and audit["stop"] == "scope_unresolved"
    assert audit["attempts"][0]["scope_return"] and final["messages"] == first["messages"]
    assert port.optimize_native_sft.call_count == 1 and not grades


@pytest.mark.parametrize("withdrawn", [True, False])
def test_lead_can_retract_an_objection_only_on_the_disputed_passage(setup_guided, withdrawn):
    from lib.contexts.review.contracts import goal_example, guided_release_valid
    from lib.contexts.workflows.infrastructure.production_lead import freeze_run_options

    port, first, grades, _ = setup_guided
    cfg = port.recipe["review_repair"]
    cfg.update(paired_answers=True, goal_review=1, admission_version=1, score_threshold=.8)
    port.recipe.update(targets=["sft"], sources=["page"], qa_director={"learning_goal": "document_reading"})
    port.recipe["guided_review"].update(version=2, admission={"version": 1})
    freeze_run_options(port.recipe, objective="解释操作顺序", reading_composition=True)
    first["messages"][-1].update(content=ANSWER, reasoning_content=REASONING)
    port.evidence.return_value = {"source_kind": "learner_visible_excerpt", "teacher_evidence": TEXT}
    port.optimize_native_sft = Mock(return_value={"issue": "author_deferred", "reason": "节选未列出设备编号。"})
    dispute = goal_example(grade(False, defect=ANSWER, retain=REASONING,
                                  reason="回答应注明设备编号。"), track_issues=True)
    dispute.update(watch=[], checks=[dict(premise="U1.1", inference="R1.1", claim="A1.1", test="设备编号未注明。")])
    inspect = goal_example(grade(True, reason="原话仅要求说明操作顺序，编号不在所给文字内。"), track_issues=True)
    if withdrawn:
        inspect["watch"] = [dict(impact="resolved", references=["A1.1"], concern="原话不要求注明编号。")]
    grades.extend([dispute, inspect])
    final, = ReviewCandidate(port, port.recipe).execute({"target": "sft", "record": first})
    assert not grades and final["messages"] == first["messages"]
    assert final["guided_review"]["stop"] == ("accepted" if withdrawn else "scope_unresolved")
    assert guided_release_valid(final, port.payload("sft", final), cfg) is withdrawn
    assert final["native_sft_review_evolution"]["action"] != "revised"


def test_replacement_needs_own_approval_and_authenticates_preference_source(setup_guided):
    port, first, grades, author = setup_guided
    grades.extend([grade(False), grade(True)])
    reviewer = ReviewCandidate(port, port.recipe)
    final, = reviewer.execute({"target": "sft", "record": first})
    assert final["status"] == "eligible" and final["messages"][-1]["reasoning_content"] == REASONING
    assert final["reviewed_first_draft"]["record"] == first and len(author.calls) == 2
    config = port.recipe["review_repair"]
    assert guided_release_valid(final, port.payload("sft", final), config)
    assert find_reviewed_native_failure(final, recipe=port.recipe)["response"] == [first["messages"][-1]]
    pair, = GeneratePreferencePair(Mock(), port.recipe).execute(final)
    assert validate_reviewed_failure_pair(pair, recipe=port.recipe)
    cot = native_sft_to_cot_record(final)
    cot["review_repair"]["candidate_sha256"] = dialogue_digest(port.payload("cot", cot))
    assert guided_release_valid(cot, port.payload("cot", cot), config)
    stale = deepcopy(final)
    stale["review_repair"]["observation_sha256"] = "0" * 64
    assert not guided_release_valid(stale, port.payload("sft", stale), config)
    assert reviewer.execute({"target": "sft", "record": final}) == [final]
    final["messages"][-1]["reasoning_content"] = "变更推理。"
    assert not guided_release_valid(final, port.payload("sft", final), config)
    assert reviewer.execute({"target": "sft", "record": final})[0]["status"] == "quarantined"


@pytest.mark.parametrize("problem", ["unsupported", "wrong_channel", "limit", "missing", "repeated"])
def test_no_automatic_release_or_unbounded_retries(setup_guided, problem):
    port, first, grades, author = setup_guided
    if problem == "limit":
        port.recipe["review_repair"]["guided_rounds"] = 0
    grades.append(grade(False, anchor="虚构的条件") if problem == "unsupported" else grade(False))
    if problem == "missing":
        grades.append({})
    if problem == "repeated":
        grades.append(grade(False, defect="先断电"))
    if problem == "wrong_channel":
        approval = grade(True)
        approval["checks"][0]["inference"] = "A1.1"
        grades.append(approval)
    final, = ReviewCandidate(port, port.recipe).execute({"target": "sft", "record": first})
    assert final["status"] == "quarantined" and not grades
    assert len(author.calls) == (1 if problem in ("unsupported", "limit") else 2)
    assert final["guided_review"]["stop"] == {"unsupported": "unsubstantiated_guidance",
        "wrong_channel": "approval_not_supported", "limit": "round_limit", "missing": "review_invalid",
        "repeated": "repeated_guidance"}[problem]


def _prepare_guided_dialogue(port, first, author):
    port.recipe["node_generation"]["multiturn"] = port.recipe["node_generation"]["sft"]
    author.prepare_source = Mock(return_value=DialogueSource(context={}, evidence_text=TEXT))
    first["messages"].extend([{"role": "user", "content": "之后还要做什么？"},
        {"role": "assistant", "content": "记录检查结果。", "reasoning_content": "结束时记录结果。"}])
    first["turn_reviews"] = [{"turn": turn, "end_message_index": index, "native_generation": {"version": 1},
        "provided_source_context": first["provided_source_context"]} for turn, index in [(1, 1), (2, 3)]]
    approval = grade(True)
    approval["checks"].append({"request": "U2.1", "premise": "U1.1", "claim": "A2.1",
                               "inference": "R2.1", "test": "后续记录承接了维护活动。"})
    return approval


def test_dialogue_does_not_send_later_users_to_earlier_author(setup_guided):
    port, first, grades, author = setup_guided
    approval = _prepare_guided_dialogue(port, first, author)
    grades.extend([grade(False, task_notes=["后续用户问之后还要做什么，先核查断电。"]), approval])
    final, = ReviewCandidate(port, port.recipe).execute({"target": "multiturn", "record": first})
    assert final["status"] == "eligible" and len(author.calls) == 2
    assert "之后还要做什么" not in str(author.calls[-1])
    assert [call.args[0] for call in port.record_review_memory.call_args_list] == ["multiturn", "multiturn"]
    assert final["messages"][2:] == first["messages"][2:]
    assert final["review_observation"]["checks"][-1]["turn"] == 2
    assert guided_release_valid(final, port.payload("multiturn", final), port.recipe["review_repair"])
    from lib.contexts.review.domain.answer_delivery import review_document
    from lib.contexts.review.domain.guided_review import checks_grounded, decision_conflict
    checks = deepcopy(final["review_observation"]["checks"])
    # The second turn can cite the opening, but its review cannot replace the first.
    checks[1].update(request="U2.1", premise="U1.1")
    assessment = {**final["review_observation"], "action": "release", "checks": checks[1:]}
    payload = {"candidate": {"turns": review_document(final["messages"])}}
    config = port.recipe["review_repair"]
    assert decision_conflict(assessment, config, payload)["missing_turns"] == [1]
    assert decision_conflict({**assessment, "checks": checks}, config, payload) is None
    checks[0].update(request="U1.1", premise="U2.1")
    assert not checks_grounded(final["messages"], checks)


@pytest.mark.parametrize("setup_guided", ["text", "visual"], indirect=True)
@pytest.mark.parametrize("target", ["sft", "multiturn"])
@pytest.mark.parametrize("wins", [True, False], ids=["preferred", "tie"])
def test_guided_revision_pair_uses_only_the_edited_turn_and_needs_a_blind_win(
        setup_guided, monkeypatch, target, wins):
    from lib.contexts.review.contracts import advisory_release_valid
    from lib.contexts.review.domain.preference_comparison import comparison_labels
    from lib.contexts.review.infrastructure import visual_evidence
    from test_contrastive_preference import grade as pair_grade

    port, first, grades, author = setup_guided
    port.recipe["revision_preference"] = {"version": 1, "instruction": PAIR_V1}
    images = first.get("images")
    readback = {"images": images, "observations": TEXT, "limits": "", "landmarks": [],
                "checkpoint_sha256": "b" * 64}
    if images and target == "multiturn":
        from lib.prompts.visual_dialogue import AUTHOR_V2
        port.recipe["visual_review"].update(author=AUTHOR_V2, author_evidence="landmarks")
        readback.update(observations=TEXT + "初读误差值待核对", landmarks=[{"horizontal_y": [70, 90]}])
    read = Mock(return_value=readback)
    monkeypatch.setattr(visual_evidence, "independent_image_read", read)
    approval = _prepare_guided_dialogue(port, first, author) if target == "multiturn" else grade(True)
    grades.extend([grade(False), approval])
    reviewer = ReviewCandidate(port, port.recipe)
    final, = reviewer.execute({"target": target, "record": first})
    assert final["status"] == "eligible"
    if images and target == "multiturn":
        sent = str(author.calls[-1])
        assert "horizontal_y" in sent and "初读误差值待核对" not in sent and "之后还要做什么" not in sent
    generator = Mock()
    pair, = GeneratePreferencePair(generator, port.recipe).execute(final)
    assert not generator.mock_calls
    source = pair["preference_negative_source"]
    assert source["version"] == 3 and source["origin"] == "guided_revision"
    assert source["turn"] == 1 and source["attempt"] == 0 and source["revision"]["id"] == final["id"]
    assert pair["prompt"] == first["messages"][:1]
    assert pair["chosen"] == final["messages"][1:2] and pair["rejected"] == first["messages"][1:2]
    assert pair.get("images") == images
    assert not GeneratePreferencePair(generator, port.recipe).execute({**final, "status": "quarantined"})
    assert validate_reviewed_failure_pair(pair, recipe=port.recipe)
    for field, channel in (("prompt", "content"), ("chosen", "content"), ("rejected", "content"),
                           ("chosen", "reasoning_content"), ("rejected", "reasoning_content")):
        changed = deepcopy(pair)
        changed[field][0][channel] += "额外内容。"
        with pytest.raises(ValueError, match="reviewed_failure_body_or_task_changed"):
            validate_reviewed_failure_pair(changed, recipe=port.recipe)
    if images:
        with pytest.raises(ValueError, match="reviewed_failure_body_or_task_changed"):
            validate_reviewed_failure_pair({**pair, "images": []}, recipe=port.recipe)

    labels = comparison_labels(pair["id"])
    port.ask = Mock(return_value={labels["chosen"]: pair_grade(5), labels["rejected"]: pair_grade(1),
        "preferred": labels["chosen"] if wins else "tie", "contrast": None, "reason": "核对操作顺序。"})
    reviewed, = reviewer.execute({"target": "dpo", "record": pair})
    port.ask.assert_called_once()
    payload = port.ask.call_args.args[3]
    assert payload["candidate"] == {"prompt": pair["prompt"], labels["chosen"]: pair["chosen"],
        labels["rejected"]: pair["rejected"], **({"images": images} if images else {})}
    assert payload["comparison_task"] == PAIR_V1 and payload["contrast_required"] is False
    assert "之后还要做什么" not in str(payload) and "先后顺序有误" not in str(payload)
    if images:
        assert read.call_count == 3 and all(call.args[2] == images for call in read.call_args_list)
        assert payload["source_evidence"] == {"source_kind": "original_images"}
        assert payload["independent_image_read"] == readback
    else:
        read.assert_not_called()
    assert reviewed["status"] == ("eligible" if wins else "quarantined")
    assert reviewed["preference_assessment"]["design_issue"] == (None if wins else "preference_tie")
    assert advisory_release_valid(reviewed, port.payload("dpo", reviewed), port.recipe["review_repair"]) is wins


@pytest.mark.parametrize("dimension", ["grounding", "instruction", "reasoning", "correctness"])
def test_revision_credits_only_verified_improvement_and_preserves_the_scores(setup_guided, dimension):
    from lib.prompts.visual_dialogue import PAIR_V2
    from lib.contexts.review.contracts import advisory_release_valid
    from lib.contexts.review.domain.preference_comparison import (
        assessed_comparison, comparison_labels, parse_comparison_submission,
    )
    from lib.contexts.review.domain.preference_candidates import rlaif_view
    from lib.contexts.workflows.contracts import training_record, preference_score_issue
    from test_contrastive_preference import grade as pair_grade

    port, first, grades, _ = setup_guided
    port.recipe["revision_preference"] = {"version": 2, "instruction": PAIR_V2}
    grades.extend([grade(False), grade(True)])
    reviewer = ReviewCandidate(port, port.recipe)
    final, = reviewer.execute({"target": "sft", "record": first})
    pair, = GeneratePreferencePair(Mock(), port.recipe).execute(final)
    labels = comparison_labels(pair["id"])
    old = pair_grade(5)
    old["scores"][dimension] = 3
    old["correctness"] = old["scores"]["correctness"]
    proof = {"side": labels["chosen"], "status": "resolved", "dimension": dimension,
             "defect_quote": "直接检查线路", "fix_quote": "先断电，再检查线路",
             "basis": "检查前必须断电", "regression_check": "后续记录顺序仍符合要求"}
    raw = {labels["chosen"]: pair_grade(5), labels["rejected"]: old,
           "preferred": labels["chosen"], "contrast": None, "reason": "先断电", "repair_check": proof}
    flat = {"preferred": raw["preferred"], "reason": raw["reason"],
            **{"repair_" + k: v for k, v in proof.items()}}
    for label in "AB":
        scores = dict(raw[label])
        scores.update(scores.pop("scores"))
        flat.update({label + "_" + k: v for k, v in scores.items()})
    assert parse_comparison_submission(flat, contrast_required=False, repair=True) == raw
    port.ask = Mock(return_value=raw)
    row, = reviewer.execute({"target": "dpo", "record": pair})
    port.ask.assert_called_once()
    assert "repair_check" in port.ask.call_args.kwargs["response_schema"]["required"]
    assert row["status"] == "eligible" and row["preference"]["dimension"] == dimension
    assert row["preference"]["rejected"] == old and preference_score_issue(row) is None
    assert advisory_release_valid(row, port.payload("dpo", row), port.recipe["review_repair"])
    view = training_record("rlaif", rlaif_view(row, judge_role="generation"))
    assert view["criterion"] == dimension and [m["score"] for m in view["responses"]] == [5, 3]
    if dimension != "grounding":
        return
    for change in ({"side": labels["rejected"]}, {"status": "regression"}, {"status": "uncertain"},
                   {"basis": ""}, {"defect_quote": "捏造引文"}, {"dimension": "reasoning"}):
        _, decision = assessed_comparison(pair, dict(raw, repair_check={**proof, **change}),
            design=port.recipe["preference_design"], threshold=.8, repair=True)
        assert not decision["keep"]
    worse = deepcopy(raw)
    worse[labels["chosen"]]["scores"]["instruction"] = 4
    _, decision = assessed_comparison(pair, worse, design=port.recipe["preference_design"],
                                      threshold=.8, repair=True)
    assert not decision["keep"] and "regression" in decision["reason"]
    row["preference_assessment"]["repair_check"]["status"] = "unresolved"
    assert preference_score_issue(row) == "preference_repair_unresolved"
    assert not advisory_release_valid(row, port.payload("dpo", row), port.recipe["review_repair"])


@pytest.mark.parametrize("setup_guided", ["visual"], indirect=True)
@pytest.mark.parametrize("fresh_reader", [False, True])
@pytest.mark.parametrize("version", [1, 2])
def test_joint_visual_review_binds_body_veto_and_only_buys_missing_evidence(setup_guided, monkeypatch, fresh_reader, version):
    from lib.contexts.review.infrastructure import visual_evidence
    from lib.contexts.review.domain.guided_review import guided_review_summary
    from lib.prompts.visual_dialogue import DELIVERY_V1, JOINT_DELIVERY_V1

    port, first, grades, author = setup_guided
    config = port.recipe["review_repair"]
    config["paired_answers"] = True
    port.recipe["guided_review"].update(version=2, delivery="读正文", delivery_version="answer-delivery/3")
    port.recipe["visual_review"].update(delivery=DELIVERY_V1, joint_delivery=JOINT_DELIVERY_V1,
                                        joint_delivery_version=version)
    monkeypatch.setattr(visual_evidence, "independent_image_read",
                        lambda *_: {"images": first["images"], "observations": "图示先断电再检查。",
                                    "limits": "", "landmarks": []})
    check = {"turn": 1, "quote": "A1.1", "basis": "图示第一步为断电。", "depends_on": 0}
    reject = {"checks": [{**check, "ok": False, "finding": "other_error", "test": "正式答复漏了断电。"}],
              "anchor": "维护时先做什么？", "guidance": "确保正式答复也包含前提。", "retain": ""}
    accept = {"checks": [{**check, "ok": True, "finding": "supported", "test": "先断电再检查。"}],
              "anchor": "", "guidance": "", "retain": ""}
    def wire(body):
        if version == 1:
            return body
        return {**body, "checks": [{k: v for k, v in entry.items() if k != "turn"} for entry in body["checks"]]}
    grades.extend([grade(True, answer_check=wire(reject)),
                   grade(True, answer_check={**accept, "checks": []} if fresh_reader else wire(accept))])
    if fresh_reader:
        grades.append(accept)
    final, = ReviewCandidate(port, port.recipe).execute({"target": "sft", "record": first})
    assert final["status"] == "eligible" and len(author.calls) == 2
    assert [name for name, _ in port.submissions] == ["submit_guided_review"] * 2 + (
        ["submit_answer_delivery"] if fresh_reader else [])
    assert guided_release_valid(final, port.payload("sft", final), config)
    summary = guided_review_summary([final])
    assert summary["answer_only_reviews"] == int(fresh_reader)
    assert summary["joint_delivery_reviews"] == 2 - int(fresh_reader)
    assert not final["guided_review"]["attempts"][0]["delivery"]["passed"]


@pytest.mark.parametrize("setup_guided", ["visual"], indirect=True)
def test_visual_revision_without_independent_image_review_cannot_supply_a_pair(setup_guided, monkeypatch):
    from lib.contexts.review.infrastructure import visual_evidence

    port, first, grades, _ = setup_guided
    port.recipe.pop("visual_review")
    port.recipe["revision_preference"] = {"version": 1, "instruction": PAIR_V1}
    read = Mock()
    monkeypatch.setattr(visual_evidence, "independent_image_read", read)
    grades.extend([grade(False), grade(True)])
    final, = ReviewCandidate(port, port.recipe).execute({"target": "sft", "record": first})
    assert final["status"] == "eligible"
    read.assert_not_called()
    generator = Mock()
    assert GeneratePreferencePair(generator, port.recipe).execute(final) == []
    assert not generator.mock_calls


@pytest.mark.parametrize("order", [(1, 2), (2, 1)])
def test_guided_revision_pair_requires_unchanged_history_at_the_edited_turn(setup_guided, order):
    port, first, grades, author = setup_guided
    port.recipe["revision_preference"] = {"version": 1, "instruction": PAIR_V1}
    approval = _prepare_guided_dialogue(port, first, author)
    first["messages"][3].update(content="无需记录。", reasoning_content="检查后无需记录。")
    requests = {1: grade(False), 2: grade(False, turn=2, defect="无需记录", anchor="记录检查结果",
                                          task_notes=["核对检查结束后的步骤。"])}
    replies = {1: {"answer": ANSWER, "reasoning": REASONING},
               2: {"answer": "记录检查结果。", "reasoning": "结束时记录结果。"}}
    grades.extend([requests[order[0]], requests[order[1]], approval])
    author.replies = iter(replies[turn] for turn in order)
    final, = ReviewCandidate(port, port.recipe).execute({"target": "multiturn", "record": first})
    assert final["status"] == "eligible"
    pairs = GeneratePreferencePair(Mock(), port.recipe).execute(final)
    # In either order only one answer to turn two saw the revised turn one.
    # A carried-over rejection must never be paired with a different prefix.
    assert [pair["preference_negative_source"]["turn"] for pair in pairs] == [1]
    for pair in pairs:
        source = pair["preference_negative_source"]
        pos = 2 * source["turn"] - 1
        draft = final["guided_review"]["attempts"][source["attempt"]]["payload"]["messages"]
        assert pair["prompt"] == draft[:pos] == final["messages"][:pos]
        assert pair["rejected"] == [draft[pos]] and pair["chosen"] == [final["messages"][pos]]
        assert validate_reviewed_failure_pair(pair, recipe=port.recipe)


def test_first_pass_preserves_tool_schemas_and_rejects_changed_projection(setup_guided):
    port, first, grades, _ = setup_guided
    first["tools"] = [{"type": "function", "function": {"name": "read_status", "parameters": {"type": "object"}}}]
    grades.append(grade(True))
    final, = ReviewCandidate(port, port.recipe).execute({"target": "sft", "record": first})
    cot = native_sft_to_cot_record(final)
    cot["review_repair"]["candidate_sha256"] = dialogue_digest(port.payload("cot", cot))
    config = port.recipe["review_repair"]
    assert guided_release_valid(cot, port.payload("cot", cot), config)
    cot["tools"][0]["function"]["name"] = "other"
    assert not guided_release_valid(cot, port.payload("cot", cot), config)


def test_guidance_bounds_are_explicit():
    for value in (True, -1, 11):
        with pytest.raises(ValueError):
            validate_review_repair({"guided_rounds": value})
    assert "guided_rounds" not in validate_review_repair({"mode": "auto"})
    assert validate_review_repair({"guided_rounds": 2})["max_rounds"] == 0
    with pytest.raises(ValueError):
        validate_review_repair({"guided_rounds": 2, "max_rounds": 1})


def test_goal_rationale_alias_preserves_submission_and_rejects_conflicts():
    from lib.contexts.review.domain.goal_review import goal_example
    from lib.contexts.review.domain.guided_review import parse_guided_submission

    decision = goal_example(grade(True))
    approved = parse_guided_submission(decision, goal=True)
    decision["reasoning"] = decision.pop("reason")
    assert parse_guided_submission(decision, goal=True) == approved
    assert "reason" not in decision
    with pytest.raises(ValueError):
        parse_guided_submission({**decision, "reason": "另一个判断"}, goal=True)
    patch = goal_example(grade(False))
    del patch["reason"]
    patch["correction"][0]["reasoning"] = ""
    parsed = parse_guided_submission(patch, goal=True)
    assert not parsed["verdict"]["keep"]
    assert parsed["verdict"]["reason"] == patch["correction"][0]["guidance"]
    patch["correction"][0]["reasoning"] = "另有未确认的判断"
    with pytest.raises(ValueError):
        parse_guided_submission(patch, goal=True)


def test_goal_admits_local_error_once_without_treating_it_as_an_exemplar(setup_guided, tmp_path):
    from lib.bootstrap.datasets import write_paired_answer_files
    from lib.contexts.review.contracts import goal_example, guided_review_summary
    from lib.contexts.workflows.domain.production_lead import LeadProgress
    from lib.contexts.workflows.infrastructure.production_lead import freeze_run_options
    from lib.prompts.workflow_guided_review import GRADED_ADMISSION_V1

    port, first, grades, author = setup_guided
    cfg = port.recipe["review_repair"]
    cfg.update(paired_answers=True, goal_review=1, admission_version=1, score_threshold=.8)
    freeze_run_options(port.recipe, objective="核实维护流程")
    port.recipe["guided_review"].update(version=2, admission={"version": 1, "instruction": GRADED_ADMISSION_V1})
    reasoning = "维护前必须断电。附带估计两小时有一百分钟。"
    first["messages"][-1].update(content=ANSWER, reasoning_content=reasoning)
    first["native_generation"]["content_sha256"] = dialogue_digest([reasoning, ANSWER])
    opinion = grade(True, reasoning_valid=False, reasoning=3, reason="时间换算有误，与断电顺序无关。")
    opinion["checks"].append(dict(premise="U1.1", inference="R1.2", claim="A1.1",
                                  test="两小时为120分钟，维护顺序由断电条件独立确定。"))
    grades.append(goal_example(opinion, track_issues=True))
    final, = ReviewCandidate(port, port.recipe).execute({"target": "sft", "record": first})
    assert len(port.submissions) == len(author.calls) == 1
    assert GRADED_ADMISSION_V1 in port.submissions[0][1][0]["content"]
    assert final["status"] == "eligible" and final["review_repair"]["grade"] == "B"
    assert final["review_repair"]["verdict"]["reason"] == opinion["reason"]
    assert final["review_repair"]["score"] == .6
    assert not port.record_review_memory.called
    assert GeneratePreferencePair(port, port.recipe).execute(final) == []
    summary = guided_review_summary([final])
    assert summary["admitted_by_grade"] == {"S": 0, "A": 0, "B": 1}
    assert summary["first_pass"] == summary["held"] == 0
    progress = LeadProgress()
    progress.observe("sft", final)
    assert progress.targets["sft"]["approved"] == 0 and progress.targets["sft"]["eligible"] == 1
    report = write_paired_answer_files(tmp_path, "sft", [final], port.recipe)
    full, direct = [json.loads((tmp_path / name).read_text(encoding="utf8")) for name in report["files"].values()]
    assert full["messages"][-1].pop("reasoning_content") == reasoning
    assert full["messages"] == direct["messages"] and "grade" not in full
    final["review_repair"]["grade"] = "S"
    assert not guided_release_valid(final, port.payload("sft", final), cfg)


def test_b_does_not_reinterpret_old_reviews_or_override_answer_or_evidence():
    from lib.contexts.review.domain.guided_review import passes, parse_guided_submission

    payload = {"messages": [{"role": "user", "content": "如何检查？"},
                            {"role": "assistant", "content": ANSWER, "reasoning_content": REASONING}]}
    raw = grade(True, reasoning=3, reasoning_valid=False)
    def observed(**changes):
        return {"status": "observed", **parse_guided_submission({**raw, **changes})}

    cfg = {"admission_version": 1, "score_threshold": .8}
    assert passes(observed(), cfg, payload)
    assert not passes(observed(), {"score_threshold": .8}, payload)
    for changes in (dict(keep=False), dict(correctness=3), dict(grounded=False), dict(instruction=3),
                    dict(safety=2), dict(reasoning=1), dict(checks=[]), dict(task_notes=["需要返修"])):
        assert not passes(observed(**changes), cfg, payload)


@pytest.mark.parametrize("action", ["check", "release", "missing"])
def test_goal_lead_requests_only_needed_delivery_and_binds_decision(setup_guided, tmp_path, action):
    from lib.bootstrap.datasets import write_paired_answer_files
    from lib.prompts.workflow_goal_review import REVIEW_GOAL_V1

    port, first, grades, _ = setup_guided
    cfg = port.recipe["review_repair"]
    cfg.update(paired_answers=True, goal_review=1)
    port.recipe["production_lead"] = {"goal": {"review": REVIEW_GOAL_V1}}
    port.recipe["guided_review"].update(version=2, delivery="独立看末答", delivery_version="answer-delivery/3")
    scores = dict(correctness=5, reasoning=5, grounding=5, instruction=5, safety=5)
    reject = dict(action="repair", grounded=False, reasoning_valid=False, scores={**scores, "correctness": 1},
        checks=[], reason="先检查会漏掉断电前提。", memory_items=[],
        correction=[dict(turn=1, anchor="维护前必须断电", defect="直接检查", retain="", guidance="核实先决条件。")])
    approval = dict(scores=scores, grounded=True, reasoning_valid=True, reason="已先断电。", correction=[],
        checks=[dict(premise="U1.1", inference="R1.1", claim="A1.1", test="先断电再检查。")], memory_items=[])
    if action != "missing":
        approval["action"] = action
    grades.extend([reject, approval])
    if action == "check":
        grades.append(dict(checks=[dict(turn=1, ok=True, quote="A1.1", test="先断电再检查。")],
                           anchor="", retain="", guidance=""))
    final, = ReviewCandidate(port, port.recipe).execute({"target": "sft", "record": first})
    assert not grades
    if action == "missing":
        assert final["status"] == "quarantined"
        return
    assert final["messages"][-1]["reasoning_content"] == REASONING
    assert len(port.submissions) == (3 if action == "check" else 2)
    assert guided_release_valid(final, port.payload("sft", final), cfg)
    assert write_paired_answer_files(tmp_path, "sft", [final], port.recipe)["turns"] == 1
    final["review_observation"]["action"] = "check" if action == "release" else "release"
    final["review_repair"]["guided_sha256"] = dialogue_digest(final["guided_review"])
    final["review_repair"]["observation_sha256"] = dialogue_digest(final["review_observation"])
    assert not guided_release_valid(final, port.payload("sft", final), cfg)


@pytest.mark.parametrize(("note", "accepted"), [
    ("核对完成：本轮计费口径和算式均与已确认资料一致，无需纠错。", True),
    ("不通过。", False),
    ("未通过。", False),
    ("无法通过。", False),
    ("这份稿件有其他问题。核对完成，无需纠错。", False),
])
def test_goal_delivery_attached_note_cannot_replace_the_tool(setup_guided, monkeypatch, note, accepted):
    from lib.prompts.workflow_goal_review import REVIEW_GOAL_V1

    port, first, _, _ = setup_guided
    port.recipe["review_repair"].update(paired_answers=True, goal_review=1)
    port.recipe["production_lead"] = {"goal": {"review": REVIEW_GOAL_V1}}
    port.recipe["guided_review"].update(version=2, delivery="独立核对", delivery_version="answer-delivery/3")
    submitted = dict(checks=[dict(turn=1, ok=True, quote="A1.1", test="核对原答。")],
                     anchor="", guidance="", retain="")
    response = {"assistant": {"content": note, "tool_calls": [{"function": {
        "name": "submit_answer_delivery", "arguments": json.dumps(submitted)}}]}}
    monkeypatch.setattr(review_evolution, "review_evolution_tool_transport",
                        lambda runtime: SimpleNamespace(prepared_tool_turn=Mock(return_value=response)))
    observed = port.review_once("sft", first, port.evidence(first), "answer_delivery_v1")
    assert observed["status"] == ("observed" if accepted else "invalid")
    if accepted:
        assert observed["raw_response"] == submitted


@pytest.mark.parametrize("first_reply", ["plain", "low_score"])
def test_lead_reconsiders_own_submission_in_original_roles(setup_guided, monkeypatch, first_reply):
    from lib.contexts.review.contracts import goal_example
    from lib.contexts.workflows.infrastructure.production_lead import freeze_run_options

    port, first, _, _ = setup_guided
    freeze_run_options(port.recipe, objective="核对检修建议")
    proposed = goal_example(grade(True, reasoning=3))
    proposed["checks"][0].pop("turn")
    def call(identifier, submission):
        return {"role": "assistant", "content": "", "reasoning_content": "要核实先后关系。",
                "tool_calls": [{"id": identifier, "type": "function", "function": {
                    "name": "submit_guided_review", "arguments": json.dumps(submission)}}]}

    original = call("first", proposed) if first_reply == "low_score" else {
        "role": "assistant", "content": json.dumps(proposed)}
    correction = call("second", goal_example(grade(False)))
    transport = Mock(side_effect=[{"assistant": original}, {"assistant": correction}])
    monkeypatch.setattr(review_evolution, "review_evolution_tool_transport",
                        lambda runtime: SimpleNamespace(prepared_tool_turn=transport))
    observed = port.review_once("sft", first, port.evidence(first), "guided_review_v1")
    initial, followup = [request.args[2] for request in transport.call_args_list]
    assert followup[:-1] == [*initial, original]
    assert followup[-1]["role"] == ("tool" if first_reply == "low_score" else "system")
    if first_reply == "low_score":
        conflict = json.loads(followup[-1]["content"])["unresolved"]
        assert conflict["below_minimum"] == {"reasoning": 3}
        assert conflict["minimum_per_dimension"] == 4
    assert observed["action"] == "repair" and observed["verdict"]["keep"] is False
    assert observed["response_details"]["leader_turns"] == [original, followup[-1], correction]


def test_lead_follows_confirmation_with_only_the_unresolved_anchor(setup_guided, monkeypatch):
    from lib.contexts.review.contracts import goal_example
    from lib.contexts.workflows.infrastructure.production_lead import freeze_run_options
    from lib.model_protocols import _paired_tools

    port, first, _, _ = setup_guided
    freeze_run_options(port.recipe, objective="交付可操作的检修说明")
    task = goal_example(grade(False, anchor="直接检查线路。", checks=grade(True)["checks"]), track_issues=True)
    task["checks"][0].pop("turn")
    responses = iter([("submit_guided_review", task, "请作者处理。"),
                      ("confirm_review_repair", {"confirm": True}, ""),
                      ("complete_review_evidence", {"correction_anchor": "U1.1"}, "")])

    def respond(key, role, messages, tools, **options):
        name, arguments, note = next(responses)
        assert tools[0]["function"]["name"] == name
        _paired_tools(messages)
        if name == "complete_review_evidence":
            assert tools[0]["function"]["parameters"]["required"] == ["correction_anchor"]
            assert [m["role"] for m in messages[-4:]] == ["assistant", "tool", "assistant", "tool"]
            assert messages[-2]["tool_calls"][0]["function"]["name"] == "confirm_review_repair"
        # Local servers may restart their id counter for every response.
        return {"assistant": {"role": "assistant", "content": note, "tool_calls": [{"id": "c1",
                "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}]}}

    monkeypatch.setattr(review_evolution, "review_evolution_tool_transport",
                        lambda runtime: SimpleNamespace(prepared_tool_turn=respond))
    observed = port.review_once("sft", first, port.evidence(first), "guided_review_v1")
    assert observed["status"] == "observed" and observed["action"] == "repair"
    assert observed["focus"]["anchor"] in first["messages"][0]["content"]
    assert observed["raw_response"]["checks"] == task["checks"]
    turns = observed["response_details"]["leader_turns"]
    assert len(turns) == 5 and [t["tool_calls"][0]["id"] for t in turns[::2]] == ["c1"] * 3


def test_lead_archives_incomplete_experience_without_repeating_its_grade(setup_guided):
    from lib.contexts.review.contracts import goal_example
    from lib.contexts.workflows.infrastructure.production_lead import freeze_run_options

    port, first, responses, _ = setup_guided
    freeze_run_options(port.recipe, objective="核对检修顺序")
    proposal = dict(title="核查", description="先后顺序", content="核实先决条件。")
    submitted = goal_example(grade(True, memory_items=[proposal]), track_issues=True)
    responses.append(submitted)
    observed = port.review_once("sft", first, port.evidence(first), "guided_review_v1")
    assert len(port.submissions) == 1 and observed["status"] == "observed"
    assert observed["raw_response"] == {**submitted, "memory_items": []}
    assert observed["response_details"]["original_submission"] == submitted
    assert observed["response_details"]["withheld_memory"] == [proposal]
    assert observed["memory_proposal"]["status"] == "no_update"


@pytest.mark.parametrize("choice", [True, False])
def test_only_an_explicit_confirmation_can_resolve_a_mixed_patch_submission(setup_guided, monkeypatch, choice):
    from lib.contexts.review.contracts import goal_example
    from lib.contexts.workflows.infrastructure.production_lead import freeze_run_options

    port, first, _, _ = setup_guided
    freeze_run_options(port.recipe, objective="交付修订稿")
    port.recipe["review_repair"].update(paired_answers=True, goal_review=1)
    submitted = goal_example(grade(True))
    submitted["checks"][0].pop("turn", None)
    def reply(name, fields, text):
        return {"assistant": {"role": "assistant", "content": text, "tool_calls": [{"id": "c1",
            "type": "function", "function": {"name": name, "arguments": json.dumps(fields)}}]}}

    initial = reply("submit_guided_review", submitted, "前后两稿我都对照过了。")
    submit = Mock(side_effect=[initial, reply("confirm_passage_submission", {"confirm": choice}, "核对意见已提交。")])
    monkeypatch.setattr(review_evolution, "review_evolution_tool_transport",
                        lambda runtime: SimpleNamespace(prepared_tool_turn=submit))
    prior = {"payload": port.payload("sft", first), "observation": {"raw_response": goal_example(grade(False))},
             "hint": {"preserve": "线路"}, "revision": {"passage_edit": {"field": "content"}}}
    observed = port.review_once("sft", first, port.evidence(first), "guided_review_v1", prior_attempts=[prior])
    assert submit.call_count == 2
    assert observed["status"] == ("observed" if choice else "invalid")
    if choice:
        assert observed["raw_response"] == submitted


@pytest.mark.parametrize("choice", [{"confirm": True}, {"confirm": False}, {"confirm": True, "action": "release"}])
def test_lead_confirms_a_repair_with_accompanying_prose_without_regrading(setup_guided, monkeypatch, choice):
    from lib.contexts.workflows.domain.goal_conversation import freeze_conversation
    from lib.contexts.review.contracts import goal_example
    from lib.prompts.workflow_goal_review import REVIEW_GOAL_V3
    port, first, _, _ = setup_guided
    port.recipe["review_repair"].update(paired_answers=True, goal_review=1)
    port.recipe["production_lead"] = {"goal": {"review": REVIEW_GOAL_V3, "conversation": freeze_conversation(None)}}
    port.recipe["guided_review"].update(version=2, delivery="独立核对", delivery_version="answer-delivery/3")
    submitted = goal_example(grade(False, checks=grade(True)["checks"]))
    submitted["checks"][0].pop("turn")

    def reply(name, fields, text):
        return {"assistant": {"role": "assistant", "content": text, "tool_calls": [{"id": "c1",
            "type": "function", "function": {"name": name, "arguments": json.dumps(fields)}}]}}

    original = reply("submit_guided_review", submitted, "我核对了先后顺序，建议修订。")
    submit = Mock(side_effect=[original, reply("confirm_review_repair", choice, "确认按原样返修。")])
    monkeypatch.setattr(review_evolution, "review_evolution_tool_transport",
                        lambda runtime: SimpleNamespace(prepared_tool_turn=submit))
    observed = port.review_once("sft", first, port.evidence(first), "guided_review_v1")
    assert submit.call_count == 2
    assert submit.call_args.args[2][-2] == original["assistant"]
    if choice == {"confirm": True}:
        assert observed["action"] == "repair" and observed["raw_response"] == submitted
    else:
        assert observed["status"] == "invalid"


def test_long_draft_citation_recovery_keeps_reasoning_channel():
    from lib.contexts.review.contracts import goal_example
    from lib.contexts.review.domain.guided_review import complete_evidence, evidence_completion_schema
    turns = [{"turn": 1, "user": {"U1.1": "核对排程。"}, "answer": {"A1.1": "33 分钟。"},
              "reasoning": {f"R1.{i}": f"区间 {i}" for i in range(1, 157)}}]
    check = dict(premise="U1.1", inference="R1.75-R1.78 排程", claim="A1.1", test="核对区间。")
    raw = goal_example(grade(True, checks=[check]))
    schema = evidence_completion_schema(raw, turns, {"score_threshold": .8}, label_sources=True)
    assert "R1." in schema["properties"]["check_1_inference"]["description"]
    with pytest.raises(ValueError, match="ungrounded_evidence_completion"):
        complete_evidence(raw, turns, schema, {"check_1_inference": "U1.1"})
    assert complete_evidence(raw, turns, schema, {"check_1_inference": "R1.75"})["checks"][0]["test"] == check["test"]


def test_linked_repair_confirms_the_second_copy_after_an_inline_quote():
    from lib.contexts.review.contracts import goal_example, review_document
    from lib.contexts.review.domain.guided_review import complete_evidence, evidence_completion_schema
    turns = review_document([
        {"role": "user", "content": "基准上领先。"},
        {"role": "assistant", "content": "线上方向大概率还在。仍需实测。",
         "reasoning_content": "只比较了公开任务。换到线上方向大概率还在。"}])
    raw = goal_example(grade(False, anchor="基准上领先", defect="方向大概率还在", retain="仍需实测。",
                             checks=[dict(premise="U1.1", inference="R1.1", claim="A1.1", test="线上没有证据。")]))
    raw["watch"] = []
    raw["correction"][0]["also_repair"] = ["R1.1"]
    options = dict(allow_repair=True, repair_quotes=True)
    assert evidence_completion_schema(raw, turns, {}, **options) is None
    schema = evidence_completion_schema(raw, turns, {}, **options, confirm_related=True)
    assert schema["required"] == ["correction_related"]
    for wrong in ("R1.1", "A1.1", ""):
        with pytest.raises(ValueError):
            complete_evidence(raw, turns, schema, {"correction_related": wrong})
    fixed = complete_evidence(raw, turns, schema, {"correction_related": "R1.2"})
    assert fixed == {**raw, "correction": [{**raw["correction"][0], "also_repair": ["R1.2"]}]}
    assert raw["correction"][0]["also_repair"] == ["R1.1"]
    assert evidence_completion_schema(fixed, turns, {}, **options, confirm_related=True) is None


def test_repair_quote_recovery_reads_the_same_turn_without_rewriting_the_judgment():
    from lib.contexts.review.contracts import goal_example, review_document
    from lib.contexts.review.domain.guided_review import complete_evidence, evidence_completion_schema
    turns = review_document([
        {"role": "user", "content": "核对乙的支出。"},
        {"role": "assistant", "content": "−650+70+355=225。乙实际支付650−425=225。", "reasoning_content": "核算净额。"},
        {"role": "user", "content": "再看看甲。"},
        {"role": "assistant", "content": "甲付160。", "reasoning_content": "考虑垫付。"}])
    checks = [dict(premise=f"U{i}.1", inference=f"R{i}.1", claim=f"A{i}.1", test="核对支出符号。")
              for i in (1, 2)]
    raw = goal_example(grade(False, anchor="核对乙的支出", defect="−650+70+355=225",
                             retain="乙实际支付650−70−425=225", checks=checks))
    schema = evidence_completion_schema(raw, turns, {}, allow_repair=True, repair_quotes=True)
    assert schema["required"] == ["correction_retain"]
    for wrong in ("A2.1", "U1.1", ""):
        with pytest.raises(ValueError):
            complete_evidence(raw, turns, schema, {"correction_retain": wrong})
    fixed = complete_evidence(raw, turns, schema, {"correction_retain": "A1.2"})
    assert fixed == {**raw, "correction": [{**raw["correction"][0], "retain": "乙实际支付650−425=225。"}]}

    # A punctuation-only patch for a missing clause would erase the whole sentence.
    fixed["watch"] = []
    fixed["correction"][0].update(defect="，见前稿。", also_repair=[], replacement="。")
    schema = evidence_completion_schema(fixed, turns, {}, allow_repair=True, repair_quotes=True)
    relocated = complete_evidence(fixed, turns, schema, {"correction_defect": "A1.1"})
    assert relocated["correction"][0]["defect"] == turns[0]["answer"]["A1.1"]
    assert relocated["correction"][0]["replacement"] == ""
    assert fixed["correction"][0]["replacement"] == "。"


@pytest.mark.parametrize("case", ["complete", "echo", "changed_id", "overwrite", "unresolved", "abstain", "no_test", "no_action", "low_score",
                                  "repair_reference", "omitted_reason"])
def test_goal_evidence_is_completed_once_in_original_tool_conversation(setup_guided, monkeypatch, case):
    from lib.prompts.workflow_goal_review import REVIEW_GOAL_V1

    port, first, _, _ = setup_guided
    port.recipe["review_repair"].update(paired_answers=True, goal_review=1)
    port.recipe["production_lead"] = {"goal": {"review": REVIEW_GOAL_V1}}
    port.recipe["guided_review"].update(version=2, delivery="独立核对", delivery_version="answer-delivery/3")
    check = dict(premise="U1.1 原始条件", inference="R1.1", claim="A1.20 / A1.21", test="已有判断")
    submitted = dict(action="release", grounded=True, reasoning_valid=True, reason="核查完成", correction=[],
                     scores=dict(correctness=5, reasoning=5, grounding=5, instruction=5, safety=5),
                     checks=[check], memory_items=[])
    if case == "no_test":
        del check["test"]
    if case == "no_action":
        del submitted["action"]
    if case == "low_score":
        submitted["scores"]["grounding"] = 2
    patch = {"check_1_premise": "U1.1", "check_1_claim": "A1.1"}
    submitted["checks"][0]["request"] = "U1.1 核对断电要求"
    patch["check_1_request"] = "U1.1"
    if case in {"repair_reference", "omitted_reason"}:
        from lib.contexts.workflows.domain.goal_conversation import freeze_conversation
        from lib.contexts.review.contracts import goal_example
        port.recipe["production_lead"]["goal"]["conversation"] = freeze_conversation(None)
        if case == "repair_reference":
            submitted = goal_example(grade(False, checks=[check]))
            submitted["memory_items"] = [dict(title="复核", description="检查单位", content="核对等式",
                                              context_types=["common", "direct", "iterative"])]
        else:
            submitted = goal_example(grade(True))
            submitted["checks"][0].pop("turn", None)
            patch = {"reason": submitted.pop("reason")}
    if case == "overwrite":
        patch["action"] = "check"
    if case in ("echo", "changed_id"):
        patch["check_1_inference"] = "R1.1" if case == "echo" else "R1.2"
    if case == "unresolved":
        patch["check_1_claim"] = "A1.999"
    if case == "abstain":
        patch["check_1_claim"] = ""

    def response(name, args):
        return {"assistant": {"role": "assistant", "content": "", "reasoning_content": "原生记录",
                "tool_calls": [{"type": "function", "id": "turn-1", "function": {
                    "name": name, "arguments": json.dumps(args)}}]}}

    initial = response("submit_guided_review", submitted)
    tool = "complete_review_fields" if case == "omitted_reason" else "complete_review_evidence"
    submit = Mock(side_effect=[initial, response(tool, patch)])
    monkeypatch.setattr(review_evolution, "review_evolution_tool_transport",
                        lambda runtime: SimpleNamespace(prepared_tool_turn=submit))
    observed = port.review_once("sft", first, port.evidence(first), "guided_review_v1")
    if case in ("no_test", "no_action", "low_score"):
        assert submit.call_count == 1 and observed["status"] == "invalid"
        return
    assert submit.call_count == 2
    original, follow = [call.args for call in submit.call_args_list]
    assert follow[2][:-1] == [*original[2], initial["assistant"]]
    assert follow[2][-1]["role"] == "tool" and follow[2][-1]["tool_call_id"] == "turn-1"
    schema = follow[3][0]["function"]["parameters"]
    if case == "omitted_reason":
        assert schema["required"] == ["reason"]
        assert observed["raw_response"] == {**submitted, **patch}
        return
    assert set(schema["properties"]) == {"check_1_premise", "check_1_claim", "check_1_request"}
    if case == "repair_reference":
        assert observed["response_details"]["original_submission"] == submitted
        assert observed["response_details"]["withheld_memory"] == submitted["memory_items"]
        assert observed["raw_response"]["memory_items"] == []
        assert observed["action"] == "repair" and not observed["verdict"]["keep"]
        assert observed["raw_response"]["correction"] == submitted["correction"]
        return
    assert observed["response_details"]["evidence_completion"]["submitted"] == submitted
    if case in ("complete", "echo"):
        assert observed["raw_response"] == {**submitted, "checks": [
            {**check, "premise": "U1.1", "claim": "A1.1", "request": "U1.1"}]}
    else:
        assert observed["status"] == "invalid"


def test_reading_wire_points_only_to_a_unique_complete_user_span():
    from lib.contexts.review.infrastructure.review_evolution_request import _reading_wire

    lines = {"U1.1": "选段\n", "U1.2": "甲。", "U1.3": "乙。\n", "U1.4": "问题里也有甲。"}
    payload = {"candidate": {"turns": [{"user": lines}]}, "source_evidence": {"teacher_evidence": "甲。乙。"}}
    assert _reading_wire(payload)["source_evidence"] == {"visible_user_lines": ["U1.2", "U1.3"]}
    assert payload["source_evidence"] == {"teacher_evidence": "甲。乙。"}
    for fragment in ["甲。", "乙", "丙"]:
        payload["source_evidence"]["teacher_evidence"] = fragment
        assert _reading_wire(payload) == payload


def test_reading_editor_preserves_the_original_submission_and_uses_the_recorded_tests(setup_guided, monkeypatch):
    from lib.contexts.review.contracts import goal_example
    from lib.contexts.workflows.domain.goal_conversation import freeze_conversation

    port, first, _, _ = setup_guided
    port.recipe["production_lead"] = {"goal": {
        "conversation": freeze_conversation(None), "review": "复核原稿", "issue_tracking": 1,
        "reading_composition": {"version": 2, "review": "核对依据", "editor_version": 2, "linked_repair": 1}}}
    port.recipe["review_repair"]["score_threshold"] = .8
    submitted = goal_example(grade(True), track_issues=True)
    submitted["checks"][0].pop("turn")
    submitted.pop("reason")
    submitted.pop("correction")
    response = {"assistant": {"role": "assistant", "content": "", "tool_calls": [
        {"type": "function", "id": "submit-01", "function": {
            "name": "submit_guided_review", "arguments": json.dumps(submitted)}}]}}
    submit = Mock(return_value=response)
    monkeypatch.setattr(review_evolution, "review_evolution_tool_transport",
                        lambda runtime: SimpleNamespace(prepared_tool_turn=submit))
    evidence = {**port.evidence(first), "source_kind": "learner_visible_excerpt"}
    observed = port.review_once("sft", first, evidence, "guided_review_v1")
    assert submit.call_count == 1
    assert observed["response_details"]["original_submission"] == submitted
    assert observed["response_details"]["reason_source"] == "checks.test"
    assert observed["response_details"]["empty_correction"] is True
    assert observed["checkpoint"]["kind"] == "review_observation"
    assert observed["raw_response"] == {**submitted, "correction": [], "reason": "断电在检查之前。"}


def test_reading_selection_binds_the_whole_sentence_without_requoting_or_rebuying_it(setup_guided):
    from lib.contexts.review.contracts import goal_example
    from lib.contexts.workflows.domain.goal_conversation import freeze_conversation
    from lib.prompts.workflow_goal_review import reading_review_practice_v7

    port, first, grades, _ = setup_guided
    port.recipe["guided_review"]["pairs"] = [["常规示范", grade(True)]]
    port.recipe["production_lead"] = {"goal": {
        "conversation": freeze_conversation(None), "review": "复核原稿", "issue_tracking": 1,
        "reading_composition": {"version": 2, "review": "原句", "editor_version": 2, "linked_repair": 1,
                                "reference_editor": {"review": "按编号选区", "practice": reading_review_practice_v7()}}}}
    first["messages"] = [{"role": "user", "content": "两班车相差十分钟。能估计每站用时吗？"},
                         {"role": "assistant", "content": "两班车相差十分钟。每站肯定是五分钟。",
                          "reasoning_content": "相差十分钟。少停两站，所以每站必省五分钟！"}]
    submitted = goal_example(grade(False, anchor="@U1.1", defect="@R1.2", retain="@A1.1"), track_issues=True)
    submitted["watch"] = [{"impact": "material", "references": ["R1.2", "A1.2"], "concern": "归因无据。"}]
    submitted["correction"][0]["also_repair"] = ["A1.2"]
    grades.append(submitted)
    observed = port.review_once("sft", first, {"source_kind": "learner_visible_excerpt",
                                "teacher_evidence": "两班车相差十分钟。"}, "guided_review_v1")
    assert len(port.submissions) == 1
    examples = [json.loads(m["tool_calls"][0]["function"]["arguments"])
                for m in port.submissions[0][1] if m.get("tool_calls")]
    assert examples and all(list(ex).index("checks") < list(ex).index("action") for ex in examples)
    assert observed["response_details"]["original_submission"] == submitted
    assert observed["checkpoint"]["kind"] == "review_observation"
    assert observed["focus"] == {"turn": 1, "anchor": "两班车相差十分钟。", "retain": "两班车相差十分钟。",
                                 "defect": "少停两站，所以每站必省五分钟！"}
    assert observed["raw_response"]["correction"][0]["also_repair"] == ["A1.2"]
    from lib.contexts.review.domain.guided_review import next_hint
    assert next_hint("sft", first, observed, {})["primary_field"] == "reasoning_content"


def test_reading_selection_cannot_authorize_another_turn_or_use_an_answer_as_evidence():
    from lib.contexts.review.domain.guided_review import resolve_reading_selection

    turns = [{"turn": t, "user": {f"U{t}.1": "问题"}, "answer": {f"A{t}.1": "结论"},
              "reasoning": {f"R{t}.1": "说明"}} for t in (1, 2)]
    for patch in ({"turn": 1, "defect": "@R2.1"}, {"turn": 2, "anchor": "@A2.1"},
                  {"turn": 1, "anchor": "@U2.1"}, {"turn": 1, "retain": "@U1.1"}):
        with pytest.raises(ValueError, match="unknown_reading_selection"):
            resolve_reading_selection({"action": "repair", "correction": [patch]}, turns)
    with pytest.raises(ValueError, match="reading_selection_requires_retained_text"):
        resolve_reading_selection({"action": "repair", "correction": [
            {"turn": 1, "defect": "@R1.1", "retain": ""}]}, turns)


@pytest.mark.parametrize("carry_echo", [False, True])
def test_reading_peer_decision_names_one_subject_beside_its_supporting_evidence(setup_guided, monkeypatch, carry_echo):
    from lib.contexts.review.contracts import goal_example
    from lib.contexts.review.infrastructure.review_evolution_request import request_guided_review
    from lib.contexts.review.domain.answer_delivery import review_document
    from lib.contexts.workflows.domain.goal_conversation import freeze_conversation

    port, first, _, _ = setup_guided
    port.recipe["production_lead"] = {"goal": {"conversation": freeze_conversation(None),
                                               "verify_decision": "核实保留的推导。"}}
    port.recipe["review_repair"]["score_threshold"] = .8
    submitted = goal_example(grade(True), track_issues=True)
    submitted["checks"][0].pop("turn")
    submitted["watch"] = [{"subject": "R1.1", "impact": "resolved", "concern": "推导已写清先断电。"}]
    if carry_echo:
        submitted["watch"][0]["references"] = ["R1.1"]
        submitted["instruction"] = submitted["scores"]["instruction"]
    response = {"assistant": {"role": "assistant", "content": "", "tool_calls": [
        {"type": "function", "id": "edit-peer", "function": {
            "name": "submit_guided_review", "arguments": json.dumps(submitted)}}]}}
    submit = Mock(return_value=response)
    monkeypatch.setattr(review_evolution, "review_evolution_tool_transport",
                        lambda runtime: SimpleNamespace(prepared_tool_turn=submit))
    messages = [*first["messages"][:-1], {"role": "assistant", "content": "断电再检查。",
                                         "reasoning_content": "维护前必须断电。"}]
    request = {"submission_contract": "goal_review_v1", "reading_review_version": 2,
               "reading_editor_version": 2, "linked_reading_repair": 1, "watch_subject": "被核实的原句。",
               "candidate": {"turns": review_document(messages)}, "reading_peers": [
                   {"source": "linked_check", "references": ["R1.1"]}]}
    practice = {**port.recipe["guided_review"], "issue_tracking": 1}
    if carry_echo:
        request["reading_edit_refs"] = 1
    history = [{"role": "user", "content": "对照前稿保留有效解释。"}]
    port.production_lead = SimpleNamespace(review_dialogue=Mock(return_value=history))
    parsed, raw, details = request_guided_review(port, ["test"], "generation", request, practice)
    assert submit.call_count == 1 and parsed["action"] == "release"
    assert port.production_lead.review_dialogue.call_args.args[0] is port.client.return_value
    assert history[0] in submit.call_args.args[2]
    parameters = submit.call_args.args[3][0]["function"]["parameters"]
    assert "subject" in parameters["properties"]["watch"]["items"]["required"]
    assert raw["watch"][0]["references"] == ["R1.1"]
    assert raw["checks"][0]["claim"] == "A1.1" and details["original_submission"] == submitted


@pytest.mark.parametrize("focus,note", [(True, ""), (True, "另有条件"), (False, "")])
def test_reading_dispute_targets_an_unchecked_postscript_after_an_empty_watch_echo(
        setup_guided, monkeypatch, focus, note):
    from lib.contexts.review.contracts import goal_example
    from lib.contexts.review.domain.answer_delivery import review_document
    from lib.contexts.review.infrastructure.review_evolution_request import request_guided_review
    from lib.contexts.workflows.domain.goal_conversation import freeze_conversation

    port, _, _, _ = setup_guided
    port.recipe["production_lead"] = {"goal": {"conversation": freeze_conversation(None),
        "verify_decision": "核对算式", "reading_composition": {"verify_decision": "核对交付"}}}
    port.recipe["review_repair"]["score_threshold"] = .8
    turns = review_document([{"role": "user", "content": "维护前必须断电。只交付一句操作顺序。"},
        {"role": "assistant", "content": "先断电再检查。附注仅供复核。", "reasoning_content": "断电在检查之前。"}])
    payload = {"submission_contract": "goal_review_v1", "reading_review_version": 2, "reading_edit_refs": 1,
               "reading_check_targets": 1, "reading_check_carry": 1, "candidate": {"turns": turns}}
    if focus:
        payload["reading_focus"] = 1
    decision = goal_example(grade(True), track_issues=True)
    decision["watch"] = [{"concern": "附注是否超出交付范围？", "references": ["A1.2"],
                          "impact": "resolved", "impact_note": note}]
    correction = goal_example(grade(False, defect="@A1.2", retain="@A1.1"), track_issues=True)
    correction["watch"] = [{"concern": "附注也是交付内容。", "references": ["A1.2"], "impact": "material"}]
    replies = [{"assistant": {"role": "assistant", "content": "", "tool_calls": [
        {"type": "function", "id": str(i), "function": {"name": "submit_guided_review", "arguments": json.dumps(d)}}]}}
        for i, d in enumerate([decision, correction])]
    submit = Mock(side_effect=replies)
    monkeypatch.setattr(review_evolution, "review_evolution_tool_transport",
                        lambda runtime: SimpleNamespace(prepared_tool_turn=submit))
    parsed, _, details = request_guided_review(port, ["test"], "generation", payload,
                                               {**port.recipe["guided_review"], "issue_tracking": 1})
    assert parsed["action"] == "repair" and submit.call_count == 2
    first, feedback, _ = details["leader_turns"]
    assert json.loads(first["tool_calls"][0]["function"]["arguments"]) == decision
    conflict = json.loads(feedback["content"])
    assert conflict["question"] == ("核对交付" if focus else "核对算式")
    if focus and not note:
        assert details["review_dialogue"]["first_details"]["original_submission"] == decision
        assert conflict["unresolved"]["reading_check_targets"][0]["one_of"] == ["A1.2"]
    elif focus:
        assert conflict["unresolved"]["submission"] == "invalid_goal_decision"
        assert conflict["unresolved"]["fields_to_correct"] == [
            # The legacy grade helper also sends a turn number outside the single-turn wire schema.
            {"path": "$.checks[0]", "rule": "additionalProperties", "fields": ["premise", "inference", "claim", "test"]},
            {"path": "$.watch[0]", "rule": "additionalProperties", "fields": ["concern", "references", "impact"]}]
        assert note not in feedback["content"]
        assert conflict["unresolved"]["reading_check_targets"][0]["one_of"] == ["A1.2"]
        assert details["review_dialogue"]["reading_issues"] == [
            {"concern": "附注是否超出交付范围？", "references": ["A1.2"], "impact": "resolved"}]
    else:
        assert conflict["unresolved"] == {"submission": "invalid_goal_decision"}


def test_joint_reading_premise_keeps_all_user_lines_and_the_original_test():
    from lib.contexts.review.infrastructure.review_evolution_request import _resolve_reading_turn
    from lib.contexts.review.domain.guided_review import evidence_completion_schema
    from lib.contexts.review.contracts import goal_example

    turns = [{"user": {"U1.1": "代码在仓库甲。", "U1.2": "文档在仓库乙。"},
              "reasoning": {"R1.1": "取两处才能配齐。"}, "answer": {"A1.1": "分别从甲乙获取。"}}]
    check = {"premise": "U1.1、U1.2", "inference": "R1.1", "claim": "A1.1", "test": "两处证据合用。"}
    raw = {**goal_example(grade(True), track_issues=True), "checks": [check]}
    legacy = _resolve_reading_turn((raw, {}, {}), turns)[0]
    assert evidence_completion_schema(legacy, turns, {"score_threshold": .8})["required"] == ["check_1_premise"]
    resolved, audit, _ = _resolve_reading_turn((raw, {}, {}), turns, reading_focus=True)
    assert evidence_completion_schema(resolved, turns, {"score_threshold": .8}) is None
    assert resolved["checks"] == [{**check, "premise": ref} for ref in ("U1.1", "U1.2")]
    assert audit["original_submission"] == raw and raw["checks"][0]["premise"] == "U1.1、U1.2"
    assert audit["reading_premise_groups"] == [{"index": 0, "premises": ["U1.1", "U1.2"]}]
    for invalid in ({"premise": "U1.1 U1.3"}, {"premise": "U1.1 或 U1.2"}, {"claim": "A1.9"}):
        mixed = {**raw, "checks": [check, {**check, **invalid}]}
        assert _resolve_reading_turn((mixed, {}, {}), turns, reading_focus=True)[0] == mixed


def test_reading_wire_keeps_contradictory_fields_visible_to_the_submission_validator():
    from lib.contexts.review.contracts import goal_example
    from lib.contexts.review.domain.guided_review import parse_guided_submission
    from lib.contexts.review.infrastructure.review_evolution_request import _resolve_reading_turn, _restore_watch_references

    for extra in ({"instruction": 1}, {"safety": True},
                  {"watch": [{"subject": "R1.1", "references": ["A1.1"], "impact": "resolved", "concern": "不一致"}]}):
        original = {**goal_example(grade(True), track_issues=True), **extra}
        turn = _restore_watch_references((original, {}, {}), shared_history=True)
        raw, _, _ = _resolve_reading_turn(turn, [])
        with pytest.raises(ValueError, match="invalid_goal_decision"):
            parse_guided_submission(raw, goal=True)


def test_text_delivery_can_unwrap_one_check_but_cannot_skip_a_turn_or_invent_a_quote():
    from lib.contexts.models.contracts import ModelJSONError
    from lib.contexts.review.infrastructure.review_evolution_request import request_answer_delivery

    raw = {"checks": {"turn": 1, "ok": True, "quote": "A1.1", "test": "组数与图中读数相符。"},
           "anchor": "", "retain": "", "guidance": ""}
    runtime = SimpleNamespace(client=lambda *a, **kw: None, ask=lambda *a, **kw: raw)
    turns = [{"role": "user", "content": "哪一档？"}, {"role": "assistant", "content": "32 组。"}]

    def submit(messages):
        payload = {"assessment": "answer_delivery", "candidate": {"messages": messages}}
        return request_answer_delivery(runtime, [], "judge", payload, {"system": "", "version": "answer-delivery/3"})

    check, normalized, details = submit(turns)
    assert check["passed"] and normalized["checks"] == [raw["checks"]]
    assert details["original_submission"] == raw
    with pytest.raises(ModelJSONError):
        submit(turns + turns)
    raw["checks"]["quote"] = "A1.2"
    with pytest.raises(ModelJSONError):
        submit(turns)


def test_frozen_delivery_practice_uses_separate_tool_and_never_inherits_review_reasoning(setup_guided):
    from lib.contexts.review.contracts import freeze_guided_review
    from lib.prompts import get, render
    from lib.prompts.answer_delivery import CHECK_CASES_V3

    port, first, grades, _ = setup_guided
    port.recipe["review_repair"]["paired_answers"] = True
    port.recipe["node_prompt_templates"]["review"] = {"workflow.review_score": render(get("workflow.review_score", "1.29.0"))}
    port.recipe["guided_review"] = freeze_guided_review(port.recipe, examples=True)
    grades.extend([grade(True), dict(checks=[dict(turn=1, ok=True, quote="A1.1", test="可以照此进行。")],
                                     anchor="", retain="", guidance="")])
    ReviewCandidate(port, port.recipe).execute({"target": "sft", "record": first})
    assert [k for k, _ in port.submissions] == ["submit_guided_review", "submit_answer_delivery"]
    for name, messages in port.submissions:
        practice = [c["function"] for m in messages for c in m.get("tool_calls", [])]
        assert practice and {c["name"] for c in practice} == {name}
        prompt = messages[-1]["content"]
        for question, answer, *_ in CHECK_CASES_V3:
            assert question not in prompt and answer not in prompt
        if name == "submit_answer_delivery":
            assert "R1.1" not in str(messages) and REASONING not in str(messages)
            assert {json.loads(c["arguments"])["checks"][0]["ok"] for c in practice} == {False, True}


def test_final_answer_cannot_borrow_from_reasoning_and_only_accepted_pair_is_written(setup_guided, tmp_path):
    from lib.bootstrap.datasets import write_paired_answer_files

    port, first, grades, author = setup_guided
    config = port.recipe["review_repair"]
    config["paired_answers"] = True
    port.recipe["guided_review"].update(version=2, delivery="仅核对实际交付", delivery_version="answer-delivery/1")
    reject = {"checks": [{"turn": 1, "ok": False, "quote": "A1.1", "test": "正式答复漏了断电。"}],
              "anchor": "维护前必须断电", "guidance": "确保正式答复也包含前提。", "retain": ""}
    accept = {"checks": [{"turn": 1, "ok": True, "quote": "A1.1", "test": "正式答复先断电再检查。"}],
              "anchor": "", "guidance": "", "retain": ""}
    grades.extend([grade(True), reject, grade(True), accept])
    final, = ReviewCandidate(port, port.recipe).execute({"target": "sft", "record": first})
    assert final["status"] == "eligible" and len(author.calls) == 2
    assert [name for name, _ in port.submissions] == ["submit_guided_review", "submit_answer_delivery"] * 2
    for name, request in port.submissions:
        if name == "submit_answer_delivery":
            turns = json.loads(request[-1]["content"])["candidate"]["turns"]
            assert all("reasoning" not in turn for turn in turns)
            assert "确保正式答复也包含前提" not in str(request)
    assert guided_release_valid(final, port.payload("sft", final), config)
    report = write_paired_answer_files(tmp_path, "sft", [{**first, "status": "quarantined"}, final], port.recipe)
    assert report["dialogs"] == report["turns"] == 1
    full, direct = [json.loads((tmp_path / name).read_text(encoding="utf8")) for name in report["files"].values()]
    assert full["messages"][-1].pop("reasoning_content") == REASONING
    assert full["messages"] == direct["messages"] and direct["messages"][-1]["content"] == ANSWER
    assert direct["training_control"]["effort"] == "low"
    final["guided_review"]["attempts"][-1]["delivery"]["raw_response"]["checks"][0]["quote"] = "A1.2"
    with pytest.raises(ValueError, match="unverified_paired_answer"):
        write_paired_answer_files(tmp_path, "sft", [final], port.recipe)
