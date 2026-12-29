"""Offline replay of document lookup, original review and restricted completion."""
import json
from types import SimpleNamespace

import pytest

from lib.contexts.models.contracts import ModelJSONError
from lib.contexts.review.domain.document_submission import project_document_margin_completion, recover_document_submission
from lib.contexts.review.domain.guided_review import _grounded_in_turns, parse_guided_submission
from lib.contexts.review.domain.review_json import decode_review_arguments
from lib.contexts.review.infrastructure.review_evolution_request import request_guided_review
import test_guided_review as guided


grade = guided.grade
mock_llm_server = guided.mock_llm_server
TURNS = [{"turn": 1, "user": {"U1.1": "怎么检查？"},
          "reasoning": {"R1.1": "先断电。", "R1.2": "确认。", "R1.3": "再检查。"},
          "answer": {"A1.1": "先断电。", "A1.2": "确认。\n\n", "A1.3": "再检查。"}}]
CHECK = {"premise": "U1.1", "inference": "R1.1-R1.3 对照先后顺序", "claim": "A1.1", "test": '先"断电"再检查。'}


def _replay(monkeypatch, submitted, patch=None, *, locator=None, missing="margins"):
    def reply(name, args):
        return {"role": "assistant", "content": "", "tool_calls": [{"type": "function", "id": name,
                "function": {"name": name, "arguments": json.dumps(args)}}]}

    lookup = [reply("search_source", {"query": "断电"}), {"role": "tool", "tool_call_id": "search_source",
              "content": "维护前必须断电。"}]
    vote = reply("submit_guided_review", submitted)

    def consult(messages, decision, request, capture):
        return [*messages, *lookup], {"assistant": vote}

    def complete(key, role, messages, tools, **kwargs):
        if key[0] == "review_location":
            assert locator is not None and messages[-1]["tool_call_id"] == "complete_review_fields"
            assert messages[-2] == reply("complete_review_fields", patch)
            assert tools[0]["function"]["parameters"]["required"] == ["turn", "defect", "anchor"]
            return {"assistant": reply("complete_review_location", locator)}
        assert patch is not None and messages[-4:-1] == [*lookup, vote]
        assert messages[-1]["tool_call_id"] == "submit_guided_review"
        tool, = tools
        schema = tool["function"]["parameters"]
        assert schema["required"] == list(schema["properties"]) == [missing]
        if missing == "margins":
            assert schema["properties"]["margins"]["required"] == ["A1.2", "A1.3"]
        return {"assistant": reply("complete_review_fields", patch)}

    monkeypatch.setattr("lib.bootstrap.review_evolution.review_evolution_tool_transport",
                        lambda runtime: SimpleNamespace(prepared_tool_turn=complete))
    recipe = {"review_repair": {"document_preview_version": 1}} if locator is not None else {}
    runtime = SimpleNamespace(recipe=recipe, client=lambda *args, **kwargs: None)
    task = {"document_review": "single", "candidate": {"turns": TURNS}}
    practice = {"system": "核实", "custom": "", "pairs": [], "closing": "提交",
                "evidence_check": {"decision_last": True, "document_margins": "逐段校对"}}
    investigation = SimpleNamespace(history=[], consult=consult)
    _, raw, details = request_guided_review(runtime, "key", "review", task, practice, investigation=investigation)
    assert investigation.history[:3] == [*lookup, vote]
    return raw, details


def test_full_supplement_keeps_original_note_and_only_completes_location(monkeypatch):
    submitted = grade(True, checks=[], margins={"A1.1": "补充断电范围"})
    patch = {"margins": {"A1.1": "明确断电范围", "A1.2": "", "A1.3": ""}}
    loc = {"turn": 1, "defect": "先断电。", "anchor": "怎么检查？"}
    raw, details = _replay(monkeypatch, submitted, patch, locator=loc)
    assert details["field_completion"]["fields"] == patch
    assert details["document_margins"]["A1.1-A1.2"] == "A1.1 补充断电范围"
    assert raw == {**grade(True, checks=[]), **loc}
    with pytest.raises(ModelJSONError):
        _replay(monkeypatch, submitted, patch, locator={**loc, "keep": False})


def test_document_recovers_nested_checks_and_complete_line_margins(monkeypatch):
    wire = json.dumps([CHECK], ensure_ascii=False).replace(r'\"', '"')
    submitted = grade(True, checks=wire, margin=None, margins={"A1.1": "甲", "A1.2": "乙", "A1.3": ""})
    raw, details = _replay(monkeypatch, submitted)
    assert details["original_submission"] == submitted
    assert details["document_margins"] == {"A1.1-A1.2": "A1.1 甲\nA1.2 乙", "A1.3": ""}
    assert raw == grade(True, checks=[{**CHECK, "inference": ref} for ref in TURNS[0]["reasoning"]])


@pytest.mark.parametrize("inference", ["R1.1", "R1.1-R1.3"])
def test_answer_span_preserves_the_whole_check_and_original_vote(monkeypatch, inference):
    check = {**CHECK, "inference": inference, "claim": "A1.1-A1.2"}
    submitted = grade(True, checks=[check], margins={"A1.1-A1.2": "", "A1.3": ""})
    raw, details = _replay(monkeypatch, submitted)
    assert details["original_submission"] == submitted
    steps = ["R1.1"] if inference == "R1.1" else list(TURNS[0]["reasoning"])
    assert raw == grade(True, checks=[{**check, "inference": step, "claim": claim}
                                    for step in steps for claim in ("A1.1", "A1.2")])
    assert _grounded_in_turns(TURNS, parse_guided_submission(raw)["checks"])
    assert recover_document_submission(raw, TURNS) == raw


@pytest.mark.parametrize("ref", ["A1.3-A1.1", "A1.1-A2.1", "A2.1-A2.2", "A1.1-A1.9", "A1.1-3",
                                 "A1.1-A1.2 另见 A1.3", "A1.1-A1.3", "A1.1-A1." + "9" * 4500])
def test_answer_span_must_resolve_every_fragment_in_the_request_turn(ref):
    turns = [{**TURNS[0], "answer": {**TURNS[0]["answer"], "A1.2": " "}},
             {"turn": 2, "answer": {"A2.1": "次轮。", "A2.2": "补充。"}}]
    raw = grade(True, checks=[{**CHECK, "inference": "R1.1", "claim": ref}])
    recovered = recover_document_submission(raw, turns)
    assert recovered == raw
    assert not _grounded_in_turns(turns[:1], parse_guided_submission(recovered)["checks"])


def test_double_range_cannot_create_an_unbounded_vote():
    turns = [{**TURNS[0], "answer": {f"A1.{n}": "答。" for n in range(1, 101)},
              "reasoning": {f"R1.{n}": "证。" for n in range(1, 101)}}]
    raw = grade(True, checks=[{**CHECK, "inference": "R1.1-R1.100", "claim": "A1.1-A1.100"}])
    assert recover_document_submission(raw, turns) == raw


def test_identical_margin_alias_leaves_score_for_original_reviewer(monkeypatch):
    notes = {"A1.1-A1.2": "核对断电次序", "A1.3": ""}
    submitted = grade(True, checks=[], grounded=False, margin=dict(notes), margins=notes)
    del submitted["grounding"]
    raw, details = _replay(monkeypatch, submitted, {"grounding": 2}, missing="grounding")
    assert raw == grade(True, checks=[], grounded=False, grounding=2)
    assert details["original_submission"] == submitted and details["document_margins"] == notes
    assert "grounding" not in details["field_completion"]["submitted"]
    with pytest.raises(ModelJSONError):
        _replay(monkeypatch, submitted, {"grounding": 2, "keep": False}, missing="grounding")
    with pytest.raises(ModelJSONError):
        _replay(monkeypatch, {**submitted, "margin": {**notes, "A1.3": "另一处勘误"}}, missing="grounding")


def test_nested_checks_preserve_many_quotations_across_separate_tests(monkeypatch):
    checks = [{**CHECK, "inference": ref, "test": f'{label}包含"甲"和"乙"，对照"丙"、"丁"及"戊"。'}
              for ref, label in [("R1.1", "首句"), ("R1.2", "次句")]]
    wire = json.dumps(checks, ensure_ascii=False).replace(r'\"', '"')
    submitted = grade(True, checks=wire, margins={"A1.1-A1.2": "", "A1.3": ""})
    raw, details = _replay(monkeypatch, submitted)
    assert raw == grade(True, checks=checks) and details["original_submission"] == submitted
    overloaded = [{**checks[0], "test": checks[0]["test"] * 2}]
    bad = json.dumps(overloaded, ensure_ascii=False).replace(r'\"', '"')
    with pytest.raises(ModelJSONError):
        _replay(monkeypatch, {**submitted, "checks": bad})


@pytest.mark.parametrize("patch", [{"margins": {"A1.2": "乙", "A1.3": ""}},
    {"margins": {"A1.1": "", "A1.2": "乙", "A1.3": ""}}, {"margins": {"A1.3": ""}},
    {"margins": {"A1.2": "乙", "A1.3": ""}, "keep": False}])
def test_only_unexamined_lines_can_be_completed(monkeypatch, patch):
    submitted = grade(True, checks=[], margins={"A1.1": "甲"})
    if patch != {"margins": {"A1.2": "乙", "A1.3": ""}}:
        with pytest.raises(ModelJSONError):
            _replay(monkeypatch, submitted, patch)
        return
    raw, details = _replay(monkeypatch, submitted, patch)
    assert details["field_completion"]["submitted"] == submitted
    assert details["field_completion"]["fields"] == patch
    assert details["document_margins"] == {"A1.1-A1.2": "A1.1 甲\nA1.2 乙", "A1.3": ""}
    assert raw == grade(True, checks=[])


def test_blank_range_must_cover_whole_nonoverlapping_paragraphs(monkeypatch):
    submitted = grade(True, checks=[], margins={"A1.1-A1.3": ""})
    _, details = _replay(monkeypatch, submitted)
    assert details["original_submission"] == submitted
    assert details["document_margins"] == {"A1.1-A1.2": "", "A1.3": ""}
    for ranges in ({"A1.1-A1.3": "错"}, {"A1.2-A1.3": ""}, {"A1.1-A1.3": "", "A1.2": "错"}):
        assert recover_document_submission({"margins": ranges}, TURNS)["margins"] == ranges


def test_full_sentence_completion_keeps_both_receipts_and_projects_only_missing_slots():
    turns = [*TURNS, {"turn": 2, "answer": {"A2.1": "复查。", "A2.2": "确认。"}}]
    original = {"margins": {"A1.1": "次序有误", "A1.3": ""}}
    patch = {"margins": {"A1.1": "操作次序有误", "A1.2": "漏了确认", "A1.3": "",
                         "A2.1": "", "A2.2": "条件不明"}}
    projected = project_document_margin_completion(original, patch, turns)
    assert projected == {"margins": {"A1.2": "漏了确认", "A2.1-A2.2": "A2.2 条件不明"}}
    merged = {"margins": {**original["margins"], **projected["margins"]}}
    assert recover_document_submission(merged, turns)["margins"]["A1.1-A1.2"] == "A1.1 次序有误\nA1.2 漏了确认"
    assert original["margins"]["A1.1"] == "次序有误" and patch["margins"]["A1.1"] == "操作次序有误"
    assert project_document_margin_completion(original, original, turns) is None
    assert project_document_margin_completion(original, {**patch, "keep": True}, turns) is None


@pytest.mark.parametrize("changes", [{"A1.1": ""}, {"A1.3": "新判断"}, {"A1.4": ""}, {"A1.2": None}])
def test_full_completion_rejects_vote_changes_and_bad_coverage(changes):
    original = {"margins": {"A1.1": "原勘误", "A1.3": ""}}
    lines = {**original["margins"], "A1.2": "", **changes}
    assert project_document_margin_completion(original, {"margins": lines}, TURNS) is None


@pytest.mark.parametrize("ref", ["R1.3-R1.1", "R1.1-R2.1", "R1.1-R1.9", "R1.1 另见 R1.3", "R1.1-R1.3",
                                 "R1.1 至 4", "R1.1 注释\x00"])
def test_ambiguous_ranges_and_empty_intermediate_lines_remain_unresolved(ref):
    turns = [{**TURNS[0], "reasoning": {**TURNS[0]["reasoning"], "R1.2": " "}}]
    raw = grade(True, checks=[{**CHECK, "inference": ref}])
    assert recover_document_submission(raw, turns) == raw


@pytest.mark.parametrize("extra", [{"checks": '[],"keep":true'}, {"checks": '[{"test":"甲","test":"乙"}]'},
    {"margin": "另有勘误"}, {"margins": {"A1.1": "", "A1.1-A1.2": "", "A1.3": ""}}, {"margins": {"A1.4": ""}}])
def test_conflicting_or_unknown_fields_cannot_disappear(monkeypatch, extra):
    raw = grade(True, **{"margins": {"A1.1-A1.2": "", "A1.3": ""}, **extra})
    with pytest.raises(ModelJSONError):
        _replay(monkeypatch, raw)


@pytest.mark.parametrize("wire", ['{"margins":{"A1.1":"错","A1.1":""}}', '{{"keep":true}', '{"keep":true'])
def test_document_tool_envelope_is_strict(wire):
    with pytest.raises(json.JSONDecodeError):
        decode_review_arguments(wire)


@pytest.mark.parametrize("case", ["resubmit", "repeat", "truncated", "visible", "foreign", "note", "broken_batch"])
def test_misplaced_lookup_gets_one_native_retry_and_no_implicit_execution(monkeypatch, case):
    from lib.contexts.review.application.reading_investigation import ReadingInvestigation
    from lib.contexts.review.infrastructure.review_evolution_request import _tool_turn
    from lib.prompts.document_review import document_investigation

    text = ("笔记。" + "<tool_call>\n<function=search_source>\n<parameter=mode>rag</parameter>"
            "<parameter=query>未正式提交</parameter>\n</function>\n</tool_call>" * 2)
    if case == "foreign":
        text = text.replace("search_source", "check_python")
    if case == "note":
        text = "<tool_call>\n<function=mark_evidence>\n<parameter=ref>A1.1</parameter></function></tool_call>"
    message = {"role": "assistant", "reasoning_content": text, "content": "另有判断" if case == "visible" else ""}
    if case == "broken_batch":
        message["tool_calls"] = [{"id": ident, "type": "function", "function": {
            "name": "search_source", "arguments": args}}
            for ident, args in [("a", '{"mode":"keyword","query":"未正式提交"}'), ("b", '{"mode":"key')]]
    choice = {"message": message, "finish_reason": "length" if case == "truncated" else "stop"}
    original = {"incomplete_response": {"status": "incomplete", "details": {"api_format": "chat",
        "reasoning_content": text, "strict_tool_response": {"choices": [choice]}}}}
    searches, requests = [], []
    source = SimpleNamespace(source_sha256="draft", search=lambda **args: searches.append(args["query"]) or {})
    review = ReadingInvestigation(document_investigation(), source, None, lambda key, run: run(), lambda: None)

    def request(key, role, messages, tools, **kwargs):
        assert kwargs["strict"] and kwargs["require_tool"]
        requests.append((messages, tools))
        step = len(requests)
        if step == 2 or step == 4 and case == "repeat":
            return {"assistant": {}, "response_details": original}
        if step == 3:
            previous, menu = requests[1]
            assert previous[1:] == messages[1:] and previous[0] != messages[0] and menu == tools
            assert messages[-1]["tool_call_id"] == "1" and "未正式提交" not in str(messages)
        if step in (1, 3):
            name, args = "search_source", {"mode": "keyword", "query": f"正式{step}"}
        else:
            assert step == 4
            name, args = "submit_guided_review", grade(False)
        return {"assistant": {"role": "assistant", "content": "", "tool_calls": [{"type": "function",
                "id": str(step), "function": {"name": name, "arguments": json.dumps(args)}}]}}

    monkeypatch.setattr("lib.bootstrap.review_evolution.review_evolution_tool_transport",
                        lambda runtime: SimpleNamespace(prepared_tool_turn=request))
    runtime = SimpleNamespace(recipe={}, check_cancel=lambda: None)
    tool = {"function": {"name": "submit_guided_review"}}
    messages = [{"role": "system", "content": "核实"}, {"role": "user", "content": "原稿"}]

    def run():
        return _tool_turn(runtime, ["key"], "review", messages, tool, True, require_tool=True, document=True,
                          investigation=review, capture=lambda *args: None)

    if case in ("resubmit", "note", "broken_batch"):
        raw, details, _ = run()
        assert raw == grade(False)
    else:
        with pytest.raises(ModelJSONError) as error:
            run()
        details = error.value.response_details
    if case in ("resubmit", "repeat", "note", "broken_batch"):
        assert details["document_tool_recovery"]["original"] == original
        assert searches == ["正式1", "正式3"] and len(requests) == 4
    else:
        assert details == original and searches == ["正式1"] and len(requests) == 2
