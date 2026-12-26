"""A single visible-only question on the director's frozen model binding."""
from contextlib import suppress
from copy import copy
from urllib.parse import urlsplit

from lib.infrastructure.workflow_store import digest
from lib.infrastructure.workflow_stream_journal import StreamJournal


def _question_client(shared):
    # Explicit node effort outranks the legacy thinking flag. Keep the pool,
    # scheduler and usage counter shared, but override policy for this call only.
    client = copy(shared)
    client.reasoning = {"mode": "disabled"}
    if (getattr(client, "api_format", "chat") == "chat"
            and "qwen4" in str(getattr(client, "model", "")).lower()
            and urlsplit(str(getattr(client, "base_url", ""))).hostname in {"localhost", "127.0.0.1", "::1"}):
        # Local Strata may have no capability declaration in older bindings.
        client.model_info = {**getattr(client, "model_info", {}), "reasoning_format": "llama_cpp_qwen"}
    return client


def ask_recitation_question(runtime, *, key: str, messages: list[dict]) -> str:
    director = runtime.recipe.get("node_models", {}).get("director", {})
    role = "question" if director.get("question") else "generation"
    binding = director.get(role, {})
    call_key = ["call", ["recitation_question_v2", key, role, digest(binding), digest(messages)]]
    journal = None

    def receive(event):
        runtime.check_cancel()
        if event.get("type") == "queued":
            runtime.event("model_queued", role=role, **{name: event[name] for name in
                ("position", "active", "queued", "cooldown_seconds") if name in event})
        journal(event)

    def invoke():
        nonlocal journal
        shared = runtime.client(role, stage="director")
        with runtime._client_locks[id(shared)]:
            runtime.check_cancel()
            client = _question_client(shared)
            before = dict(getattr(client, "usage", {}))
            journal = StreamJournal(runtime.path, stage=runtime.stage, unit=key[:16], role="question",
                run_attempt=runtime.state.get("attempt", 0), checkpoint=digest(call_key))
            runtime.event("model_started", role=role)
            try:
                return client.chat(messages, max_tokens=binding.get("max_output_tokens"),
                    thinking=False, allow_reasoning_fallback=False, retries=1, on_stream=receive)
            finally:
                after = getattr(client, "usage", {})
                with runtime._lock:
                    usage = runtime.state.setdefault("usage", {}).setdefault(role, {})
                    for metric in ("calls", "prompt_tokens", "completion_tokens"):
                        usage[metric] = usage.get(metric, 0) + max(0, after.get(metric, 0) - before.get(metric, 0))
                runtime.event("model_finished", role=role)

    committed = False
    try:
        text = runtime.checkpoint(call_key, invoke)
        committed = True
        return text
    finally:
        if journal is not None:
            with suppress(OSError, ValueError):
                journal.completed() if committed else journal.interrupted()
