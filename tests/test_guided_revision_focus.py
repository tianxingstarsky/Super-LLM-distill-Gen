"""Returned drafts are checked against the task, without forwarding a previous judgment."""
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from lib.contexts.review.application.review_candidate import ReviewCandidate
from lib.contexts.review.contracts import freeze_guided_review, guided_release_valid
from lib.contexts.review.domain.answer_delivery import review_document
from lib.contexts.review.domain.revision_issues import revision_focus
from lib.contexts.workflows.domain.dialogue import dialogue_digest
from lib.contexts.workflows.domain.reading_session import adaptive_opening
from lib.contexts.workflows.infrastructure.model_request_adapter import CheckpointedModelRequest
from lib.prompts import get, render
import test_guided_review as guided

mock_llm_server = guided.mock_llm_server
setup_guided = guided.setup_guided


def _freeze(port):
    port.recipe["review_repair"].update(paired_answers=True, guided_rounds=1, score_threshold=.8)
    port.recipe["node_prompt_templates"]["review"] = {"workflow.review_score": render(get("workflow.review_score", "1.29.0"))}
    port.recipe["guided_review"] = freeze_guided_review(port.recipe, examples=False)


def test_diff_tracks_insertions_and_deleted_conditions_without_flagging_renumbered_sentences():
    before = {"role": "assistant", "content": "甲。仅在周末。乙。", "reasoning_content": "原推理。甲。乙。"}
    after = {**before, "content": "甲。乙。", "reasoning_content": "甲。乙。乙。丙。"}
    assert revision_focus(review_document([before]), review_document([after])) == [
        {"near_deletion": ["A1.1", "A1.2"], "deleted_answer": "仅在周末。"},
        {"near_deletion": ["R1.1"]}, {"changed": ["R1.3", "R1.4"]}]


@pytest.mark.parametrize("assessment", ["guided_review", "answer_delivery"])
def test_json_review_preserves_fragment_order_only_for_new_recipes(assessment):
    turns = review_document([{"role": "assistant", "content": "一句。" * 12}])
    data = {"assessment": assessment, "candidate": {"turns": turns}}
    request = SimpleNamespace(prompt_id="workflow.review_score", data=data, instruction="核查")
    policy = {"version": 2, "evidence_check": {"version": 1}}
    adapter = CheckpointedModelRequest(SimpleNamespace(recipe={"guided_review": policy}), {})
    current = adapter._base_messages(None, request)[-1]["content"]
    assert current.index("A1.2") < current.index("A1.10")
    del policy["evidence_check"]
    old = adapter._base_messages(None, request)[-1]["content"]
    assert old.index("A1.10") < old.index("A1.2")


def test_second_turn_rewrite_exposes_new_assertion_without_previous_review(setup_guided):
    port, first, grades, author = setup_guided
    _freeze(port)
    guided._prepare_guided_dialogue(port, first, author)
    author.replies = iter([{"answer": "记录检查结果。必须当天归档。", "reasoning": "结束时记录结果。"}])
    grades.extend([guided.grade(False, turn=2, defect="记录检查结果", anchor="记录检查结果",
                                reason="旧判断", task_notes=["旧评语"]),
                   guided.grade(False, turn=2, defect="必须当天归档", anchor="记录检查结果")])
    row, = ReviewCandidate(port, port.recipe).execute({"target": "multiturn", "record": first})
    assert row["status"] == "quarantined" and row["guided_review"]["stop"] == "round_limit"
    (_, initial), (_, returned) = port.submissions
    assert "revision_focus" not in json.loads(initial[-1]["content"])
    assert json.loads(returned[-1]["content"])["revision_focus"] == [{"changed": ["A2.2", "A2.2"]}]
    assert "旧判断" not in str(returned) and "旧评语" not in str(returned)


def _surface_edit(current, **before):
    original = {**current, **before}
    return {"status": "edited", "original": original, "before_sha256": dialogue_digest(original),
            "after_sha256": dialogue_digest(current)}


@pytest.mark.parametrize("target,stale", [("sft", None), ("multiturn", None),
                                          ("multiturn", "after_sha256"), ("sft", "before_sha256")])
def test_first_review_of_local_edit_only_uses_bound_receipt_and_delivery_stays_blind(setup_guided, target, stale):
    port, first, _, author = setup_guided
    _freeze(port)
    multi = target == "multiturn"
    approved = guided._prepare_guided_dialogue(port, first, author) if multi else guided.grade(True)
    source = first["turn_reviews"][-1] if multi else first
    last = first["messages"][-1]
    repair = _surface_edit(last, content="旧稿内容")
    if stale:
        repair[stale] = "0" * 64
    source["native_generation"]["surface_repair"] = repair
    delivery = {"anchor": "", "retain": "", "guidance": "", "checks": [
        {"turn": n, "ok": True, "quote": f"A{n}.1", "test": "已核实。"} for n in (1, 2) if multi or n == 1]}
    port.client.return_value = SimpleNamespace(strata_json_schema=True)
    port.ask = Mock(side_effect=[approved, delivery])
    row, = ReviewCandidate(port, port.recipe).execute({"target": target, "record": first})
    assert guided_release_valid(row, port.payload(target, row), port.recipe["review_repair"])
    full, visible = port.ask.call_args_list
    ref = "A2.1" if multi else "A1.1"
    assert full.args[3].get("revision_focus") == (None if stale else [{"changed": [ref, ref]}])
    assert "旧稿内容" not in str(port.ask.call_args_list) and "revision_focus" not in visible.args[3]
    instruction = port.recipe["guided_review"]["evidence_check"]["instruction"]
    assert instruction in full.kwargs["instruction"] and instruction in visible.kwargs["instruction"]


def test_first_review_combines_sft_opening_and_middle_edits_without_changing_the_draft(setup_guided):
    port, first, grades, author = setup_guided
    _freeze(port)
    first["messages"].insert(0, {"role": "system", "content": "根据当轮材料回答。"})
    first["native_generation"]["surface_repair"] = _surface_edit(first["messages"][-1], content="首轮旧稿。")
    opening, audit = adaptive_opening(first, [first], port.recipe)
    guided._prepare_guided_dialogue(port, first, author)
    first["turn_reviews"][0] = audit
    mid = first["turn_reviews"][1]
    mid["end_message_index"] = len(first["messages"]) - 1
    mid["native_generation"]["surface_repair"] = _surface_edit(first["messages"][-1], reasoning_content="中间轮旧稿。")
    first["messages"].extend([{"role": "user", "content": "能再说一遍吗？"},
                              {"role": "assistant", "content": "检查后记录。", "reasoning_content": "复述步骤。"}])
    last = _surface_edit(first["messages"][-1], content="末轮旧稿。")
    del last["before_sha256"]
    first["turn_reviews"].append({"turn": 3, "end_message_index": len(first["messages"]) - 1,
                                  "native_generation": {"surface_repair": last}})
    grades.append(guided.grade(False, defect="", anchor="", task_notes=[]))
    ReviewCandidate(port, port.recipe).execute({"target": "multiturn", "record": first})
    (_, sent), = port.submissions
    payload = json.loads(sent[-1]["content"])
    assert payload["revision_focus"] == [{"changed": ["A1.1", "A1.1"]}, {"changed": ["R2.1", "R2.1"]}]
    assert first["messages"][:len(opening)] == opening
    assert "旧稿" not in str(payload) and payload["candidate"]["turns"] == review_document(first["messages"])
