"""Review only the document passages delivered to the author of each answer."""
from copy import deepcopy
from hashlib import sha256
import json
from unittest.mock import Mock

import pytest

from lib.contexts.review.application.review_candidate import ReviewCandidate
from lib.contexts.workflows.application.native_generation import generate_native_turn
from lib.contexts.workflows.contracts import review_answer_passages
from lib.contexts.workflows.infrastructure.native_cot_messages import native_cot_messages
from test_generation_node_use_cases import ANSWER, REASONING, TEXT, directed_source
import test_guided_review as guided
from test_guided_revision_focus import _freeze

mock_llm_server = guided.mock_llm_server
setup_guided = guided.setup_guided
EXTRA = "另一次调查的合格率为 73.2%。"


def _draft(setup, *, multi=False):
    port, _, _, author = setup
    port.recipe["answer_retrieval_version"] = 2
    port.recipe["qa_director"]["learning_goal"] = "knowledge_application"
    port.recipe["node_generation"]["multiturn"] = port.recipe["node_generation"]["sft"]
    _freeze(port)
    unit = directed_source()
    focus = TEXT + "\n"
    port.evidence.return_value = {"teacher_evidence": TEXT, "teacher_evidence_blocks": [focus]}
    author.answer_evidence = lambda sample, query: [{"source_id": unit["source_id"], "text": EXTRA,
        "text_sha256": sha256(EXTRA.encode()).hexdigest(), "start": 4, "end": 4 + len(EXTRA)}]
    author.replies = iter([{"answer": ANSWER, "reasoning": REASONING}] * 2)
    messages, turns = [], []
    for i, stage in enumerate(["sft", "multiturn"] if multi else ["sft"], 1):
        messages.append({"role": "user", "content": "维护时先做什么？" if i == 1 else "那之后呢？"})
        row = generate_native_turn(author, port.recipe, stage=stage, unit=unit, messages=messages,
            source_text=focus, source_scope="selected_lines", style={})
        messages = row["messages"]
        native = row["native_generation"]
        if i == 1:
            native["author_session"] = {"messages": native_cot_messages("答题", author.calls[-1][3], "")}
        turns.append({"turn": i, "end_message_index": len(messages) - 1, "native_generation": native,
                      "provided_source_context": row["provided_source_context"]})
    if multi:
        row["turn_reviews"] = turns
    return row


@pytest.mark.parametrize("new_recipe", [True, False])
def test_both_reviewers_get_verified_author_passages_only_for_new_recipes(setup_guided, new_recipe):
    port, _, grades, _ = setup_guided
    draft = _draft(setup_guided)
    if not new_recipe:
        del port.recipe["guided_review"]["evidence_check"]["author_passages"]
    grades.extend([guided.grade(True), {"anchor": "", "retain": "", "guidance": "",
                   "checks": [{"turn": 1, "ok": True, "quote": "A1.1", "test": "核实。"}]}])
    row, = ReviewCandidate(port, port.recipe).execute({"target": "sft", "record": draft})
    assert row["status"] == "eligible" and EXTRA not in str(row["messages"])
    assert len(port.submissions) == 2
    for _, messages in port.submissions:
        body = json.loads(messages[-1]["content"])
        assert body.get("author_passages") == ([{"turns": [1], "text": EXTRA}] if new_recipe else None)
        assert EXTRA not in str(body["candidate"]) and TEXT in str(body["source_evidence"])


def test_multi_deduplicates_and_respects_each_user_turn_and_receipt(setup_guided):
    port, _, _, _ = setup_guided
    row = _draft(setup_guided, multi=True)

    def passages(draft):
        return review_answer_passages(port.recipe, "multiturn", draft, port.evidence(draft))

    assert passages(row) == [{"turns": [1, 2], "text": EXTRA}]
    for field in ("answer_lookup", "answer_retrieval", "author_session"):
        stale = deepcopy(row)
        native = stale["turn_reviews"][0]["native_generation"]
        if field == "answer_lookup":
            native[field]["author_source_sha256"] = "0" * 64
        elif field == "answer_retrieval":
            native[field][0]["text"] = "伪造"
        else:
            native[field]["messages"][0]["content"] = "没有提供原文。"
        assert passages(stale) == [{"turns": [2], "text": EXTRA}]
    limited = deepcopy(row)
    limited["messages"][-2]["content"] = "资料：\n公开段落。\n\n问题：\n请只根据这段回答。"
    assert not passages(limited)
    port.recipe["qa_director"]["learning_goal"] = "document_reading"
    assert not passages(row)


@pytest.mark.parametrize("turn", [1, 2])
def test_a_later_passage_cannot_anchor_an_earlier_repair(setup_guided, turn):
    port, _, grades, _ = setup_guided
    row = _draft(setup_guided, multi=True)
    del row["turn_reviews"][0]["native_generation"]["answer_retrieval"]
    grades.append(guided.grade(False, turn=turn, anchor=EXTRA, defect="先断电"))
    port.optimize_native_dialogue = Mock(return_value={"issue": "stopped_for_inspection"})
    ReviewCandidate(port, port.recipe).execute({"target": "multiturn", "record": row})
    assert port.optimize_native_dialogue.called == (turn == 2)
