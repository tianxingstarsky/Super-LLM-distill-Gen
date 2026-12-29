"""Use the review node's own model queue, progress stream and usage ledger."""
from contextlib import contextmanager
import re

from lib.contexts.models.contracts import resolve_provider_reasoning
from lib.infrastructure.workflow_stream_journal import StreamJournal
from lib.model_request_reliability import SERVICE_COOLDOWNS
from ..domain.candidate_content import candidate_digest


class _ReviewMonitor:
    """One fresh app-server thread. Its total counters include earlier tool turns."""

    def __init__(self, runtime, role, client, key):
        binding = runtime.recipe.get("node_models", {}).get("review", {}).get(role, {})
        self.runtime, self.role = runtime, role
        self.model, self.base_url = client.model, client.base_url
        self.context_window = getattr(client, "context_window_tokens", None) or binding.get("context_window_tokens")
        self.max_output_tokens = binding.get("max_output_tokens")
        choice = resolve_provider_reasoning(getattr(client, "reasoning", None) or binding.get("reasoning"))
        if "budget_tokens" in choice:
            raise ValueError("model_reasoning_budget_unsupported")
        self.effort = "none" if choice["mode"] == "disabled" else choice.get("effort")
        if self.effort == "max":
            self.effort = "xhigh"
        self.checkpoint = {"stage": runtime.stage, "sha256": candidate_digest(key)}
        self.journal = StreamJournal(runtime.path, stage=runtime.stage, unit=self.checkpoint["sha256"][:16],
                                     role=role, run_attempt=runtime.state.get("attempt", 0),
                                     checkpoint=self.checkpoint["sha256"])
        self.usage = {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0}
        self.tools = 0
        self.status = None
        self.started = False

    def _tokens(self, params):
        report = params.get("tokenUsage")
        total = report.get("total") if isinstance(report, dict) else None
        if not isinstance(total, dict):
            return
        # Cached inputs and reasoning outputs are subsets of the respective totals.
        prompt, output = total.get("inputTokens"), total.get("outputTokens")
        if type(prompt) is not int or type(output) is not int:
            return
        previous = self.usage
        if prompt < previous["prompt_tokens"] or output < previous["completion_tokens"]:
            return
        if prompt > previous["prompt_tokens"] or output > previous["completion_tokens"]:
            self.usage = {"calls": previous["calls"] + 1, "prompt_tokens": prompt, "completion_tokens": output}

    def event(self, method, params):
        if method == "thread/tokenUsage/updated":
            # A submit tool may interrupt the turn before a final message arrives.
            self._tokens(params)
        self.runtime.check_cancel()
        if method in ("item/agentMessage/delta", "item/reasoning/summaryTextDelta", "item/reasoning/textDelta"):
            self.started = True
            delta = params.get("delta")
            if isinstance(delta, str) and delta:
                channel = "text" if method == "item/agentMessage/delta" else "reasoning"
                self.journal({"type": "delta", "channel": channel, "text": delta})
        elif method == "item/tool/call":
            self.started = True
            self.tools += 1
            name = params.get("tool")
            if isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,80}", name):
                self.runtime.event("model_tool_call", role=self.role, tool=name)
        elif method == "turn/started":
            self.started = True
        elif method == "turn/completed":
            self.started = True
            status = params.get("turn", {}).get("status")
            if status in ("completed", "interrupted", "failed"):
                self.status = status
            self.journal({"type": "response_completed"})

    def details(self):
        usage = dict(self.usage)
        # Preserve a started request on cancellation without estimating its tokens.
        if self.started and not usage["calls"]:
            usage["calls"] = 1
        return {"api_format": "responses", "transport": "codex_app_server", "usage": usage,
                "tool_calls": self.tools, "turn_status": self.status, "checkpoint": dict(self.checkpoint)}


@contextmanager
def _admit(runtime, role, client):
    def queued(info):
        runtime.event("model_queued", role=role, **{k: info[k] for k in
                      ("position", "active", "queued", "cooldown_seconds") if k in info})

    scheduler = getattr(client, "scheduler", None)
    if scheduler is not None:
        with scheduler.acquire(cancel_check=runtime.check_cancel, on_wait=queued):
            yield
    else:
        if identity := getattr(client, "_service_identity", None):
            SERVICE_COOLDOWNS.wait(identity, cancel_check=runtime.check_cancel)
        yield


@contextmanager
def monitor_codex_review(runtime, role, key):
    """Hold admission across the whole tool loop, including an intentional submit interrupt."""
    runtime.check_cancel()
    client = runtime.client(role, stage="review")
    with runtime._client_locks[id(client)]:
        runtime.check_cancel()
        monitor = _ReviewMonitor(runtime, role, client, key)
        runtime.event("model_started", role=role)
        succeeded = False
        try:
            with _admit(runtime, role, client):
                runtime.check_cancel()
                monitor.journal({"type": "start"})
                yield monitor
            succeeded = monitor.status != "failed"
        finally:
            try:
                monitor.journal.completed() if succeeded else monitor.journal.interrupted()
            except (OSError, ValueError):
                pass  # A preview failure must not replay an already submitted review.
            with runtime._lock:
                usage = runtime.state.setdefault("usage", {}).setdefault(role, {})
                for metric, value in monitor.details()["usage"].items():
                    usage[metric] = usage.get(metric, 0) + value
                    if hasattr(client, "usage"):
                        client.usage[metric] = client.usage.get(metric, 0) + value
            runtime.event("model_finished", role=role)
