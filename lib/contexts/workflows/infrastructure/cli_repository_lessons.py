"""Read the action chronology from local receipts without copying code or evaluation cases."""

import json
from pathlib import Path
from types import SimpleNamespace

from ..domain.cli_repository import suite_evidence
from ..domain.dialogue import dialogue_digest
from .cli_production_jobs import JobFiles
from .tutor_dialogue_records import RecordedDialogue

_ACTIONS = frozenset({"read", "search", "edit", "test", "diff", "history", "experiment",
                      "restore", "retire", "finish"})


def verified_previous_failure(folder):
    """Authenticate the pack and edits against every saved test receipt without running the project."""
    root = Path(folder)
    summary = json.loads((root / "summary.json").read_bytes())
    submission = json.loads((root / "submission.json").read_bytes())
    manifest = json.loads((root / "inputs.json").read_bytes())["output"]
    job = JobFiles(root)

    def missing():
        raise ValueError("repository_lesson_missing_checkpoint")

    job.checkpoint("inputs", manifest, missing)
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
            run = job.checkpoint(phase + "-" + group, [manifest["pack"], group, changes], missing)
            runners = {runner for runner in runners if suite_evidence(runner, run) == counts}
    if len(runners) != 1:
        raise ValueError("repository_lesson_unverified_checks")
    return summary


def repository_actions(directory, *, expected_issue=None):
    """Verify the recorded chain offline. Expose only tool names and execution outcomes."""
    root = Path(directory)
    requests = root / "author" / "requests"
    delivery = json.loads((root / "submission.json").read_bytes())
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
    for index, path in enumerate(replay.previous, 1):
        body = json.loads(path.read_bytes())["request"]
        messages = body["messages"]
        choice = replay.submit(index, "assistant", messages, body["tools"], tool_choice="required")
        for message in reversed(messages):
            if message.get("role") != "tool":
                break
            if target := pending.pop(message["tool_call_id"], None):
                observed = json.loads(message["content"])
                if observed.get("error"):
                    target["error"] = True
                if "exit_code" in observed:
                    target["exit_code"] = int(observed["exit_code"])
                if "edited" in observed:
                    target["applied"] = True
        if pending:
            raise ValueError("repository_lesson_incomplete_turn")
        actions = []
        for call in choice["message"].get("tool_calls") or []:
            name = call["function"]["name"]
            if name not in _ACTIONS:
                name = "unknown"
            item = {"action": name}
            actions.append(item)
            pending[call["id"]] = item
        turns.append(actions)
    if delivery["answer"]:
        calls = choice["message"].get("tool_calls", [])
        if (len(calls) != 1 or calls[0]["function"]["name"] != "finish"
                or json.loads(calls[0]["function"]["arguments"]).get("answer") != delivery["answer"]):
            raise ValueError("repository_lesson_delivery_mismatch")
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
