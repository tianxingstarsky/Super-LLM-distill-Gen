"""Review the author's actual edits, then inspect the assembled draft before release."""
import json

import pytest

from lib.contexts.review.application.review_candidate import ReviewCandidate
from lib.contexts.review.contracts import goal_example, guided_release_valid
from lib.contexts.workflows.application.generate_directed_sft import GenerateDirectedSft
from lib.contexts.workflows.domain.dialogue import dialogue_digest
from lib.contexts.workflows.infrastructure.production_lead import freeze_run_options
from test_generation_node_use_cases import ANSWER, TEXT, directed_source
from test_guided_review import grade, mock_llm_server, setup_guided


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


def test_stale_composition_is_not_offered_for_restore(edited_reading):
    port, first, grades, _ = edited_reading
    first["native_generation"]["reading_composition"]["content_sha256"] = "0" * 64
    grades.append(goal_example(grade(True), track_issues=True))
    port.review_once("sft", first, port.evidence(first), "guided_review_v1")
    assert "draft_changes" not in json.loads(port.submissions[0][1][-1]["content"])


def test_lead_consults_source_and_python_in_place_before_deciding(edited_reading, monkeypatch):
    from types import SimpleNamespace
    from lib.bootstrap import review_evolution

    port, first, _, _ = edited_reading
    receipt = {"status": "executed", "output": "3"}
    calls = []
    code = "print(1 + 2)"
    monkeypatch.setattr(review_evolution, "run_review_python", lambda code: calls.append(code) or receipt)
    decision = goal_example(grade(True), track_issues=True)
    decision["checks"] = [dict(premise="U1.2", inference="R1.2", claim="A1.1", test="核对原文。")]
    steps = iter([
        [("search_source", {"query": "断电", "mode": "rag"}), ("check_python", {"code": code})],
        [("read_source", {"start": 0, "length": 300})],
        [("submit_guided_review", decision)],
    ])
    packets = []

    def send(key, role, messages, tools, **kwargs):
        assert kwargs["strict"] and kwargs["model_stage"] == "review"
        assert {t["function"]["name"] for t in tools} == {
            "search_source", "read_source", "check_python", "submit_guided_review"}
        packets.append(messages)
        return {"assistant": {"role": "assistant", "content": "", "tool_calls": [
            {"id": f"tool-{i}", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}
            for i, (name, args) in enumerate(next(steps))]}}

    monkeypatch.setattr(review_evolution, "review_evolution_tool_transport",
                        lambda runtime: SimpleNamespace(prepared_tool_turn=send))
    observation = port.review_once("sft", first, port.evidence(first), "guided_review_v1")
    turns = observation["response_details"]["leader_turns"]
    assert [t["role"] for t in turns] == ["assistant", "tool", "tool", "assistant", "tool", "assistant"]
    assert json.loads(turns[1]["content"])["hits"][0]["text"] in TEXT
    assert json.loads(turns[2]["content"]) == receipt
    assert json.loads(turns[4]["content"])["text"] == TEXT
    assert turns[0]["tool_calls"][0]["id"] == turns[3]["tool_calls"][0]["id"]
    # Wire ids are scoped without rewriting the provider's original receipts.
    sent = packets[-1]
    assert sent[-2]["tool_calls"][0]["id"] == sent[-1]["tool_call_id"] != sent[-4]["tool_call_id"]
    assert observation["raw_response"] == decision and calls == [code]
