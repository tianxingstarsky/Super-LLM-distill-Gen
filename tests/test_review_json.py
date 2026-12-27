"""Text-only review recovery, using the real JSON request and release policies offline."""
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from lib.contexts.models.application.request_json import RequestJSONResponse
from lib.contexts.models.contracts import ModelRequestError, ModelStreamError
from lib.contexts.models.infrastructure.retry import TenacityRetry
from lib.contexts.review.application.review_candidate import ReviewCandidate
from lib.contexts.review.contracts import decode_review_json, guided_release_valid
import test_guided_review as guided

mock_llm_server = guided.mock_llm_server
setup_guided = guided.setup_guided
grade = guided.grade


def test_local_document_margins_share_one_review_and_stay_out_of_the_vote():
    from lib.contexts.review.infrastructure.review_evolution_request import request_guided_review
    from lib.contexts.review.domain.guided_review import passes

    notes = {"A1.1-A1.2": "", "A1.3": ""}
    runtime = SimpleNamespace(client=Mock(return_value=SimpleNamespace(strata_json_schema=True)),
                              ask=Mock(return_value={**grade(True), "margins": notes}))
    turn = {"user": {"U1.1": "怎么检查？"}, "reasoning": {"R1.1": "先断电。"},
            "answer": {"A1.1": "## 检查\n\n", "A1.2": "先断电。\n\n", "A1.3": "再检查。"}}
    task = {"document_review": "single", "assessment": "guided_review", "submission_contract": "guided_v1",
            "candidate": {"turns": [turn]}}
    lesson = {"system": "核实", "custom": "", "pairs": [],
              "evidence_check": {"decision_last": True, "document_margins": "逐段校对"}}
    vote, raw, details = request_guided_review(runtime, "key", "generation", task, lesson)
    assert runtime.ask.call_count == 1
    schema = runtime.ask.call_args.kwargs["response_schema"]["properties"]
    assert list(schema)[0] == "margins" and schema["margins"]["required"] == list(notes)
    assert details["document_margins"] == notes and raw == grade(True) and vote["verdict"]["keep"]
    body = {"messages": [{"role": "user", "content": "怎么检查？"},
                         {"role": "assistant", "content": "".join(turn["answer"].values()),
                          "reasoning_content": "先断电。"}]}
    receipt = {**vote, "response_details": details, "status": "observed"}
    assert passes(receipt, {"score_threshold": .8}, body)
    details["document_margins"] = {**notes, "A1.3": "顺序需要核实。"}
    assert not passes(receipt, {"score_threshold": .8}, body)


def _review(setup, *responses):
    port, first, _, author = setup
    port.client.return_value = SimpleNamespace(strata_json_schema=True)
    port.recipe["guided_review"].update(delivery="单独检查末答", delivery_version="answer-delivery/3")
    port.recipe["review_repair"].update(paired_answers=True, score_threshold=.8)
    chat = Mock(side_effect=responses)
    model = SimpleNamespace(chat=chat, parse_json=json.loads, commit_details=lambda *_: None)
    transport = RequestJSONResponse(model, retry=TenacityRetry())

    def ask(key, role, prompt, payload, **options):
        assert options["allow_reasoning_fallback"] is False and options["structured_response_attempts"] == 1
        return transport.execute([{"role": "system", "content": options["instruction"]},
                                  *options.get("review_exchange", ())],
                                 retries=1, response_schema=options["response_schema"],
                                 allow_reasoning_fallback=options["allow_reasoning_fallback"])

    port.ask = Mock(side_effect=ask)
    reviewer = ReviewCandidate(port, port.recipe)
    task = {"target": "sft", "record": first}
    row, = reviewer.execute(task)
    assert reviewer.execute(task) == [row]  # Resume even after a terminal invalid reply.
    assert len(author.calls) == 1 and chat.call_count == len(responses)
    if row["status"] == "eligible":
        assert guided_release_valid(row, port.payload("sft", row), port.recipe["review_repair"])
    return row, chat


_DELIVERY = json.dumps({"checks": {"turn": 1, "ok": True, "quote": "A1.1", "test": "已核对。"},
                        "anchor": "", "retain": "", "guidance": ""})


def test_review_repairs_only_prose_quotes_and_exact_top_level_schema_echo(setup_guided):
    raw = grade(True, additionalProperties=False)
    raw["checks"][0]["test"] = '原文的"操作顺序"与"前提"一致。'
    text = json.dumps(raw, ensure_ascii=False).replace(r'\"', '"')
    assert decode_review_json(text) == raw
    row, _ = _review(setup_guided, text, _DELIVERY)
    assert row["status"] == "eligible"
    observed = row["review_observation"]
    assert observed["checkpoint"]["kind"] == "review_observation"
    assert observed["response_details"]["original_submission"] == raw
    assert observed["response_details"]["review_format_recovery"]["original_text"] == text
    assert observed["raw_response"]["checks"] == raw["checks"]


def test_missing_rejection_turn_uses_a_unique_draft_quote_without_resubmission(setup_guided):
    from lib.contexts.review.domain.review_json import bind_rejected_turn

    setup_guided[0].recipe["review_repair"]["guided_rounds"] = 0
    raw = grade(False)
    del raw["turn"]
    row, _ = _review(setup_guided, json.dumps(raw))
    observed = row["review_observation"]
    assert row["status"] == "quarantined" and observed["raw_response"] == grade(False)
    assert observed["response_details"]["original_submission"] == raw
    turn = {"answer": {"A1.1": raw["defect"]}}
    assert bind_rejected_turn(raw, [turn, turn]) is raw
    assert bind_rejected_turn(raw, [{"user": {"U1.1": raw["defect"]}}]) is raw


def test_complete_nested_scores_need_no_resubmission_and_cannot_override_a_vote(setup_guided):
    from lib.contexts.review.domain.review_json import flat_guided_scores

    expected = grade(True)
    expected["checks"][0].pop("turn")
    raw = dict(expected, recheck_answer_refs=[])
    raw["scores"] = {"correctness": raw["correctness"],
                     **{k: raw.pop(k) for k in ("reasoning", "grounding", "instruction", "safety")}}
    row, _ = _review(setup_guided, json.dumps(raw), _DELIVERY)
    assert row["status"] == "eligible"
    observed = row["review_observation"]
    assert observed["response_details"]["original_submission"] == raw
    assert observed["raw_response"] == expected
    with pytest.raises(ValueError, match="conflicting_review_scores"):
        flat_guided_scores(dict(raw, correctness=1))
    assert flat_guided_scores(dict(raw, recheck_answer_refs=["A1.1"]))["recheck_answer_refs"] == ["A1.1"]


@pytest.mark.parametrize("setup_guided", ["visual"], indirect=True)
def test_missing_joint_section_requests_only_the_body_reader(setup_guided, monkeypatch):
    from lib.contexts.review.infrastructure import visual_evidence
    from lib.prompts.visual_dialogue import DELIVERY_V1, JOINT_DELIVERY_V1

    port, first, _, _ = setup_guided
    port.recipe["guided_review"]["version"] = 2
    port.recipe["visual_review"].update(delivery=DELIVERY_V1, joint_delivery=JOINT_DELIVERY_V1)
    monkeypatch.setattr(visual_evidence, "independent_image_read",
                        lambda *_: {"images": first["images"], "observations": "图示先断电再检查。",
                                    "limits": "", "landmarks": []})
    primary = grade(True)
    primary["checks"][0].pop("turn")
    body = {"checks": [{"turn": 1, "quote": "A1.1", "basis": "图示第一步为断电。", "depends_on": 0,
                        "ok": True, "finding": "supported", "test": "先断电再检查。"}],
            "anchor": "", "retain": "", "guidance": ""}
    row, _ = _review(setup_guided, json.dumps(primary), json.dumps(body))
    assert row["status"] == "eligible"
    assert [call.args[3]["assessment"] for call in port.ask.call_args_list] == ["guided_review", "answer_delivery"]


@pytest.mark.parametrize("bad", [
    '{"reason":"text "quoted" here"', '{"keep":false,"keep":true}', '{"test":"abc" "keep":true}',
    '{"test":"ok"}{}', '{"keep":true} extra', '{"test":"abc","safety":NaN}', '{"safety":1e999}', "[]", "",
    '{{{"keep":true}', '{{"keep":true}}', '{{"keep":true', '{{"keep":true}{}', '{{"keep":true,"keep":false}',
    '{"keep":false,\n{"keep":true}', '{{"reason":"text "quoted" here"}', '{{"safety":NaN}',
])
def test_review_decoder_does_not_select_or_complete_a_decision(bad):
    with pytest.raises(json.JSONDecodeError):
        decode_review_json(bad)


def test_stream_restarted_before_first_field_keeps_one_complete_receipt():
    from lib.contexts.models.contracts import ModelJSONError
    from lib.contexts.review.infrastructure.review_evolution_request import stream_review_recovery

    messages = [{"role": "system", "content": "Review."}]
    schema = {"type": "object", "properties": {"keep": {"type": "boolean"}}, "required": ["keep"]}
    text = '{\n{"keep":false}'
    client = Mock()
    client.chat.side_effect = [text, text, '{\n{}']
    receipt = {"kind": "duplicate_opening_brace", "original_text": text}
    raw = stream_review_recovery(client, messages, schema)
    assert raw == decode_review_json(text) == {"keep": False}
    assert raw.response_details["review_format_recovery"] == receipt
    details = {}
    assert stream_review_recovery(client, messages, schema, response_details=details) == raw
    assert details["review_format_recovery"] == receipt
    with pytest.raises(ModelJSONError) as invalid:
        stream_review_recovery(client, messages, schema)
    assert invalid.value.submission == {}


def test_empty_review_then_restarted_object_preserves_both_visible_receipts(setup_guided):
    raw = grade(True)
    raw["checks"][0]["test"] = '原文中的 "{顺序}" 已核对。'
    text = "{\n" + json.dumps(raw, ensure_ascii=False)
    row, _ = _review(setup_guided, "", text, _DELIVERY)
    assert row["status"] == "eligible" and row["review_observation"]["raw_response"] == raw
    details = row["review_observation"]["response_details"]["review_format_recovery"]
    assert details["original_text"] == ""
    assert details["replacement_recovery"] == {"kind": "duplicate_opening_brace", "original_text": text}


def test_recovery_stream_keeps_images_and_requires_one_complete_decision():
    from lib.contexts.models.contracts import ModelJSONError
    from lib.contexts.review.infrastructure.review_evolution_request import stream_review_recovery

    messages = [{"role": "system", "content": "Review."},
                {"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:..."}}]}]
    schema = {"type": "object", "properties": {"keep": {"type": "boolean"}},
              "required": ["keep"], "additionalProperties": False}
    fenced = '```json\n{"keep":false}\n```'
    client = Mock()
    client.chat.side_effect = [fenced, fenced + "\n" + fenced, '{"keep":1}', '{"keep":true,"keep":false}']
    assert stream_review_recovery(client, messages, schema) == {"keep": False}
    call = client.chat.call_args
    assert not call.kwargs["json_mode"] and not call.kwargs["allow_reasoning_fallback"]
    assert call.args[0][1] == messages[1] and messages[0]["content"] == "Review."
    for _ in range(3):
        with pytest.raises(ModelJSONError):
            stream_review_recovery(client, messages, schema)
    assert client.chat.call_count == 4


def test_joint_review_can_follow_an_explanation_but_never_supersede_another_vote():
    from lib.contexts.models.contracts import ModelJSONError
    from lib.contexts.review.domain.review_json import resubmission_conflict
    from lib.contexts.review.infrastructure.review_evolution_request import stream_review_recovery

    messages = [{"role": "system", "content": "Check both turns."}]
    schema = {"type": "object", "required": ["answer_check"], "properties": {
        "answer_check": {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]}}}
    decision = '{"answer_check":{"ok":false}}'
    visible = "The second answer contradicts the chart.\n\n" + decision
    client = Mock(model="qwen4-local")
    client.chat.return_value = visible
    details = {}
    assert stream_review_recovery(client, messages, schema, response_details=details) == json.loads(decision)
    assert details["review_format_recovery"]["original_text"] == visible
    assert client.chat.call_args.kwargs["temperature"] == 1.0
    for output in (decision + "\n\n" + decision, visible[:-1], visible + " trailing text", '"keep": true\n\n' + decision):
        client.chat.return_value = output
        with pytest.raises(ModelJSONError):
            stream_review_recovery(client, messages, schema)
    assert resubmission_conflict(schema, None, visible[:-2], {"answer_check": {"ok": True}}) == "answer_check"


@pytest.mark.parametrize("response", ["", '{"checks":[', '{}'])
def test_review_allows_one_format_resubmission_in_same_schema(setup_guided, response):
    row, chat = _review(setup_guided, response, json.dumps(grade(True)), _DELIVERY)
    assert row["status"] == "eligible"
    details = row["review_observation"]["response_details"]["review_format_recovery"]
    assert details["kind"] == "resubmission" and details["original_text"] == response
    first, second, _ = chat.call_args_list
    assert first.kwargs["response_schema"] == second.kwargs["response_schema"]


@pytest.mark.parametrize("response", ['{"keep":false}', '{"keep":false,"checks":[', '{\n{"keep":false,"checks":['])
def test_format_resubmission_cannot_overwrite_a_rejection(setup_guided, response):
    row, _ = _review(setup_guided, response, json.dumps(grade(True)))
    assert row["status"] == "quarantined"
    assert row["review_observation"]["response_details"]["review_format_recovery"]["conflict"] == "keep"


def test_incomplete_delivery_cannot_turn_a_failed_check_into_approval(setup_guided):
    row, _ = _review(setup_guided, json.dumps(grade(True)), '{"checks":[{"turn":1,"ok":false}]}', _DELIVERY)
    assert row["guided_review"]["stop"] == "delivery_invalid"
    details = row["guided_review"]["attempts"][0]["delivery"]["response_details"]
    assert details["review_format_recovery"]["conflict"] == "checks"


def test_complete_refusal_is_not_a_format_retry(setup_guided):
    setup_guided[0].recipe["review_repair"]["guided_rounds"] = 0
    row, _ = _review(setup_guided, json.dumps(grade(False)))
    assert row["guided_review"]["stop"] == "round_limit"


def test_empty_resubmission_stays_invalid_and_never_gets_a_third_attempt(setup_guided):
    row, _ = _review(setup_guided, "", "")
    assert row["guided_review"]["stop"] == "review_invalid"


def test_bad_delivery_citation_is_not_a_format_retry(setup_guided):
    row, _ = _review(setup_guided, json.dumps(grade(True)), _DELIVERY.replace("A1.1", "A1.99"))
    assert row["guided_review"]["stop"] == "delivery_invalid"


def test_interrupted_review_does_not_purchase_a_format_retry(setup_guided):
    row, _ = _review(setup_guided, ModelStreamError("model_stream_incomplete"))
    assert row["review_observation"]["error"] == "model_stream_incomplete"


def test_unavailable_delivery_retry_keeps_first_receipt(setup_guided):
    row, _ = _review(setup_guided, json.dumps(grade(True)), '{"checks":', ModelRequestError("offline", "fatal", 1))
    assert row["guided_review"]["stop"] == "delivery_unavailable"
    details = row["guided_review"]["attempts"][0]["delivery"]["response_details"]
    assert details["review_format_recovery"]["original_text"] == '{"checks":'
