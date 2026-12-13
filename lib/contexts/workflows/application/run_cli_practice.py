"""Bounded CLI practice. Real model turns and deterministic backend checks stay distinct."""
from __future__ import annotations

import json


def _successful(record, count):
    return (record["exit_code"] == 0 and not record["truncated"] and not record["stderr"].strip()
            and record["stdout"].strip() == f"Tests: {count}, failures=0, errors=0")


def exercise_backend(sandbox):
    """Run positive and negative controls. No model or authored answer is involved."""
    test, inspect, patch, _ = sandbox.exercise["solution"]
    other = next(k for k in sandbox.actions if k.startswith("patch_") and k != patch)
    before = sandbox.run(test)
    source = sandbox.run(inspect)
    counter = sandbox.run(other)
    rejected = sandbox.verify()
    fix = sandbox.run(patch)
    after = sandbox.run(test)
    holdout = sandbox.verify()
    reviewed, reviewed_holdout = sandbox.check_reviewed_module()
    ok = (before["exit_code"] == 1 and "FAIL test_" in before["stdout"]
          and source["exit_code"] == 0 and sandbox.exercise["module"] in source["stdout"]
          and all(p["exit_code"] == 0 and p["before_sha256"] != p["after_sha256"] for p in (counter, fix))
          and rejected["exit_code"] == 1 and "Tests: 2, failures=" in rejected["stdout"]
          and _successful(after, 4) and _successful(holdout, 2)
          and _successful(reviewed, 4) and _successful(reviewed_holdout, 2))
    return {"mode": "backend_check", "environment": sandbox.environment, "checks_passed": ok,
            "reviewed_source_sha256": sandbox.digest,
            "events": [before, source, counter, rejected, fix, after, holdout, reviewed, reviewed_holdout]}


def _arguments(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate_arguments")
    return fields


def _perform(sandbox, function):
    try:
        args = json.loads(function["arguments"], object_pairs_hook=_arguments)
    except (ValueError, TypeError, KeyError, RecursionError):
        return {"exit_code": None, "error": "invalid_arguments"}
    if isinstance(args, dict):
        if (function.get("name") == "shell" and set(args) == {"command"}
                and isinstance(args["command"], str) and args["command"] in sandbox.actions):
            return sandbox.run(args["command"])
        if function.get("name") == "edit_code" and set(args) == {"source"}:
            try:
                return sandbox.replace_module(args["source"])
            except ValueError:
                return {"exit_code": None, "error": "invalid_or_disabled_module_edit"}
    return {"exit_code": None, "error": "unknown_action_or_arguments"}


def check_submission(box):
    """Run both checks again without exposing private test output to the author."""
    public = box.run("test")
    held = box.verify()
    return {"public": public, "holdout": held,
            "checks_passed": _successful(public, 4) and _successful(held, 2)}


class RunCliPractice:
    def __init__(self, sandbox, actor, *, inspect_style=None):
        self.sandbox, self.actor = sandbox, actor
        self.inspect_style = inspect_style

    def _tested_revision(self, observation):
        if not _successful(observation, 4):
            return None
        if "compare" in self.sandbox.actions:
            observation["comparison"] = self.sandbox.run("compare")
        if self.inspect_style:
            observation["style_advice"] = self.inspect_style(self.sandbox.source)
        return self.sandbox.digest

    def execute(self, name, max_calls=10, *, request=None):
        if not 1 <= max_calls <= 64:
            raise ValueError("cli_practice_call_limit")
        box = self.sandbox
        history = [{"role": "user", "content": box.exercise["task"] if request is None else request}]
        ids, costs, events = set(), [], []
        delivered, tested_revision = False, None
        for _ in range(max_calls):
            message, usage = self.actor.decide(history, box.actions)
            costs.append(usage)
            if not isinstance(message, dict) or message.get("role") != "assistant":
                raise ValueError("cli_invalid_assistant_message")
            history.append(message)
            calls = message.get("tool_calls") or []
            if not calls:
                delivered = bool((message.get("content") or "").strip())
                break
            for call in calls:
                identifier = call.get("id")
                if not isinstance(identifier, str) or not identifier or identifier in ids:
                    raise ValueError("cli_invalid_tool_call_id")
                ids.add(identifier)
                if len(calls) != 1:
                    observation = {"exit_code": None, "error": "No actions ran. Submit one operation at a time."}
                else:
                    observation = _perform(box, call.get("function") or {})
                if observation.get("command") == "test":
                    tested_revision = self._tested_revision(observation)
                events.append({"tool_call_id": identifier, "observation": observation})
                history.append({"role": "tool", "tool_call_id": identifier,
                                "content": json.dumps(observation, ensure_ascii=False)})
        # Verify with two new environments. The author never sees the private
        # checks. A post-hoc pass does not prove the author ran its own tests.
        summary = {"mode": "model_practice", "environment": box.environment,
                   **check_submission(box), "answered": delivered,
                   "tested_final_revision": tested_revision == box.digest,
                   "semantic_status": "not_assessed", "events": events,
                   "usage": costs,
                   "prompt_version": self.actor.version, "source_sha256": box.digest}
        trace = {"id": name, "kind": "conversation", "messages": history, "tools": self.actor.tools}
        return trace, summary
