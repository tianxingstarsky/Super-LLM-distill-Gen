"""Multi-file autonomous repair. The author only sees the baseline repository and public tests."""

import json

from jsonschema import Draft202012Validator
from ..domain.cli_repository import repository_verdict, suite_evidence
from ..domain.dialogue import dialogue_digest


class RepairRepository:
    def __init__(
        self,
        draft,
        *,
        dialogue,
        system,
        tools,
        public,
        checkpoint,
        progress,
        experiment=None,
        reserve_delivery=False,
    ):
        self.draft = draft
        self.dialogue, self.system, self.tools = dialogue, system, tools
        self.public, self.checkpoint, self.progress = public, checkpoint, progress
        self.schemas = {
            t["function"]["name"]: Draft202012Validator(t["function"]["parameters"]) for t in tools
        }
        self.tested = None
        self.answer = None
        self.runs = {}
        self.experiment = experiment
        self.examples = set()
        self.reserve_delivery = reserve_delivery

    def _apply(self, name, args):
        if name == "search":
            return self.draft.search(**args, patterns=self.experiment is not None)
        if name == "experiment" and self.experiment:
            return self._experiment(args["code"])
        if name in {"read", "edit"}:
            return getattr(self.draft, name)(**args)
        if name == "diff":
            patch = self.draft.diff()
            return {"patch": patch[:32000], "truncated": len(patch) > 32000}
        if name == "test":
            return self._regression()
        if name == "finish":
            if not self.draft.changes or self.tested != self.draft.digest or not args["answer"].strip():
                return {"error": "Submit a nonempty change, test its current version and provide a summary."}
            if self.runs[self.tested]["exit_code"] != 0:
                return {
                    "error": "Public checks failed. Investigate the failure and test the corrected version."
                }
            self.answer = args["answer"]
            return {"submitted": True}
        raise ValueError("unknown_action")

    def _regression(self):
        digest = self.draft.digest
        if digest not in self.runs:
            if len(self.runs) >= 16:
                return {"error": "No more test runs available. Retain the patch for inspection."}
            self.runs[digest] = self.checkpoint(
                "public-" + digest, digest, lambda: self.public(self.draft.changes)
            )
        self.tested = digest
        return {k: self.runs[digest][k] for k in ("exit_code", "stdout", "stderr", "truncated")}

    def _experiment(self, code):
        if not code.strip() or len(code) > 32000 or "\0" in code:
            return {"error": "Invalid Python example."}
        key = dialogue_digest([self.draft.digest, code])
        if len(self.examples) >= 8 and key not in self.examples:
            return {"error": "The example allowance is exhausted. Public tests remain available."}
        self.examples.add(key)
        result = self.checkpoint("example-" + key, key, lambda: self.experiment(self.draft.changes, code))
        return {k: result[k] for k in ("exit_code", "stdout", "stderr", "truncated")}

    def _dispatch(self, function):
        name = function.get("name")
        try:
            args = json.loads(function.get("arguments", ""))
            if name not in self.schemas or not self.schemas[name].is_valid(args):
                return {"error": "Invalid arguments; consult the tool schema."}
        except (ValueError, TypeError, RecursionError):
            return {"error": "Invalid tool arguments. Try a smaller operation."}
        try:
            return self._apply(name, args)
        except ValueError as error:
            if name in {"test", "experiment"}:
                raise
            return {"error": str(error)[:250]}

    def _tool_set(self, remaining):
        if (
            self.reserve_delivery
            and remaining == 1
            and self.draft.changes
            and self.tested == self.draft.digest
            and self.runs[self.tested]["exit_code"] == 0
        ):
            return [t for t in self.tools if t["function"]["name"] == "finish"]
        return self.tools

    def _observe(self, index, remaining, calls, call):
        function = call["function"]
        if self.answer or (len(calls) > 1 and function.get("name") == "finish"):
            result = {"error": "Use finish alone after seeing test output."}
        else:
            result = self._dispatch(function)
        if self.experiment:
            result["remaining_calls"] = remaining
        if (
            self.reserve_delivery
            and remaining == 1
            and call is calls[-1]
            and self.draft.changes
            and self.tested != self.draft.digest
        ):
            result["workspace_regression"] = self._regression()
        self.progress(index, function, result, self.draft)
        return result

    def run(self, problem, max_calls):
        if type(max_calls) is not int or not 1 <= max_calls <= 256:
            raise ValueError("invalid_repository_call_limit")
        messages = [dict(role="system", content=self.system), dict(role="user", content=problem)]
        ids = set()
        for index in range(1, max_calls + 1):
            available = self._tool_set(max_calls - index + 1)
            choice = self.dialogue.submit(index, "assistant", messages, available, tool_choice="required")
            message = choice["message"]
            calls = message.get("tool_calls")
            if (
                choice.get("finish_reason") not in {"tool_calls", "stop"}
                or message["role"] != "assistant"
                or not calls
                or len(calls) > 64
            ):
                break
            messages.append(message)
            for call in calls:
                identifier, function = call["id"], call["function"]
                if not identifier or identifier in ids:
                    raise ValueError("invalid_repository_tool_id")
                ids.add(identifier)
                if available is not self.tools and function.get("name") != "finish":
                    raise ValueError("unavailable_delivery_tool")
                result = self._observe(index, max_calls - index, calls, call)
                messages.append(
                    dict(role="tool", tool_call_id=identifier, content=json.dumps(result, ensure_ascii=False))
                )
            if self.answer:
                break
        return {
            "answer": self.answer,
            "calls": index,
            "edits": self.draft.changes,
            "tests": len(self.runs),
            "tested_latest": self.tested == self.draft.digest,
            "patch": self.draft.diff(),
        }


def evaluate_repository(pack, job, author):
    """Reproduce the defect first. Reveal only ordinary regression output during repair."""

    def assess(suite, changes, key):
        run = job.checkpoint(key, [pack.digest, suite, changes], lambda: pack.check(suite, changes))
        return suite_evidence(pack.runner, run)

    baseline = {suite: assess(suite, {}, "baseline-" + suite) for suite in pack.targets}
    status = repository_verdict(baseline, {}, False)
    candidate = {}
    activity = {}
    if status == "incomplete":
        submission = author()
        activity = submission.get("activity", {})
        changes = submission["edits"]
        if changes:
            for suite in pack.targets:
                candidate[suite] = assess(suite, changes, "candidate-" + suite)
        status = repository_verdict(
            baseline, candidate, bool(submission["answer"] and submission["tested_latest"])
        )
    pack.confirm()
    usage = job.usage()
    if usage["unconfirmed"]:
        status = "unconfirmed"
    return dict(status=status, baseline=baseline, candidate=candidate, usage=usage, activity=activity)
