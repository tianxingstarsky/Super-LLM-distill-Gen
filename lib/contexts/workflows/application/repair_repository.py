"""Multi-file autonomous repair. The author only sees the baseline repository and public tests."""

import json

from jsonschema import Draft202012Validator
from ..domain.agent_execution import trajectory_counts, valid_agent_call_limit
from ..domain.cli_repository import RepositoryHistory, repository_verdict, suite_evidence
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
        learning=False,
        recovery=False,
        runner="pytest",
        demonstrations=(),
        before_request=None,
        resume_draft=None,
        capture_draft=None,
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
        self.recovery = recovery
        self.before_request = before_request
        self.capture_draft = capture_draft
        self.trace = None
        self.previous_dialogue = ()
        if resume_draft:
            self.previous_dialogue = resume_draft["dialogue"]
            draft.changes = resume_draft["edits"].copy()
        self.restoration = None
        self.failed_examples = set()
        self.history = RepositoryHistory(draft, runner=runner if recovery else None) if learning else None
        if resume_draft:
            for code in resume_draft["active_checks"]:
                self.history.retain(code)
        self.demonstrations = demonstrations if learning else ()

    def _apply(self, name, args):
        if name == "search":
            return self.draft.search(**args, patterns=self.experiment is not None)
        if name == "experiment" and self.experiment:
            return self._experiment(**args)
        if self.history:
            if name == "history":
                return self.history.report(self.runs)
            if name == "retire":
                return self.history.retire(**args)
            if name in {"edit", "restore"}:
                if name == "restore":
                    self.history.restore(int(args["revision"]))
                    result = {"restored": self.history.current, "files_changed": len(self.draft.changes)}
                else:
                    result = self.history.edit(**args)
                digest = self.draft.digest
                self.tested = digest if digest in self.runs else None
                if self.tested:
                    result["public_exit_code"] = self.runs[digest]["exit_code"]
                if self.history.checks:
                    result["retained_checks"] = self._checks()
                return result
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
            if not self._public_passed():
                return {
                    "error": "Public checks failed. Investigate the failure and test the corrected version."
                    if not self.recovery
                    else "Public checks must pass with a complete test report."
                }
            if self.history and not self.history.checked(self.history.current):
                return {
                    "error": "Retained checks must pass on this revision. Run test or inspect history.",
                    "retained_checks": self._checks(),
                }
            self.answer = args["answer"]
            return {"submitted": True}
        raise ValueError("unknown_action")

    def _public_passed(self):
        if self.recovery:
            return self.history.public_status(self.runs, self.draft.digest) == "passed"
        return self.runs[self.tested]["exit_code"] == 0

    def _regression(self):
        digest = self.draft.digest
        if digest not in self.runs:
            if len(self.runs) >= 16:
                return {"error": "No more test runs available. Retain the patch for inspection."}
            self.runs[digest] = self.checkpoint(
                "public-" + digest, digest, lambda: self.public(self.draft.changes)
            )
        self.tested = digest
        result = {k: self.runs[digest][k] for k in ("exit_code", "stdout", "stderr", "truncated")}
        if self.history:
            for code in self.history.checks:
                self._experiment(code, replay=True)
            result["retained_checks"] = self._checks()
            if not self._public_passed() or not self.history.checked(self.history.current):
                result["last_passing_revision"] = self.history.last_passing_revision(self.runs)
        return result

    def _checks(self):
        checks = []
        for code, check in self.history.checks.items():
            status = self.history.status(self.history.current, code)
            row = dict(check=check["check"], status=status)
            run = self.history.observations.get((self.history.current, code))
            if run and status != "passed":
                row.update(exit_code=run["exit_code"], detail=(run["stderr"] or run["stdout"])[-1500:])
            checks.append(row)
        return checks

    def _experiment(self, code, retain=False, *, replay=False):
        if not code.strip() or len(code) > 32000 or "\0" in code:
            return {"error": "Invalid Python example."}
        if self.history and retain:
            problem = self.history.validate_check(code)
            if problem:
                if self.recovery:
                    return {"error": problem, "retained": False, "status": "not_run"}
                return {"error": problem}
        key = dialogue_digest([self.draft.digest, code])
        run = self.history and self.history.observations.get((self.history.current, code))
        if run is None:
            if not replay:
                if (
                    len(self.examples) >= 8
                    and key not in self.examples
                    and not (retain and self._repair_available())
                ):
                    return {"error": "The example allowance is exhausted. Public tests remain available."}
                self.examples.add(key)
            run = self.checkpoint("example-" + key, key, lambda: self.experiment(self.draft.changes, code))
            if self.history:
                self.history.observations[self.history.current, code] = run
        result = {k: run[k] for k in ("exit_code", "stdout", "stderr", "truncated")}
        if self.history and retain:
            result["retained"] = self.recovery or run["exit_code"] == 0 or code in self.history.checks
            if result["retained"]:
                result["check"] = self.history.retain(code)
            if self.recovery:
                result["status"] = self.history.status(self.history.current, code)
                if result["status"] != "passed":
                    self.failed_examples.add(self.history.current)
                    result["next"] = (
                        "Inspect the failure. Fix the code and test, or retire a mistaken script "
                        "with a reason before submitting its correction."
                    )
        return result

    def _repair_available(self):
        return self.recovery and len(self.examples) == 8 and self.history.current in self.failed_examples

    def _evidence(self):
        revision = self.history.current
        public = self.history.public_status(self.runs, self.draft.digest)
        checks = self.history.check_statuses(revision)
        failed = public == "failed" or "failed" in checks.values()
        return dict(
            revision=revision,
            public=public,
            checks=checks,
            remaining_experiments=max(0, 8 - len(self.examples)),
            remaining_tests=16 - len(self.runs),
            repair_available=self._repair_available(),
            restore_revision=self.history.last_passing_revision(self.runs) if failed else None,
        )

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
            and self._public_passed()
            and (not self.history or self.history.checked(self.history.current))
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
        if self.history:
            result["revision"] = self.history.current
        if (
            self.reserve_delivery
            and remaining == 1
            and call is calls[-1]
            and self.draft.changes
            and (self.tested != self.draft.digest or (self.history and self.history.missing_checks()))
        ):
            result["workspace_regression"] = self._regression()
        if self.recovery and call is calls[-1]:
            evidence = self._evidence()
            target = evidence["restore_revision"]
            if self.reserve_delivery and remaining == 1 and target is not None:
                self.restoration = dict(
                    from_revision=self.history.current,
                    to_revision=target,
                    public=evidence["public"],
                    checks=evidence["checks"],
                )
                self._apply("restore", {"revision": target})
                result["recovery"] = self.restoration
                evidence = self._evidence()
            result["evidence"] = evidence
        self.progress(index, function, result, self.draft)
        return result

    def run(self, problem, max_calls):
        if not valid_agent_call_limit(max_calls):
            raise ValueError("invalid_repository_call_limit")
        messages = [
            dict(role="system", content=self.system),
            *self.demonstrations,
            *self.previous_dialogue,
            dict(role="user", content=problem),
        ]
        current_start = len(messages) - 1
        ids = set()
        stop_reason = "call_limit"
        for index in range(1, max_calls + 1):
            if self.before_request:
                self.before_request(index)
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
                stop_reason = "invalid_response"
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
                stop_reason = "submitted"
                break
        # Keep this attempt's real tool traffic, including the finish receipt.
        # Earlier demonstrations, parent attempts and private checks are not new work.
        current = [messages[0], *messages[current_start:]]
        self.trace = dict(
            messages=current, tools=self.tools,
            execution=dict(**trajectory_counts(current), max_calls=max_calls, stop_reason=stop_reason),
        )
        if self.previous_dialogue:
            self.trace["inherited_dialogue_sha256"] = dialogue_digest(self.previous_dialogue)
        submission = {
            "answer": self.answer,
            "calls": index,
            "edits": self.draft.changes,
            "tests": len(self.runs),
            "tested_latest": self.tested == self.draft.digest,
            "patch": self.draft.diff(),
        }
        if self.history:
            submission.update(self.history.report(self.runs, audit=True))
        if self.recovery:
            submission["evidence"] = self._evidence()
            if self.restoration:
                submission["recovery"] = self.restoration
        if self.capture_draft:
            # This snapshot predates independent evaluation. No verdict or hidden test
            # output can enter the next author's conversation through this channel.
            self.capture_draft(
                dialogue=messages[1 + len(self.demonstrations):],
                edits=self.draft.changes.copy(),
                active_checks=list(self.history.checks),
            )
        return submission


def evaluate_repository(pack, job, author):
    """Reproduce the defect first. Reveal only ordinary regression output during repair."""

    def assess(suite, changes, key):
        run = job.checkpoint(key, [pack.digest, suite, changes], lambda: pack.check(suite, changes))
        return suite_evidence(pack.runner, run)

    baseline = {suite: assess(suite, {}, "baseline-" + suite) for suite in pack.targets}
    status = repository_verdict(baseline, {}, False)
    candidate = {}
    activity = {}
    submission = {}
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
    summary = dict(status=status, baseline=baseline, candidate=candidate, usage=usage, activity=activity)
    if "evidence" in submission:
        summary["evidence"] = submission["evidence"]
    return summary
