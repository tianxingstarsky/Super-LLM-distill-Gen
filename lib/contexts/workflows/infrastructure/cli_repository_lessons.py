"""Read the action chronology from local receipts without copying code or evaluation cases."""

import json
from pathlib import Path
import re
from types import SimpleNamespace

from lib.prompts.cli_repository import repository_demonstrations
from ..domain.cli_repository import suite_evidence
from ..domain.dialogue import dialogue_digest
from ..domain.repository_evolution import comparable_repository_control, repository_failure
from ..domain.repository_trajectory import describe_operation, repository_episode
from .cli_production_jobs import JobFiles
from .tutor_dialogue_records import RecordedDialogue

_ACTIONS = frozenset({"read", "search", "edit", "test", "diff", "history", "experiment",
                      "restore", "retire", "finish"})


def verified_previous_failure(folder):
    """Authenticate the pack and edits against every saved test receipt without running the project."""
    return _verified_run(Path(folder))[0]


def _missing():
    raise ValueError("repository_lesson_missing_checkpoint")


def _verified_run(root):
    summary = json.loads((root / "summary.json").read_bytes())
    submission = json.loads((root / "submission.json").read_bytes())
    manifest = json.loads((root / "inputs.json").read_bytes())["output"]
    job = JobFiles(root)

    job.checkpoint("inputs", manifest, _missing)
    edits = submission["edits"]
    if (
        submission["digest"] != dialogue_digest(edits)
        or summary["activity"] != submission["activity"]
        or summary["activity"]["protocol"] != manifest["protocol"]
        or summary.get("evidence") != submission.get("evidence")
    ):
        raise ValueError("repository_lesson_changed_submission")
    # Earlier manifests lacked a runner field. A single parser must explain every group.
    runners = {"pytest", "django"}
    for phase, changes in (("baseline", {}), ("candidate", edits)):
        groups = summary[phase]
        receipts = {file.stem.removeprefix(phase + "-") for file in root.glob(phase + "-*.json")}
        if receipts != groups.keys() or receipts - {"public", "holdout", "supplement", "additional"}:
            raise ValueError("repository_lesson_changed_groups")
        for group, counts in groups.items():
            run = job.checkpoint(phase + "-" + group, [manifest["pack"], group, changes], _missing)
            runners = {runner for runner in runners if suite_evidence(runner, run) == counts}
    if len(runners) != 1:
        raise ValueError("repository_lesson_unverified_checks")
    return summary, submission, manifest, runners.pop()


def repository_actions(directory, *, expected_issue=None):
    """Verify the recorded chain offline. Expose only tool names and execution outcomes."""
    root = Path(directory)
    delivery = json.loads((root / "submission.json").read_bytes())
    return _replay(root, delivery, expected_issue)


def _replay(root, delivery, expected_issue, *, trace=None):
    requests = root / "author" / "requests"
    if (type(delivery.get("tested_latest")) is not bool or type(delivery.get("calls")) is not int
            or not isinstance(delivery.get("edits"), dict)):
        raise ValueError("repository_lesson_invalid_submission")
    first = json.loads((requests / "01-assistant.json").read_bytes())["request"]
    issue = _issue_digest(first)
    if expected_issue is not None and issue != expected_issue:
        raise ValueError("repository_lesson_different_issues")
    shape = SimpleNamespace(model=first["model"], cap=first["max_tokens"])
    replay = RecordedDialogue(requests, shape, replay_only=True)
    if not replay.previous or len(replay.previous) != delivery["calls"]:
        raise ValueError("repository_lesson_missing_calls")
    turns = []
    pending = {}
    prefix = first["messages"]
    for index, path in enumerate(replay.previous, 1):
        body = json.loads(path.read_bytes())["request"]
        messages = body["messages"]
        choice = replay.submit(index, "assistant", messages, body["tools"], tool_choice="required")
        replies = messages[len(prefix):]
        if (messages[:len(prefix)] != prefix or any(m["role"] != "tool" for m in replies)
                or [m["tool_call_id"] for m in replies] != list(pending)):
            raise ValueError("repository_lesson_incomplete_turn")
        for message in replies:
            target, function = pending.pop(message["tool_call_id"])
            observed = json.loads(message["content"])
            if observed.get("error"):
                target["error"] = True
            if "exit_code" in observed:
                target["exit_code"] = int(observed["exit_code"])
            if "edited" in observed:
                target["applied"] = True
            if trace:
                trace.observe(target, function, observed)
        prefix = [*messages, choice["message"]]
        actions = []
        for call in choice["message"].get("tool_calls") or []:
            name = call["function"]["name"]
            if name not in _ACTIONS:
                name = "unknown"
            item = {"action": name}
            actions.append(item)
            if call["id"] in pending:
                raise ValueError("repository_lesson_duplicate_call")
            pending[call["id"]] = item, call["function"]
        turns.append(actions)
        if trace and delivery["answer"] and (not actions or choice["finish_reason"] not in ("stop", "tool_calls")):
            raise ValueError("repository_lesson_incomplete_turn")
    if trace:
        trace.dialogue = dialogue_digest(prefix[len(first["messages"]) - 1:])
    if delivery["answer"]:
        calls = choice["message"].get("tool_calls", [])
        if (len(calls) != 1 or calls[0]["function"]["name"] != "finish"
                or json.loads(calls[0]["function"]["arguments"]).get("answer") != delivery["answer"]):
            raise ValueError("repository_lesson_delivery_mismatch")
        if trace:
            trace.confirm(turns[-1][0])
    return {
        "receipts": replay.chain,
        "actions": turns,
        "submitted": bool(delivery["answer"]),
        "tested_latest": delivery["tested_latest"],
        "changed_files": len(delivery["edits"]),
    }


def _issue_digest(request):
    for message in reversed(request["messages"]):
        if message["role"] == "user":
            return dialogue_digest(message["content"])
    raise ValueError("repository_lesson_missing_issue")


def repository_attempts(directories):
    first = Path(directories[0]) / "author" / "requests" / "01-assistant.json"
    issue = _issue_digest(json.loads(first.read_bytes())["request"])
    attempts = [repository_actions(path, expected_issue=issue) for path in directories]
    if len({item["receipts"][0] for item in attempts}) != len(attempts):
        raise ValueError("repository_lesson_duplicate_attempt")
    return attempts


class _RevisionTrace:
    """Join author-visible observations to the local edit tree and executed checks."""

    def __init__(self, job, delivery, runner):
        self.job, self.delivery, self.runner = job, delivery, runner
        self.nodes = delivery["revisions"]
        self.current = 0
        self.passing = set()

    def _check(self, observed, *, code=None):
        digest = self.nodes[self.current]["digest"]
        if not re.fullmatch("[0-9a-f]{64}", digest):
            raise ValueError("repository_lesson_invalid_revision")
        key = digest if code is None else dialogue_digest([digest, code])
        name = "public-" if code is None else "example-"
        run = self.job.checkpoint(name + key, key, _missing)
        if any(run[k] != observed.get(k) for k in ("exit_code", "stdout", "stderr", "truncated")):
            raise ValueError("repository_lesson_changed_observation")
        if code is None:
            status = suite_evidence(self.runner, run)["status"]
            if status == "passed":
                self.passing.add(self.current)
            return status

    def observe(self, item, function, observed):
        try:
            args = json.loads(function["arguments"])
        except (ValueError, TypeError):
            args = {}
        if not isinstance(args, dict):
            args = {}
        previous, revision = self.current, observed.get("revision")
        if type(revision) is not int or not 0 <= revision < len(self.nodes):
            raise ValueError("repository_lesson_invalid_revision")
        node = self.nodes[revision]
        if "edited" in observed:
            if (item["action"] != "edit" or args["path"] != observed["edited"]
                    or not observed.get("revisited") and (node["parent"] != previous or node["edit"] != args)):
                raise ValueError("repository_lesson_changed_edit")
            # Different literal-only edits can have identical AST node counts.
            item["patch_id"] = dialogue_digest(node["digest"])[:8]
        elif "restored" in observed:
            if item["action"] != "restore" or args["revision"] != revision or observed["restored"] != revision:
                raise ValueError("repository_lesson_changed_restore")
        elif previous != revision:
            raise ValueError("repository_lesson_invalid_revision")
        self.current = revision
        item.update(from_revision=previous, revision=revision)
        describe_operation(item, args, observed)
        if not observed.get("error"):
            if item["action"] == "experiment":
                self._check(observed, code=args["code"])
            elif item["action"] == "test":
                item["public"] = self._check(observed)
        if "workspace_regression" in observed:
            item["automatic_public"] = self._check(observed["workspace_regression"])
        if "recovery" in observed:
            self.current = observed["recovery"]["to_revision"]
            if self.current not in self.passing or observed["recovery"] != self.delivery.get("recovery"):
                raise ValueError("repository_lesson_changed_restore")
            item["automatic_restore"] = self.current

    def confirm(self, item):
        if (self.current not in self.passing or self.delivery["revision"] != self.current
                or self.nodes[self.current]["digest"] != self.delivery["digest"]):
            raise ValueError("repository_lesson_untested_delivery")
        # A test call can replay inherited assertions without an explicit experiment
        # call. Require their own receipts for the exact submitted revision.
        if "evidence" in self.delivery:
            checked = {}
            for check in self.delivery["retained_checks"]:
                key = dialogue_digest([self.delivery["digest"], check["code"]])
                replay = self.job.checkpoint("example-" + key, key, _missing)
                if replay["exit_code"] != 0 or check["status"] != "passed":
                    raise ValueError("repository_lesson_unverified_assertion")
                checked[str(check["check"])] = "passed"
            if checked != self.delivery["evidence"]["checks"]:
                raise ValueError("repository_lesson_changed_assertions")
        item.update(from_revision=self.current, submitted=True)


class _NoContrast(ValueError):
    """A genuine attempt may be ineligible or duplicate without being corrupted."""


def _verify_manifest(first, manifest, delivery, inherited):
    messages = first["messages"]
    examples = messages[1:-1]
    if manifest.get("exploration", {}).get("arm") == "refine":
        count = len(repository_demonstrations(manifest["lesson_items"]))
        examples, history = examples[:count], examples[count:]
        # The next request carries the previous turn's final tool replies. The parent's
        # last request receipt only extends through the corresponding assistant response.
        end = len(history)
        while end and history[end - 1]["role"] == "tool":
            end -= 1
        inherited.append((dialogue_digest(history[:end]), history,
                          delivery["revisions"][0]["digest"], manifest["exploration"]["parent"]))
    elif delivery["revisions"][0]["digest"] != dialogue_digest({}):
        raise ValueError("repository_lesson_unbound_draft")
    if (manifest["model"] != first["model"] or manifest["max_tokens"] != first["max_tokens"]
            or manifest["prompt"] != dialogue_digest([messages[0]["content"], first["tools"]])
            or manifest["demonstration_sha256"] != dialogue_digest(examples)):
        raise ValueError("repository_lesson_changed_manifest")


def repository_contrast_episodes(directories):
    """Require independently evaluated submissions of the same issue on the same checkout."""
    episodes, seen, first_receipts = [], set(), set()
    parents, inherited = {}, []
    issue = pack = baseline = None
    for directory in directories:
        root = Path(directory)
        summary, delivery, manifest, runner = _verified_run(root)
        first = json.loads((root / "author/requests/01-assistant.json").read_bytes())["request"]
        if issue is None:
            issue, pack, baseline = _issue_digest(first), manifest["pack"], summary["baseline"]
        if not pack or manifest["pack"] != pack or summary["baseline"] != baseline:
            raise ValueError("repository_lesson_different_baseline")
        _verify_manifest(first, manifest, delivery, inherited)
        job = JobFiles(root)
        if job.usage() != summary["usage"]:
            raise ValueError("repository_usage_changed")
        trace = _RevisionTrace(job, delivery, runner)
        attempt = _replay(root, delivery, issue, trace=trace)
        parents[trace.dialogue] = delivery
        if not delivery["answer"] or not delivery["tested_latest"] or not delivery["edits"]:
            continue
        if (summary["usage"]["calls"] != len(attempt["actions"]) or not summary["activity"]["submitted"]
                or not comparable_repository_control(summary) and not repository_failure(issue, summary, attempt)
                or any(group["total"] != baseline[key]["total"] for key, group in summary["candidate"].items())):
            continue
        signature = dialogue_digest(attempt["actions"])
        if signature in seen or attempt["receipts"][0] in first_receipts:
            continue
        seen.add(signature)
        first_receipts.add(attempt["receipts"][0])
        episodes.append(repository_episode(issue, manifest, summary, attempt))
    for key, history, initial, expected in inherited:
        parent = parents.get(key)
        if not parent or initial != parent["digest"] or expected != dialogue_digest(dict(
            dialogue=history, edits=parent["edits"], active_checks=[row["code"] for row in parent["retained_checks"]]
        )):
            raise ValueError("repository_lesson_unbound_draft")
    if len(episodes) < 2:
        raise _NoContrast("repository_lesson_alternatives_required")
    return episodes


def repository_contrast_observation(directories):
    """Queue only genuinely different measured trajectories. Corrupt receipts still fail closed."""
    try:
        episodes = repository_contrast_episodes(directories)
    except _NoContrast:
        return None
    return dict(issue=episodes[0]["task_sha256"], episodes=episodes)
