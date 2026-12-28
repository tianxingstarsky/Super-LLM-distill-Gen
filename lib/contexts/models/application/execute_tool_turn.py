"""Admit a function-calling decision without executing any returned tool."""
from __future__ import annotations
from .retry_port import RetryDirective, RetryPort
from contextlib import ExitStack
from .request_ports import ToolRequestPort
from ..domain.request_errors import BudgetExceeded, ModelQueueTimeout, ModelRequestError, ModelStreamError


class ExecuteToolTurn:
    def __init__(self, port: ToolRequestPort, *, retry: RetryPort):
        self.port = port
        self.retry = retry

    def execute(self, messages, tools, *, max_tokens=1024, temperature=0.7, retries=3,
                  response_details=None, on_stream=None, tool_choice="auto", recover_arguments=False,
                  strict=False, repetition_penalty=None, penalty_last_n=None):
        """Return a complete assistant/tool decision; never execute a function.

        Each channel is emitted once, either as native stream deltas or after
        collection. Only complete decisions are returned to the caller.
        """
        port = self.port
        if response_details is not None:
            response_details.clear()
        reservation_usd = port.prepare_request(messages, tools, max_tokens=max_tokens,
            temperature=temperature, retries=retries, tool_choice=tool_choice,
            **({"repetition_penalty": repetition_penalty, "penalty_last_n": penalty_last_n}
               if repetition_penalty is not None or penalty_last_n is not None else {}),
            **({"strict": True} if strict else {"stream_requested": True} if on_stream is not None else {}))
        callback_error = cancel_error = None

        def check_cancel():
            nonlocal cancel_error
            if port.cancel_check:
                try:
                    port.cancel_check()
                except BaseException as error:
                    cancel_error = error
                    raise

        def notify(event):
            nonlocal callback_error
            if on_stream:
                try:
                    on_stream(event)
                except BaseException as error:
                    callback_error = error
                    raise

        failure = {"kind": "invalid", "code": "model_output_invalid"}
        def attempt_request(attempt):
            nonlocal failure
            reservations, admission = [], ExitStack()
            request_started = definite_rejection = False
            delay = None
            try:
                check_cancel()
                admission.enter_context(port.admit(check_cancel,
                    (lambda info: notify({"type": "queued", **info})) if on_stream else None))
                check_cancel()
                for guard in port.budget_guards():
                    if reservation_usd:
                        reservations.append((guard, guard.reserve(reservation_usd)))
                    else:
                        guard.check()
                notify({"type": "start", "api_format": port.api_format})
                request_started = True
                if strict or getattr(port, "streaming", False):
                    response = port.request(on_stream=notify, check_cancel=check_cancel)
                else:
                    response = port.request()
                # A provider may have explicitly declined streaming before
                # generation. Follow the transport actually used for this turn.
                streamed = strict or getattr(port, "streaming", False)
                delivery = "stream" if streamed else "complete_response"
                prompt, output = port.response_usage(response)
                port.account_usage(prompt, output, reservations, reservation_usd)
                # Bill completed provider responses before validating their content.
                try:
                    result = port.complete_response(response, tool_choice=tool_choice,
                        **({"recover_arguments": True} if recover_arguments else {}))
                except ValueError as error:
                    if not streamed and not isinstance(error, ModelStreamError):
                        raise
                    # Preserve diagnostics before propagating terminal failure.
                    # Partial tools are never returned or executed. No completed
                    # event is emitted and this exception is not retried.
                    partial = port.response_details(response)
                    if response_details is not None:
                        response_details["incomplete_response"] = {"status": "incomplete", "details": partial}
                    reasoning = "".join(partial.get(key, "") for key in ("reasoning_content", "reasoning_summary"))
                    if reasoning and not streamed:
                        notify({"type": "delta", "channel": "reasoning", "text": reasoning,
                                "delivery": "complete_response", "incomplete": True})
                    notify({"type": "response_incomplete", "delivery": delivery})
                    raise
                check_cancel()
                details = port.response_details(response)
                reasoning = "".join(details.get(key, "") for key in ("reasoning_content", "reasoning_summary"))
                for channel, text in (() if streamed else (("reasoning", reasoning), ("text", result["content"]))):
                    if text:
                        notify({"type": "delta", "channel": channel, "text": text,
                                "delivery": "complete_response"})
                notify({"type": "response_completed", "prompt_tokens": prompt, "completion_tokens": output,
                        "content": result["content"], "tool_calls": len(result["tool_calls"]),
                        "delivery": delivery})
                port.commit_details(response_details, details)
                return result
            except BudgetExceeded:
                raise
            except ValueError as error:
                definite_rejection = getattr(error, "definite_rejection", False)
                raise
            except Exception as error:
                if error is callback_error or error is cancel_error:
                    raise
                if isinstance(error, ModelQueueTimeout):
                    raise ModelRequestError(error.code, error.kind, attempt) from None
                definite_rejection = port.rejected_before_generation(error)
                failure = port.classify_error(error)
                if failure["kind"] == "transient":
                    delay = port.retry_delay(error, attempt)
                    if failure["code"] in {"service_rate_limited", "service_unavailable"}:
                        port.defer(delay)
            finally:
                try:
                    if reservations:
                        port.settle_all(reservations,
                            reservation_usd if request_started and not definite_rejection else 0.0)
                finally:
                    admission.close()
            return RetryDirective(ModelRequestError(failure["code"], failure["kind"], attempt + 1),
                retryable=failure["kind"] == "transient",
                delay=0.0 if failure["code"] in {"service_rate_limited", "service_unavailable"} else (delay or 0.0))

        return self.retry.run(attempt_request, attempts=retries,
                              wait=lambda delay: port.wait_retry(delay, check_cancel) if delay else None)
