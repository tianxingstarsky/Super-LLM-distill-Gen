"""Review app-server notifications, without launching a model or Codex."""
from contextlib import contextmanager
from threading import Lock
from types import SimpleNamespace

import pytest

from lib.contexts.review.infrastructure.codex_monitor import monitor_codex_review
from lib.infrastructure.workflow_stream_journal import read_streams, review_stream_unit


@pytest.fixture
def review(tmp_path):
    events = []
    client = SimpleNamespace(model="local-qwen", base_url="http://127.0.0.1:8080/v1", usage={})

    @contextmanager
    def acquire(*, cancel_check, on_wait):
        cancel_check()
        on_wait({"position": 3, "active": 1, "private": "drop"})
        client.busy = True
        try:
            yield
        finally:
            client.busy = False

    client.scheduler = SimpleNamespace(acquire=acquire)
    binding = {"max_output_tokens": 768, "context_window_tokens": 16384}
    runtime = SimpleNamespace(path=tmp_path, stage="review", state={"attempt": 2},
        recipe={"node_models": {"review": {"judge": binding}}},
        _lock=Lock(), _client_locks={id(client): Lock()}, check_cancel=lambda: None,
        client=lambda role, stage: client if (stage, role) == ("review", "judge") else None,
        event=lambda kind, **fields: events.append((kind, fields)))
    return runtime, client, events


def test_codex_review_reuses_queue_and_counts_thread_totals_once(review):
    runtime, client, events = review
    client.reasoning = {"mode": "enabled", "effort": "max"}
    with review_stream_unit("unit-1"), monitor_codex_review(runtime, "judge", ["codex", 1]) as monitor:
        assert client.busy and monitor.base_url == client.base_url and monitor.model == client.model
        assert monitor.context_window == 16384 and monitor.max_output_tokens == 768 and monitor.effort == "xhigh"
        monitor.event("item/agentMessage/delta", {"delta": "核对"})
        monitor.event("item/reasoning/summaryTextDelta", {"delta": "依据"})
        monitor.event("item/tool/call", {"tool": "submit_guided_review", "arguments": {"secret": "private"}})
        for prompt, output in [(100, 25), (100, 25), (320, 77), (200, 54), (False, 1000)]:
            monitor.event("thread/tokenUsage/updated", {"tokenUsage": {"total": {
                "inputTokens": prompt, "outputTokens": output, "cachedInputTokens": 20, "reasoningOutputTokens": 5}}})
        monitor.event("turn/completed", {"turn": {"status": "interrupted"}})
        details = monitor.details()
        assert details["tool_calls"] == 1 and details["turn_status"] == "interrupted"
    assert not client.busy and not runtime._client_locks[id(client)].locked()
    assert [name for name, _ in events] == ["model_started", "model_queued", "model_tool_call", "model_finished"]
    assert events[1][1] == {"role": "judge", "position": 3, "active": 1}
    assert details["usage"] == client.usage == runtime.state["usage"]["judge"] == {
        "calls": 2, "prompt_tokens": 320, "completion_tokens": 77}
    row, = read_streams(runtime.path, active=False, run_attempt=2)
    assert row["candidate_unit_id"] == "unit-1" and row["status"] == "completed"
    assert row["text"] == "核对" and row["reasoning"] == "依据"
    assert "private" not in str((row, events, details))


def test_codex_cancel_keeps_last_usage_and_releases_slot(review):
    runtime, client, events = review
    client.reasoning = {"mode": "disabled"}

    def cancel():
        raise RuntimeError("cancelled")

    with pytest.raises(RuntimeError, match="cancelled"):
        with monitor_codex_review(runtime, "judge", ["codex", 2]) as monitor:
            assert monitor.effort == "none"
            runtime.check_cancel = cancel
            monitor.event("thread/tokenUsage/updated", {"tokenUsage": {"total": {
                "inputTokens": 100, "outputTokens": 12}}})
    assert runtime.state["usage"]["judge"] == {"calls": 1, "prompt_tokens": 100, "completion_tokens": 12}
    assert not client.busy and events[-1][0] == "model_finished"
    row, = read_streams(runtime.path, active=False, run_attempt=2)
    assert row["status"] == "interrupted"


def test_codex_without_usage_does_not_guess_token_counts(review):
    runtime, client, _ = review
    with monitor_codex_review(runtime, "judge", ["codex", 3]) as monitor:
        assert monitor.effort is None
        monitor.event("turn/started", {})
        monitor.event("item/tool/call", {"tool": "submit_guided_review"})
    assert client.usage == {"calls": 1, "prompt_tokens": 0, "completion_tokens": 0}
