"""Offline replay of source draft edits and the editor's tool receipts."""
from copy import deepcopy
import json
from unittest.mock import Mock

import pytest

from lib.contexts.workflows.api import EditSourceDraft


@pytest.fixture
def draft():
    return [
        {"role": "user", "content": "每箱 8 件，共 7 箱。请列出算式和总数。"},
        {"role": "assistant", "content": "", "reasoning_content": "先验算乘积。",
         "tool_calls": [{"id": "calc", "type": "function",
                         "function": {"name": "check_python", "arguments": '{"code":"print(8*7)"}'}}]},
        {"role": "tool", "tool_call_id": "calc", "content": "56"},
        {"role": "assistant", "reasoning_content": "按后台要求作答。每箱件数乘箱数，8 × 7 = 54。",
         "content": "8 × 7 = 54，共 54 件。", "guided_review": {"reason": "旧评语认为无需修改。"}},
    ]


def decision(action, *edits):
    arguments = {"action": action, "reason": "核对乘积。", "edits": edits}
    return {"role": "assistant", "content": "", "reasoning_content": "对照验算结果。",
            "tool_calls": [{"id": action, "type": "function", "function": {
                "name": "edit_source_draft", "arguments": json.dumps(arguments, ensure_ascii=False)}}]}


def test_editor_rechecks_both_channels_in_the_same_thread_without_old_reviews(draft):
    original = deepcopy(draft)
    edit = decision("edit",
        dict(field="reasoning", old_text="按后台要求作答。", new_text=""),
        dict(field="reasoning", old_text="54", new_text="56"),
        dict(field="answer", old_text="= 54", new_text="= 56"),
        dict(field="answer", old_text="54 件", new_text="56 件"))
    turn = Mock(side_effect=[edit, decision("accept")])
    proposal = EditSourceDraft(turn).execute(draft, learning_goal="knowledge_application", evidence="装箱单")
    first, second = turn.call_args_list
    initial, tools = first.args
    assert [tool["function"]["name"] for tool in tools] == ["edit_source_draft"]
    assert "装箱单" in str(initial) and "旧评语" not in str(initial) and "先验算乘积" not in str(initial)
    continued, repeated_tools = second.args
    assert repeated_tools == tools and continued[:-1] == [*initial, edit]
    receipt = continued[-1]
    assert receipt["role"] == "tool" and receipt["tool_call_id"] == "edit"
    assert draft == original and proposal["messages"][:-1] == original[:-1]
    revised = proposal["messages"][-1]
    assert revised["reasoning_content"] == "每箱件数乘箱数，8 × 7 = 56。"
    assert revised["content"] == "8 × 7 = 56，共 56 件。"
    assert revised["reasoning_content"] in receipt["content"] and revised["content"] in receipt["content"]
    assert proposal["status"] == "accept"
    applied, accepted = proposal["history"]
    assert applied["before"] != applied["after"] == accepted["before"] == accepted["after"]


@pytest.mark.parametrize(("quote", "error"), [
    ("8 × 7 = 54，共 54 件。", "full_rewrite_forbidden"),
    ("54", "ambiguous_edit"),
])
def test_invalid_answer_edit_rolls_back_reasoning_too(draft, quote, error):
    edit = decision("edit", dict(field="reasoning", old_text="54", new_text="56"),
                    dict(field="answer", old_text=quote, new_text="56"))
    turn = Mock(side_effect=[edit, decision("hold")])
    proposal = EditSourceDraft(turn).execute(draft, learning_goal="document_reading")
    rejected, held = proposal["history"]
    assert rejected["action"] == "invalid" and error in rejected["reason"]
    assert rejected["before"] == rejected["after"] == held["before"]
    assert proposal["status"] == "hold" and proposal["messages"] == draft
    receipt = turn.call_args.args[0][-1]["content"]
    assert draft[-1]["reasoning_content"] in receipt and draft[-1]["content"] in receipt


def test_plain_text_acceptance_resumes_but_never_releases_the_draft(draft):
    note = {"role": "assistant", "content": "同意交付。", "reasoning_content": "无需修改。"}
    turn = Mock(return_value=note)
    proposal = EditSourceDraft(turn, max_calls=2).execute(
        draft, learning_goal="document_reading", evidence="仅供教师的附注")
    first, second = turn.call_args_list
    assert "仅供教师的附注" not in str(first.args[0])
    continued = second.args[0]
    assert continued[:-1] == [*first.args[0], note]
    assert "edit_source_draft" in continued[-1]["content"]
    assert [step["action"] for step in proposal["history"]] == ["unsubmitted", "unsubmitted"]
    assert proposal["status"] == "exhausted" and proposal["messages"] == draft
