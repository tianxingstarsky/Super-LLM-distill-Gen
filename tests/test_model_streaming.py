"""Real SDK SSE decoding and interrupted-output safety, with no network."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace as Obj

import httpx
import pytest

from lib.llm_client import BudgetGuard, ChatClient, chat_json
from lib.model_request_reliability import ModelRequestError
from lib.model_streaming import ModelStreamError, consume_stream


def test_buffered_progress_only_reports_local_counters_for_the_pinned_server(tmp_path, monkeypatch):
    from lib.contexts.models.infrastructure import request_runtime as runtime

    pin = runtime._endpoint_pin("local", "model", {"base_url": "http://127.0.0.1:8080/v1"})
    monkeypatch.setattr(runtime, "snapshot_backend_endpoint", lambda *args: pin)
    calls = []

    def status(url, **options):
        calls.append(url)
        assert not options["follow_redirects"] and not options["trust_env"]
        return httpx.Response(200, json={"busy": True, "generated": 123, "tokens_per_s": 45.67,
                                         "tail": "private output", "prompt_tokens": 20})

    monkeypatch.setattr(httpx, "get", status)
    assert runtime.local_strata_progress(tmp_path, pin) == {"generated": 123, "speed": 45.7}
    assert runtime.local_strata_progress(tmp_path, {**pin, "endpoint_origin": "https://example.org"}) is None
    assert runtime.local_strata_progress(tmp_path, {**pin, "config_sha256": "changed"}) is None
    assert calls == ["http://127.0.0.1:8080/status"]


_spec = importlib.util.spec_from_file_location("model_streaming_fixtures", Path(__file__).with_name("model_streaming_fixtures.py"))
_helpers = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_helpers)
fixture, sdk_client, sse_response, unfinished = (_helpers.fixture, _helpers.sdk_client,
                                               _helpers.sse_response, _helpers.unfinished)
MESSAGES = [{"role": "user", "content": "Return JSON"}]


def test_buffered_local_json_is_validated_after_live_deltas(monkeypatch):
    calls, events, probes = [], [], []

    def status(url, **kwargs):
        probes.append(url)
        assert kwargs["trust_env"] is False and kwargs["follow_redirects"] is False
        return httpx.Response(200, json={"service": "strata", "structured_output": {
            "stream_buffered": True, "method": "prompt_and_validate", "constrained_decoding": False}})

    class DelayedAnswer(httpx.SyncByteStream):
        def __iter__(self):
            parts = fixture("chat").split(b"\n\n")
            for part in parts:
                if b'"content":' in part and b'reasoning_content' not in part and b'ok' in part:
                    assert any(event.get("channel") == "reasoning" for event in events)
                yield part + b"\n\n"

    def handle(request):
        calls.append(json.loads(request.content))
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, stream=DelayedAnswer())

    monkeypatch.setattr(httpx, "get", status)
    client = sdk_client("chat", handle)
    client.base_url = "http://127.0.0.1:8080/v1"
    try:
        assert chat_json(client, MESSAGES, on_stream=events.append) == {"answer": "ok"}
        assert calls[0]["stream"] and "response_format" not in calls[0]
        assert calls[0]["messages"][1:] == MESSAGES
        assert client.buffered_structured_stream and probes == ["http://127.0.0.1:8080/v1/status"]
        assert events[-1]["type"] == "response_completed"
    finally:
        client.client.close()


def test_buffered_endpoint_decodes_only_one_json_object_not_executable_tools():
    from lib.contexts.models.infrastructure.request_adapter import decode_stream_object
    # A live local reviewer emitted this mixed wrapper after an otherwise
    # complete stream. No missing fields or damaged JSON are filled in.
    wrapper = '<tool_call>\n<function=JSON>\n{"keep": false}\n```'
    assert decode_stream_object(wrapper) == {"keep": False}
    for bad in ('[]', '{"answer":1} trailing', '{"answer":NaN}', wrapper.replace("JSON", "run"),
                wrapper.replace("false}", "false"), wrapper.replace("false}", "false}{}")):
        with pytest.raises(json.JSONDecodeError):
            decode_stream_object(bad)


def test_strata_joint_penalty_stays_on_the_review_request():
    from lib.contexts.review.infrastructure.review_evolution_request import stream_review_recovery

    calls = []
    def handle(request):
        calls.append(json.loads(request.content))
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=fixture("chat"))

    client = sdk_client("chat", handle)
    client.model = "qwen4-local"
    client.buffered_structured_stream = True
    client.workflow_sampling = {"temperature": 0.8, "top_p": 0.95}
    schema = {"type": "object", "properties": {"answer": {"type": "string"}, "answer_check": {}}}
    try:
        for penalty in (1.05, 1.0):
            stream_review_recovery(client, [{"role": "system", "content": "Review."}], schema,
                qwen4_sampling={"repetition_penalty": penalty, "penalty_last_n": 512}, on_stream=lambda _: None)
            assert calls[-1]["repetition_penalty"] == penalty and calls[-1]["penalty_last_n"] == 512
            assert calls[-1]["temperature"] == 0.8 and calls[-1]["top_p"] == 0.95
        client.chat(MESSAGES, on_stream=lambda _: None)
        assert "repetition_penalty" not in calls[-1] and "penalty_last_n" not in calls[-1]
    finally:
        client.client.close()


def test_strata_routes_machine_contracts_without_buffering_neighbouring_native_turns(monkeypatch):
    from lib.contexts.workflows.domain.model_request import NodeModelRequest
    calls, events = [], []
    monkeypatch.setattr(httpx, "get", lambda *a, **k: httpx.Response(200, json={
        "service": "strata", "structured_output": {"stream_buffered": True,
        "formats": ["json_object", "json_schema"], "method": "prompt_and_validate", "constrained_decoding": False}}))

    def handle(request):
        calls.append(json.loads(request.content))
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=fixture("chat"))

    client = sdk_client("chat", handle)
    client.base_url = "http://127.0.0.1:8080/v1"
    schema = {"type": "object", "properties": {"answer": {"type": "string"}},
              "required": ["answer"], "additionalProperties": False}
    try:
        assert client.strata_json_schema
        client.chat(MESSAGES, on_stream=events.append)
        for prompt, contract in (("workflow.qa_director", None), ("workflow.review_score", schema),
                                 ("workflow.trim", None)):
            node = NodeModelRequest([], "generation", prompt, {}, response_schema=contract)
            assert chat_json(client, MESSAGES, response_schema=node.structured_contract,
                             on_stream=events.append) == {"answer": "ok"}
        client.chat(MESSAGES, on_stream=events.append)
        assert all(c["stream"] and "tools" not in c for c in calls)
        assert [c.get("response_format", {}).get("type") for c in calls] == [
            None, "json_object", "json_schema", None, None]
        assert calls[2]["response_format"]["json_schema"]["schema"] == schema
        assert [e["format"] for e in events if e["type"] == "structured_buffering"] == [
            "json_object", "json_schema"]
    finally:
        client.client.close()


@pytest.mark.parametrize("api", ["chat", "responses", "anthropic"])
def test_actual_sdk_streaming_deltas_usage_and_request_format(api):
    calls, events = [], []
    def handle(request):
        calls.append(json.loads(request.content))
        return sse_response(fixture(api))
    client = sdk_client(api, handle)
    try:
        assert chat_json(client, MESSAGES, max_tokens=32768, on_stream=events.append) == {"answer": "ok"}
        assert calls[0]["stream"] is True
        assert calls[0]["max_output_tokens" if api == "responses" else "max_tokens"] == 32768
        assert client.usage == {"prompt_tokens": 17, "completion_tokens": 8, "calls": 1}
        assert events[0] == {"type": "start", "api_format": api}
        assert "".join(event["text"] for event in events if event.get("channel") == "text") == '{"answer":"ok"}'
        assert "".join(event["text"] for event in events if event.get("channel") == "reasoning") == "Check the source."
        assert events[-1]["type"] == "response_completed"
        assert "SUPER-SECRET" not in json.dumps(events)
    finally:
        client.client.close()


@pytest.mark.parametrize("api", ["chat", "responses", "anthropic"])
def test_valid_json_prefix_without_protocol_completion_is_rejected(api):
    calls, events = [], []
    def handle(request):
        calls.append(request)
        return sse_response(unfinished(api))
    client = sdk_client(api, handle)
    try:
        with pytest.raises(ModelStreamError, match="^model_stream_incomplete$"):
            chat_json(client, MESSAGES, on_stream=events.append)
        assert len(calls) == 1  # Never silently replay a partially received request.
        assert '{"answer":"ok"}' == "".join(event["text"] for event in events if event.get("channel") == "text")
        assert not any(event["type"] == "response_completed" for event in events)
    finally:
        client.client.close()


class BrokenSSE(httpx.SyncByteStream):
    def __init__(self, data):
        self.data, self.closed = data, False
    def __iter__(self):
        yield self.data
        raise httpx.ReadError("connection dropped SUPER-SECRET-KEY")
    def close(self):
        self.closed = True


@pytest.mark.parametrize("api", ["chat", "responses", "anthropic"])
def test_disconnect_keeps_visible_prefix_closes_transport_and_books_budget(api, tmp_path):
    body, events = BrokenSSE(unfinished(api)), []
    client = sdk_client(api, lambda request: httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=body))
    client.price_input = client.price_output = 1.0
    client.budget = BudgetGuard(tmp_path, 1, hard_stop=True)
    try:
        with pytest.raises(ModelRequestError, match="model_stream_interrupted") as error:
            client.chat(MESSAGES, max_tokens=32768, retries=1, json_mode=True, on_stream=events.append)
        assert error.value.kind == "transient" and error.value.attempts == 1
        assert body.closed
        booked = json.loads((tmp_path / "data/output/budget.json").read_text(encoding="utf-8"))
        assert booked["spent_usd"] == pytest.approx((131072 + 32768) / 1e6)
        assert not booked["reservations"]
        assert any(event.get("channel") == "text" for event in events)
        assert "SUPER-SECRET" not in json.dumps(events)
    finally:
        client.client.close()


@pytest.mark.parametrize("api,events", [
    ("chat", [{"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
              {"choices": [{"index": 0, "delta": {"content": "late"}, "finish_reason": None}]}]),
    ("responses", [{"type": "response.completed", "response": {"status": "completed"}},
                   {"type": "response.output_text.delta", "delta": "late"}]),
    ("anthropic", [{"type": "message_delta", "delta": {"stop_reason": "end_turn"}},
                   {"type": "message_stop"},
                   {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "late"}}]),
])
def test_late_content_after_terminal_is_rejected(api, events):
    with pytest.raises(ModelStreamError, match="model_stream_invalid_event"):
        consume_stream(iter(events), api, lambda event: None)


@pytest.mark.parametrize("api", ["chat", "responses", "anthropic"])
def test_output_limit_is_not_a_success_even_with_valid_json(api):
    data = fixture(api)
    if api == "chat":
        data = data.replace(b'"finish_reason":"stop"', b'"finish_reason":"length"')
    elif api == "responses":
        data = data.replace(b"response.completed", b"response.incomplete").replace(b'"status":"completed"', b'"status":"incomplete"')
    else:
        data = data.replace(b'"stop_reason":"end_turn"', b'"stop_reason":"max_tokens"')
    client = sdk_client(api, lambda request: sse_response(data))
    try:
        with pytest.raises(ModelStreamError, match="model_stream_incomplete"):
            chat_json(client, MESSAGES, on_stream=lambda event: None)
    finally:
        client.client.close()


@pytest.mark.parametrize("api", ["chat", "responses", "anthropic"])
def test_explicit_output_limit_is_typed_and_never_retried_as_a_connection_failure(api):
    from lib.contexts.models.contracts import ModelOutputLimitError
    from lib.model_request_reliability import classify_request_error
    calls = []
    data = fixture(api)
    if api == "chat":
        data = data.replace(b'"finish_reason":"stop"', b'"finish_reason":"length"')
    elif api == "responses":
        data = data.replace(b"response.completed", b"response.incomplete").replace(
            b'"status":"completed"', b'"status":"incomplete","incomplete_details":{"reason":"max_output_tokens"}')
    else:
        data = data.replace(b'"stop_reason":"end_turn"', b'"stop_reason":"max_tokens"')
    def handle(request):
        calls.append(request)
        return sse_response(data)
    client = sdk_client(api, handle)
    try:
        with pytest.raises(ModelOutputLimitError) as caught:
            chat_json(client, MESSAGES, on_stream=lambda event: None)
        assert classify_request_error(caught.value) == {"kind": "invalid", "code": "model_output_limit"}
        assert len(calls) == 1
    finally:
        client.client.close()


@pytest.mark.parametrize("api", ["chat", "responses", "anthropic"])
def test_explicit_pre_stream_rejection_falls_back_and_remembers_capability(api):
    calls, events = [], []
    full = {"chat": {"id": "chat-test", "object": "chat.completion", "created": 1, "model": "writer",
                     "choices": [{"index": 0, "message": {"role": "assistant", "content": '{"answer":"ok"}'}, "finish_reason": "stop"}]},
            "responses": {"id": "resp-test", "object": "response", "created_at": 1, "status": "completed", "model": "writer",
                          "output": [{"type": "message", "id": "msg-test", "role": "assistant", "status": "completed",
                                      "content": [{"type": "output_text", "text": '{"answer":"ok"}', "annotations": []}]}]},
            "anthropic": {"id": "msg-test", "type": "message", "role": "assistant", "model": "writer",
                          "content": [{"type": "text", "text": '{"answer":"ok"}'}], "stop_reason": "end_turn",
                          "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1}}}[api]
    def handle(request):
        body = json.loads(request.content)
        calls.append(body)
        if "stream" in body:
            return httpx.Response(400, json={"error": {"message": "stream is not supported SUPER-SECRET-KEY", "type": "invalid_request_error"}})
        return httpx.Response(200, json=full)
    client = sdk_client(api, handle)
    try:
        for _ in range(2):
            assert chat_json(client, MESSAGES, on_stream=events.append) == {"answer": "ok"}
        assert len(calls) == 3 and calls[0]["stream"] is True
        assert "stream" not in calls[1] and "stream" not in calls[2]
        assert events[-1]["type"] == "response_completed"
        assert "SUPER-SECRET" not in json.dumps(events)
    finally:
        client.client.close()


def test_callback_cancellation_propagates_without_retry_and_closes_stream():
    class Cancelled(Exception):
        pass
    body, calls = BrokenSSE(unfinished("chat")), []
    def handle(request):
        calls.append(request)
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=body)
    client = sdk_client("chat", handle)
    def cancel(event):
        if event["type"] == "delta":
            raise Cancelled()
    try:
        with pytest.raises(Cancelled):
            chat_json(client, MESSAGES, on_stream=cancel)
        assert len(calls) == 1 and body.closed
    finally:
        client.client.close()
