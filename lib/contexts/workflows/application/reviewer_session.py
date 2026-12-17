"""One reviewer's working context. Replaying its receipts rebuilds the same evidence and call budget."""
import json

from lib.prompts.workflow_tutor_evidence import PROBE_STEP, SESSION_GUIDANCE, probe_messages
from ..domain.tutor_calculation import calculate


class ReviewerSession:
    def __init__(self, question, draft, step_count, *, keep_history=True):
        self.question = question
        self.draft = draft
        self.step_count = step_count
        self.keep_history = keep_history
        self.checks = {}

    def start(self, messages, calculator, remaining):
        messages[0] = dict(messages[0], content=messages[0]["content"] + "\n\n" + SESSION_GUIDANCE)
        return self.available([calculator, PROBE_STEP], remaining)

    @staticmethod
    def available(tools, remaining):
        # Reserve a final reviewer response. A fresh reading also consumes one model call.
        return [t for t in tools if remaining >= (3 if t["function"]["name"] == "probe_step" else 2)]

    def _prefix(self, step):
        end = len(self.draft)
        if step + 1 < self.step_count:
            marker = f"\n\n[{step + 1}] "
            if self.draft.count(marker) != 1:
                raise ValueError("Ambiguous paragraph boundary")
            end = self.draft.index(marker)
        return self.draft[:end]

    def _request(self, request):
        function = request["function"]
        args = json.loads(function["arguments"])
        if isinstance(args, dict) and function["name"] == "calculate" and set(args) == {"expression"}:
            if isinstance(args["expression"], str):
                return {"expression": args["expression"].strip()}
        if isinstance(args, dict) and function["name"] == "probe_step" and set(args) == {"step", "doubt"}:
            step, doubt = args["step"], args["doubt"]
            if (type(step) is int and 0 <= step < self.step_count
                    and isinstance(doubt, str) and doubt.strip()):
                return {"step": step, "doubt": doubt.strip()}
        raise ValueError("Use a numeric expression or an existing step and a concrete doubt")

    def collect(self, port, requests, calls, limit):
        findings = []
        for request in requests:
            try:
                args = self._request(request)
                key = tuple(args.items())
                if key in self.checks:
                    findings.append(dict(self.checks[key], reused=True))
                    continue
                if "expression" in args:
                    observation = dict(args, value=calculate(args["expression"]))
                elif calls + 1 < limit:
                    prompt = probe_messages(self.question, self._prefix(args["step"]), **args)
                else:
                    findings.append(dict(args, error="No call available for another reading"))
                    continue
            except (TypeError, KeyError, ValueError, RecursionError) as exc:
                findings.append({"error": str(exc) or "Invalid evidence request"})
                continue
            if "step" in args:
                # A transport or receipt failure must stop this turn for resumption.
                calls += 1
                choice = port.submit(calls, "step_reader", prompt, [])
                observation = self._reading(choice, args, calls)
            self.checks[key] = observation
            findings.append(observation)
        return calls, findings

    @staticmethod
    def _reading(choice, args, calls):
        message = choice.get("message")
        reading = message.get("content") if isinstance(message, dict) else None
        if (choice.get("finish_reason") != "stop" or not isinstance(reading, str) or not reading.strip()
                or message.get("role") != "assistant" or message.get("tool_calls")):
            return dict(args, evidence_call=calls, error="No complete independent reading")
        return dict(args, evidence_call=calls, independent_reading=reading)

    @staticmethod
    def compact(messages):
        """Reproduce the historical projection only when resuming an old manifest."""
        history = [i for i, m in enumerate(messages) if m.get("tool_calls")]
        if len(history) < 2 or sum(len(m.get("reasoning_content") or "") for m in messages) < 48_000:
            return
        for i in history[:-1]:
            messages[i] = {key: value for key, value in messages[i].items() if key != "reasoning_content"}
