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
def setup_guided(monkeypatch):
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
    port.review_once = lambda *args: review_once(port, *args)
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
    first, = GenerateDirectedSft(author, port.recipe).execute(directed_source())
    first["tools"] = []
    return port, first, grades, author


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


def test_dialogue_does_not_send_later_users_to_earlier_author(setup_guided):
    port, first, grades, author = setup_guided
    port.recipe["node_generation"]["multiturn"] = port.recipe["node_generation"]["sft"]
    author.prepare_source = Mock(return_value=DialogueSource(context={}, evidence_text=TEXT))
    first["messages"].extend([{"role": "user", "content": "之后还要做什么？"},
        {"role": "assistant", "content": "记录检查结果。", "reasoning_content": "结束时记录结果。"}])
    first["turn_reviews"] = [{"turn": turn, "end_message_index": index, "native_generation": {"version": 1},
        "provided_source_context": first["provided_source_context"]} for turn, index in [(1, 1), (2, 3)]]
    approval = grade(True)
    approval["checks"].append({"request": "U2.1", "premise": "U1.1", "claim": "A2.1",
                               "inference": "R2.1", "test": "后续记录承接了维护活动。"})
    grades.extend([grade(False, task_notes=["后续用户问之后还要做什么，先核查断电。"]), approval])
    final, = ReviewCandidate(port, port.recipe).execute({"target": "multiturn", "record": first})
    assert final["status"] == "eligible" and len(author.calls) == 2
    assert "之后还要做什么" not in str(author.calls[-1])
    assert [call.args[0] for call in port.record_review_memory.call_args_list] == ["multiturn", "multiturn"]
    assert final["messages"][2:] == first["messages"][2:]
    assert final["review_observation"]["checks"][-1]["turn"] == 2
    assert guided_release_valid(final, port.payload("multiturn", final), port.recipe["review_repair"])
    from lib.contexts.review.domain.guided_review import checks_grounded
    checks = deepcopy(final["review_observation"]["checks"])
    checks[0].update(request="U1.1", premise="U2.1")
    assert not checks_grounded(final["messages"], checks)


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
