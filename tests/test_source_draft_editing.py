"""Offline replay of source draft edits and the editor's tool receipts."""
from copy import deepcopy
import json
from unittest.mock import Mock

import pytest

from lib.contexts.workflows.api import EditSourceDraft
from lib.contexts.workflows.domain.native_text_checks import NativeTextChecks, learner_view
from lib.domain.training_surface import training_surface_finding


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


def test_editor_forms_its_own_basis_before_receiving_the_manuscript_or_its_checks(draft):
    def request_draft(basis, call_id):
        return {"role": "assistant", "content": "", "tool_calls": [{"id": call_id, "type": "function",
            "function": {"name": "open_source_draft", "arguments": json.dumps({"basis": basis})}}]}

    prior = {"outcome": "not_reviewed"}
    checks = {"local_findings": [{"issue": "synthetic_finding", "quote": "按后台要求作答。"}]}
    turn = Mock(side_effect=[request_draft(" ", "empty"), request_draft("乘积应为 56。", "basis"),
                             decision("hold")])
    proposal = EditSourceDraft(turn, version=2, max_calls=3).execute(
        draft, learning_goal="knowledge_application", evidence="装箱说明", feedback=prior,
        observe=lambda _: checks, independent_basis=True)
    for opening in turn.call_args_list[:2]:
        messages, tools = opening.args
        assert [t["function"]["name"] for t in tools] == ["open_source_draft"]
        assert "装箱说明" in messages[1]["content"]
        assert all(term not in str(messages) for term in ("54", "后台", "not_reviewed", "synthetic_finding"))
    messages, tools = turn.call_args_list[2].args
    assert messages[-1]["role"] == "tool" and messages[-1]["tool_call_id"] == "basis"
    assert all(term in messages[-1]["content"] for term in ("54", "后台", "not_reviewed", "synthetic_finding"))
    assert [t["function"]["name"] for t in tools] == ["edit_source_draft"]
    assert [s["action"] for s in proposal["history"]] == ["invalid", "open", "hold"]
    assert proposal["messages"] == draft and proposal["status"] == "hold"


def test_retry_only_conflicting_anchors_revalidates_the_whole_edit_group(draft):
    def retry(call_id, *corrections):
        arguments = {"action": "submit", "corrections": corrections}
        return {"role": "assistant", "content": "", "tool_calls": [{"id": call_id, "type": "function",
            "function": {"name": "retry_source_edits", "arguments": json.dumps(arguments)}}]}

    patch = decision("edit", dict(field="reasoning", old_text="54", new_text="56"),
                     dict(field="answer", old_text="54", new_text="56"),
                     dict(field="answer", old_text="54 件", new_text="56 件"))
    fix = dict(edit=2, old_text="= 54", new_text="= 56")
    turn = Mock(side_effect=[patch, retry("duplicate", fix, fix), decision("view"),
                             retry("overlap", dict(fix, old_text="54 件")),
                             retry("exact", fix, dict(edit=3, old_text="54 件", new_text="56 件"))])
    proposal = EditSourceDraft(turn, version=2).execute(
        draft, learning_goal="document_reading", recover_conflicts=True)
    history = proposal["history"]
    assert history[0]["retry_indices"] == [2]
    assert history[1]["reason"] == "source_edit_conflict_indices_mismatch"
    assert history[3]["action"] == "invalid" and history[3]["retry_indices"] == [2, 3]
    assert all(s["before"] == s["after"] for s in history[:-1])
    assert draft[-1]["content"] in turn.call_args_list[3].args[0][-1]["content"]
    assert all(turn_call.args[1][-1]["function"]["name"] == "retry_source_edits"
               for turn_call in turn.call_args_list[1:])
    assert history[-1]["retried"] == [2, 3] and len(history[-1]["edits"]) == 3
    assert proposal["status"] == "accept"
    assert proposal["messages"][-1]["content"] == "8 × 7 = 56，共 56 件。"
    assert proposal["messages"][-1]["reasoning_content"] == draft[-1]["reasoning_content"].replace("54", "56")


def test_editor_can_locate_a_closed_book_narration_without_changing_the_delivery_code():
    sentence = "其他防泄漏路线材料未涉及，本轮不写，留给后续查证"
    finding = training_surface_finding("先分析模型。" + sentence + "。", "使用遮蔽。", protocol_version=2,
        visible_messages=[{"role": "user", "content": "怎样避免直接复制输入？"}],
        learning_goal="knowledge_application", knowledge_application_voice_version=3,
        contract={"qa_type": "closed_book", "learning_goal": "knowledge_application"})
    checks = NativeTextChecks(finding, [], [], {"defects": []})
    assert checks.surface == "training_surface_knowledge_source_narration"
    assert checks.editor_findings() == [{"issue": checks.surface}]
    assert checks.editor_findings(locate_surface=True) == [
        {"field": "reasoning", "issue": checks.surface, "quote": sentence}]


def test_editor_sees_quote_origin_but_not_author_demonstrations_or_other_private_text():
    prompt = [{"role": "user", "content": "请对比两种方法。"}]
    session = {"messages": [
        {"role": "system", "content": "仅供调度。遵守本次要求的格式。请对比两种方法。包含所有处理组。"},
        {"role": "user", "content": "另一段练习"}, {"role": "assistant", "content": "示范"},
        *prompt]}
    answer = {"reasoning_content": '用户说“遵守本次要求的格式”和“请对比两种方法”。',
              "content": '实验“包含所有处理组”。'}
    assert learner_view(prompt, session, answer, "实验包含所有处理组。") == {
        "user_turns": 1, "prior_assistant_turns": 0, "extra_author_user_turns": 1,
        "draft_quotes_in_private_instructions": [{"field": "reasoning", "quote": "遵守本次要求的格式"}]}


def test_submit_with_remaining_delivery_issue_can_continue_in_place(draft):
    def observe(message):
        findings = [{"issue": "private_instruction"}] if "后台" in message["reasoning_content"] else []
        return {"local_findings": findings}

    patch = decision("submit", dict(field="answer", old_text="54 件", new_text="56 件"))
    fix = decision("submit", dict(field="reasoning", old_text="按后台要求作答。", new_text=""),
                   dict(field="reasoning", old_text="54", new_text="56"),
                   dict(field="answer", old_text="= 54", new_text="= 56"))
    fix["tool_calls"][0]["id"] = "second"
    turn = Mock(side_effect=[patch, fix])
    proposal = EditSourceDraft(turn, version=2, max_calls=2).execute(
        draft, learning_goal="document_reading", observe=observe)
    thread = turn.call_args_list[1].args[0]
    assert thread[-2] == patch and thread[-1]["tool_call_id"] == "submit"
    assert "private_instruction" in thread[-1]["content"]
    assert proposal["history"][0]["initial_check"]["issues"] == ["private_instruction"]
    assert proposal["history"][0]["pending"] and proposal["history"][1]["local_issues"] == []
    assert proposal["status"] == "accept" and proposal["turns"] == 2
    assert proposal["messages"][-1]["content"] == "8 × 7 = 56，共 56 件。"
    assert "后台" not in proposal["messages"][-1]["reasoning_content"]


def test_empty_submit_only_confirms_a_checked_applied_revision(draft):
    patch = decision("edit", dict(field="reasoning", old_text="按后台要求作答。", new_text=""))
    turn = Mock(side_effect=[decision("submit"), patch, decision("view"), decision("submit")])
    proposal = EditSourceDraft(turn, version=2).execute(
        draft, learning_goal="document_reading", observe=lambda _: {"local_findings": []})
    first, edited, viewed, confirmed = proposal["history"]
    assert first["action"] == "invalid"
    assert confirmed["submitted_current"] and confirmed["action"] == "accept"
    assert confirmed["after"] == viewed["after"] == edited["after"] != first["after"]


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


def test_editor_can_navigate_revert_and_submit_once_without_resending_full_drafts(draft):
    query = decision("accept")
    query["tool_calls"][0]["function"] = {"name": "lookup_source", "arguments": '{"query":"装箱"}'}
    lookup = Mock(return_value={"hits": [{"text": "装箱复核，8 件一箱。"}]})
    draft[-1]["content"] += " 附注。" * 500
    turn = Mock(side_effect=[
        query, decision("edit", dict(field="answer", old_text="= 54", new_text="= 52")),
        decision("undo"), decision("submit", dict(field="answer", old_text="= 54，共 54", new_text="= 56，共 56"),
                                   dict(field="reasoning", old_text="54", new_text="56"))])
    outcome = EditSourceDraft(turn, version=2).execute(draft, learning_goal="knowledge_application", lookup=lookup)
    lookup.assert_called_once_with("装箱")
    assert "装箱复核" in turn.call_args_list[1].args[0][-1]["content"]
    receipt = turn.call_args_list[2].args[0][-1]["content"]
    assert "= 52" in receipt and len(receipt) < len(draft[-1]["content"])
    lookup_step, edit, undo, submit = outcome["history"]
    assert lookup_step["matches"] == 1 and undo["after"] == edit["before"] == submit["before"]
    assert outcome["turns"] == 4 and outcome["status"] == "accept"
    assert outcome["messages"][-1]["content"].startswith("8 × 7 = 56，共 56 件。")
    assert "装箱复核" not in str(outcome["messages"])


def test_reading_never_exposes_a_private_lookup_even_if_one_is_supplied(draft):
    lookup, turn = Mock(), Mock(return_value=decision("accept"))
    EditSourceDraft(turn, version=2).execute(draft, learning_goal="document_reading", lookup=lookup)
    assert [tool["function"]["name"] for tool in turn.call_args.args[1]] == ["edit_source_draft"]
    lookup.assert_not_called()


def test_parallel_source_queries_return_to_the_same_turn_before_any_edit(draft):
    query = decision("accept")
    query["tool_calls"] = [
        {"id": key, "type": "function", "function": {"name": "lookup_source",
          "arguments": json.dumps({"query": key})}} for key in ("packing", "count")]
    lookup = Mock(side_effect=lambda key: {"hits": [{"text": key}]})
    # A concurrent decision cannot accept a draft before reading those results.
    mixed = deepcopy(query)
    mixed["tool_calls"].extend(decision("accept")["tool_calls"])
    turn = Mock(side_effect=[query, mixed, decision("hold")])
    outcome = EditSourceDraft(turn, version=2).execute(draft, learning_goal="knowledge_application", lookup=lookup)
    thread = turn.call_args_list[1].args[0]
    assert thread[-3] == query and [m["tool_call_id"] for m in thread[-2:]] == ["packing", "count"]
    assert [json.loads(m["content"])["hits"][0]["text"] for m in thread[-2:]] == ["packing", "count"]
    assert lookup.call_count == 2 and outcome["turns"] == 3
    assert outcome["history"][-2]["reason"] == "source_edit_parallel_decision"
    assert outcome["status"] == "hold" and outcome["messages"] == draft


def test_stale_quote_reports_its_actual_context_and_rolls_back_the_other_channel(draft):
    draft[-1]["reasoning_content"] = "核对每箱件数与整箱数量. 再算总数。"
    turn = Mock(side_effect=[decision("submit",
        dict(field="answer", old_text="54，共 54", new_text="56，共 56"),
        dict(field="reasoning", old_text="核对每箱件数与整箱数量。再算", new_text="核对后，")),
        decision("hold")])
    proposal = EditSourceDraft(turn, version=2).execute(draft, learning_goal="document_reading")
    invalid, held = proposal["history"]
    conflict, = invalid["conflicts"]
    assert conflict["edit"] == 2 and conflict["issue"] == "missing"
    assert "数量. 再算" in turn.call_args.args[0][-1]["content"]
    assert invalid["before"] == invalid["after"] == held["before"]
    assert proposal["messages"] == draft
