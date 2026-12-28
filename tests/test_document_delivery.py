"""Document checks bind each assertion and the independent reading used at release."""
from unittest.mock import Mock

import pytest

from lib.contexts.models.contracts import ModelJSONError
from lib.contexts.review.application.review_candidate import ReviewCandidate
from lib.contexts.review.contracts import guided_release_valid
from lib.contexts.review.domain.answer_delivery import (
    answer_sections, delivery_feedback, delivery_recheck_refs, delivery_schema, document_decisions,
    inspect_delivery, review_document,
)
from lib.contexts.review.domain.guided_review import next_hint
from lib.contexts.review.domain.candidate_content import candidate_digest as digest
from lib.contexts.review.domain.document_basis import document_questions, valid_readings
from lib.contexts.review.domain.review_json import resubmission_conflict
from lib.contexts.review.infrastructure.document_basis import independent_document_read
import test_guided_review as guided

mock_llm_server = guided.mock_llm_server
setup_guided = guided.setup_guided


def test_review_context_serializes_identically_after_checkpoint_round_trip():
    import json
    history = [{"role": "system", "content": "setting"}, {"role": "user", "content": "first"},
               {"role": "user", "content": "clarify"}, {"role": "assistant", "content": "answer"}]
    stored = json.loads(json.dumps(history, sort_keys=True))
    assert json.dumps(review_document(history)) == json.dumps(review_document(stored))


def test_blind_reading_depends_on_questions_and_authorized_text_only():
    row = {"source_id": "paper", "qa_contract": {"learning_goal": "knowledge_application",
                                                  "guidance": "author plan"}}
    evidence = {"teacher_evidence": "observations", "private_notes": "review"}
    messages = [{"role": "system", "content": "style"},
                {"role": "user", "content": "What changed?"},
                {"role": "assistant", "content": "first", "reasoning_content": "rationale"},
                {"role": "user", "content": "What if it rains?"},
                {"role": "assistant", "content": "second"}]
    hits = [{"turns": [2], "text": "weather", "id": "private"}]
    packet = document_questions(row, messages, evidence, hits)
    assert packet == {"assessment": "document_basis", "source_evidence": "observations",
                      "questions": [{"turn": 1, "user": "What changed?"},
                                    {"turn": 2, "user": "What if it rains?"}],
                      "passages": [{"turns": [2], "text": "weather"}]}
    messages[2]["content"] = "revised first"
    messages[4]["reasoning_content"] = "revised second"
    assert document_questions(row, messages, evidence, hits) == packet
    assert document_questions(row, messages, evidence, []) != packet
    messages[3]["content"] = "What about another city?"
    assert document_questions(row, messages, evidence, hits) != packet
    row["qa_contract"]["learning_goal"] = "document_reading"
    assert set(document_questions(row, messages, evidence, hits)) == {"assessment", "questions"}
    messages[2]["tool_calls"] = [{"id": "t"}]
    assert document_questions(row, messages, evidence, hits) is None


def test_blind_memo_binds_every_turn_without_requiring_doubt_about_a_clear_fact():
    fact = {"turn": 1, "evidence": "The observed number is 42.", "alternatives": ""}
    assert valid_readings({"readings": [fact]}, 1)
    assert not valid_readings({"readings": [fact]}, 2)
    assert not valid_readings({"readings": [fact, fact]}, 2)
    assert not valid_readings({"readings": [{**fact, "evidence": ""}]}, 1)
    assert not valid_readings({"readings": [fact], "keep": True}, 1)


def test_malformed_memo_is_archived_but_cannot_poison_recovery():
    runtime = Mock()
    invalid = {"readings": []}
    complete = {"readings": [{"turn": 1, "evidence": "记录了变化。", "alternatives": ""}]}
    runtime.ask.side_effect = [invalid, complete]
    args = (runtime, "review", {"questions": [{"turn": 1, "user": "变化？"}]}, {"read": "独立核实"})
    with pytest.raises(ModelJSONError) as failure:
        independent_document_read(*args)
    assert failure.value.response_details["invalid_document_basis"] == invalid
    key = runtime.ask.call_args.args[0]
    assert independent_document_read(*args)["readings"] == complete["readings"]
    runtime.invalidate_checkpoint.assert_called_once_with(["call", key])


def test_document_delivery_checks_claims_and_returns_the_first_failed_turn():
    record = {"messages": [{"role": "user", "content": "试点后销量增加了。能得出什么结论？"},
        {"role": "assistant", "content": "销量增加了。一定是试点带来的。"},
        {"role": "user", "content": "能推广吗？"}, {"role": "assistant", "content": "能。"}]}
    turns = review_document(record["messages"])
    schema = delivery_schema(turns=turns, document=True)
    fields = schema["properties"]["checks"]["items"]["properties"]
    assert list(fields) == ["turn", "quote", "basis", "depends_on", "test", "finding", "ok"]
    assert "unsupported_causality" in fields["finding"]["enum"]
    assert "wrong_reading" not in fields["finding"]["enum"]
    fact = dict(turn=1, quote="A1.1", basis="试点后销量增加了", depends_on=0,
                test="用户给出增长方向。", finding="supported", ok=True)
    cause = dict(fact, quote="A1.2", test="没有排除季节因素。", finding="unsupported_causality", ok=False)
    derived = dict(cause, turn=2, quote="A2.1", depends_on=1, finding="inherited_error")
    raw = dict(checks=[derived, fact, cause], anchor="试点后销量增加了", retain="A1.1", guidance="核实因果关系。")
    result = inspect_delivery(raw, record, document=True, retain_by_id=True)
    assert not result["passed"]
    wire = delivery_schema(turns=turns, document=True, finding_only=True)
    assert "ok" not in wire["properties"]["checks"]["items"]["properties"]
    sent = dict(raw, checks=[{k: v for k, v in c.items() if k != "ok"} for c in raw["checks"]])
    assert document_decisions(sent) == raw and "ok" not in sent["checks"][0]
    conflict = dict(raw, checks=[fact, dict(cause, ok=True), derived])
    with pytest.raises(ValueError, match="inconsistent_document_delivery_check"):
        inspect_delivery(document_decisions(conflict), record, document=True)
    focus = delivery_feedback(result, record, retain_by_id=True)["focus"]
    assert focus["turn"] == 1 and focus["defect"] == "一定是试点带来的。" and focus["retain"] == "销量增加了。"
    for checks in ([fact, cause], [fact, dict(derived, depends_on=2)], [fact, dict(derived, quote="A1.1")],
                   [fact, dict(cause, quote="A1.1"), derived], [fact, dict(cause, ok=True), derived],
                   [fact, dict(cause, finding="wrong_reading"), derived], [fact, dict(derived, basis="")]):
        with pytest.raises(ValueError):
            inspect_delivery(dict(raw, checks=checks), record, document=True)
    with pytest.raises(ValueError, match="invalid_delivery_retained_reference"):
        inspect_delivery(dict(raw, retain="A1.2"), record, document=True, retain_by_id=True)


def test_document_approval_covers_each_section_and_returns_all_disputed_words_in_scope():
    record = {"messages": [{"role": "user", "content": "试点后销量增加了。"},
        {"role": "assistant", "content": "## 变化\n\n一定是试点带来的。\n\n各地都一样。"},
        {"role": "user", "content": "后来停办了。"}, {"role": "assistant", "content": "停办了。"}]}
    sections = answer_sections(review_document(record["messages"])[0]["answer"])
    assert [list(group) for group in sections] == [["A1.1", "A1.2"], ["A1.3"]]
    first = dict(turn=1, quote="A1.2", basis="销量增加", depends_on=0, test="有记录", finding="supported", ok=True)
    last = dict(first, turn=2, quote="A2.1")
    raw = dict(checks=[first, last], anchor="", retain="", guidance="")
    turns = review_document(record["messages"])
    slots = delivery_schema(turns=turns, document=True, section_slots=True)["properties"]["checks"]
    assert slots["required"] == ["A1.1", "A1.3", "A2.1"]
    fields = slots["properties"]["A1.1"]["items"]["properties"]
    assert fields["quote"]["enum"] == ["A1.1", "A1.2"] and not {"turn", "ok"} & fields.keys()
    entry = {k: v for k, v in first.items() if k not in {"ok", "turn"}}
    sent = {"A2.1": [dict(entry, quote="A2.1")], "A1.1": [entry]}
    with pytest.raises(ValueError, match="unexamined_document_section"):
        document_decisions(dict(raw, checks=sent), assigned_turns=turns)
    with pytest.raises(ValueError, match="invalid_delivery_check"):
        document_decisions(dict(raw, checks={**sent, "A1.3": [entry]}), assigned_turns=turns)
    sent["A1.3"] = [dict(entry, quote="A1.3")]
    normalized = document_decisions(dict(raw, checks=sent), assigned_turns=turns)
    assert normalized["checks"] == [first, dict(first, quote="A1.3"), last]
    partial = {"checks": {"A1.1": [dict(entry, finding="unsupported_claim")]}}
    assert resubmission_conflict({"properties": {"checks": slots}}, partial, "", {"checks": sent}) == "checks"
    with pytest.raises(ValueError, match="unexamined_document_section"):
        inspect_delivery(raw, record, document=True)
    with pytest.raises(ValueError, match="invalid_delivery_check"):
        inspect_delivery(dict(raw, checks=[dict(first, quote="A1.2,A1.3"), last]), record, document=True)
    missing = dict(first, finding="unsupported_claim", ok=False)
    inherited = dict(missing, quote="A1.3", finding="inherited_error", depends_on=1, basis="沿用了同轮 A1.2 的前提")
    raw.update(checks=[inherited, missing, last], anchor='U1.1："销量增加了。"', guidance="后来停办了")
    failed = inspect_delivery(raw, record, document=True)
    feedback = delivery_feedback({**failed, "independent_basis": {"version": 1}}, record, retain_by_id=True)
    hint = next_hint("multiturn", record, feedback, {})
    assert hint["anchor"] == "试点后销量增加了。"
    assert [s.strip() for s in hint["reconsider"]] == ["一定是试点带来的。", "各地都一样。"]
    assert "后来停办了" not in str(hint)
    for basis in ("A1.1", "A1.3", "A1.20", "A2.1"):
        with pytest.raises(ValueError, match="inconsistent_document_delivery_check"):
            inspect_delivery(dict(raw, checks=[missing, dict(inherited, basis=basis), last]), record, document=True)


def test_revised_dialogue_revisits_unmodified_claim_without_inheriting_the_decision():
    draft = {"messages": [{"role": "user", "content": "试点好用吗？"},
        {"role": "assistant", "content": "一定好用。"},
        {"role": "user", "content": "适合所有人吗？"},
        {"role": "assistant", "content": "取决于年龄。各地都适用。"}]}
    previous = {"payload": draft, "delivery": {"raw_response": {"checks": [
        dict(turn=1, quote="A1.1", ok=False), dict(turn=2, quote="A2.2", ok=False)]}}}
    revised = {"messages": [draft["messages"][0], {"role": "assistant", "content": "在试点地区有效。"},
                            *draft["messages"][2:]]}
    refs = delivery_recheck_refs([previous], revised["messages"])
    assert refs == ["A2.2"]
    first = dict(turn=1, quote="A1.1", basis="地区限定", depends_on=0, test="核对试点", finding="supported", ok=True)
    last = dict(first, turn=2, quote="A2.1")
    raw = dict(checks=[first, last], anchor="", retain="", guidance="")
    with pytest.raises(ValueError, match="unexamined_document_reference"):
        inspect_delivery(raw, revised, document=True, recheck_refs=refs)
    raw["checks"].append(dict(last, quote="A2.2", basis="原文说明各地均适用该年龄限制"))
    assert inspect_delivery(raw, revised, document=True, recheck_refs=refs)["passed"]


def test_document_release_rechecks_independent_basis_after_audit_rebinding(setup_guided):
    port, first, grades, _ = setup_guided
    config = port.recipe["review_repair"]
    config["paired_answers"] = True
    port.recipe["guided_review"].update(version=2, delivery="核对正式答复", delivery_version="answer-delivery/3")
    check = dict(turn=1, quote="A1.1", test="核实步骤。", ok=True)
    grades.extend([guided.grade(True), dict(checks=[check], anchor="", retain="", guidance="")])
    final, = ReviewCandidate(port, port.recipe).execute({"target": "sft", "record": first})
    payload = port.payload("sft", final)
    assert guided_release_valid(final, payload, config)
    audit = final["guided_review"]
    delivery = audit["attempts"][-1]["delivery"]
    delivery["independent_basis"] = {"version": 1, "input_sha256": digest("questions"),
        "checkpoint_sha256": digest("checkpoint"),
        "readings": [{"turn": 1, "evidence": "按题设条件核实步骤。", "alternatives": ""}]}
    delivery["raw_response"]["checks"][0].update(basis="题设步骤", depends_on=0, finding="supported")
    delivery["response_sha256"] = digest(delivery["raw_response"])
    delivery["checkpoint"].update(response_sha256=delivery["response_sha256"], document_basis_version=1,
                                  document_basis_sha256=digest(delivery["independent_basis"]))
    final["review_repair"]["guided_sha256"] = digest(audit)
    assert guided_release_valid(final, payload, config)
    delivery["independent_basis"]["readings"][0]["evidence"] = "修改过的条件。"
    final["review_repair"]["guided_sha256"] = digest(audit)
    assert not guided_release_valid(final, payload, config)
    del delivery["independent_basis"]
    final["review_repair"]["guided_sha256"] = digest(audit)
    assert not guided_release_valid(final, payload, config)
