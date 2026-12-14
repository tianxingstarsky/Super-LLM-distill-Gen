"""Code-free descriptions of observed repair operations for same-task comparison."""

import ast
from collections import Counter
import json
from textwrap import dedent

from lib.prompts.cli_repository import LESSON_QUERY
from .dialogue import dialogue_digest


def _syntax(fragment):
    """Only Python grammar names can leave this boundary, never literals or identifiers."""
    try:
        tree = ast.parse(dedent(fragment))
    except (SyntaxError, ValueError, RecursionError):
        return None  # A literal replacement may cross a statement boundary.
    return Counter(
        type(node).__name__ for node in ast.walk(tree)
        if isinstance(node, (ast.stmt, ast.expr, ast.operator, ast.cmpop, ast.boolop, ast.unaryop))
        and not isinstance(node, (ast.Name, ast.Expr, ast.Constant))
    )


def describe_operation(item, args, observed):
    name = item["action"]
    if name in {"read", "edit"} and args.get("path"):
        item["file"] = dialogue_digest(args["path"])[:8]
    if observed.get("error"):
        if observed["error"] in ("not_applied", "expected_one_exact_match", "read_only_path"):
            item["rejected"] = observed["error"]
        return
    if name == "search":
        item.update(scoped=bool(args["path_filter"]), matches=len(observed["matches"]))
    elif name == "read":
        item.update(lines=len(observed["lines"].splitlines()))
    elif name == "edit":
        before, after = args["before"], args["after"]
        item["lines"] = [len(before.splitlines()), len(after.splitlines())]
        old, new = _syntax(before), _syntax(after)
        if old is not None and new is not None:
            item.update(added=sorted(new - old), removed=sorted(old - new))
        if observed.get("revisited"):
            item["revisited"] = True
    elif name == "experiment":
        item["probe"] = dialogue_digest(args["code"])[:8]
        item["syntax"] = sorted(_syntax(args["code"]) or ())
        item["retained"] = observed.get("retained") is True
    elif name == "retire":
        item["retired"] = int(observed["retired"])
    if "check" in observed:
        item["check"] = int(observed["check"])


def _revision_notes(turns):
    """Link corrections to earlier public evidence without attributing motives to the author."""
    probes, verified = {}, set()
    for turn in turns:
        notes = [f"Start at revision {turn[0]['from_revision']}."]
        for item in turn:
            if item.get("error") or item.get("submitted"):
                continue
            if item.get("public") == "passed" or item.get("automatic_public") == "passed":
                verified.add(item["revision"])
            if item["action"] == "experiment" and "exit_code" in item:
                if "check" in item:
                    probes[item["check"]] = item["exit_code"]
                if item["revision"] in verified and item["exit_code"] == 1:
                    notes.append("A local probe failed despite a public pass. Its expectation is unverified.")
            elif item["action"] == "retire" and probes.get(item["retired"]) == 1:
                notes.append("A previously failing check was withdrawn. Withdrawal alone does not resolve it.")
            elif item["action"] == "restore" and item["revision"] in verified:
                notes.append("Returned to a previously tested revision.")
            if "automatic_restore" in item:
                notes.append("The workspace restored an earlier revision automatically.")
        yield " ".join(notes)


def repository_episode(issue, manifest, summary, attempt):
    turns = attempt["actions"]
    first_edit = next((i for i, turn in enumerate(turns, 1)
                       if any(call["action"] == "edit" for call in turn)), None)
    feedback = ", ".join(
        f"{group} {summary['baseline'][group]['failures']} -> {counts['failures']} of {counts['total']}"
        for group, counts in summary["candidate"].items()
    )
    return dict(
        id=dialogue_digest(attempt["receipts"]), task_sha256=issue,
        manifest_sha256=dialogue_digest(manifest), agent_episode_projection_version=2,
        query=json.dumps([{"role": "user", "content": LESSON_QUERY}], ensure_ascii=False),
        status="success" if summary["status"] == "checks_passed" else "fail",
        assessment_source=dict(kind="repository_test_receipts", independently_verified=True,
                               scope="submitted_revision",
                               revision_zero="inherited_draft" if manifest.get("exploration", {}).get("parent")
                               else "original_checkout"),
        feedback=f"Test failures, baseline -> submitted revision: {feedback}. "
                 "An experiment exit code describes a local probe only. Final checks do not isolate individual edits.",
        activity=dict(turns=len(turns), first_edit=first_edit, tested_latest=attempt["tested_latest"],
                      submitted=attempt["submitted"]),
        think_list=list(_revision_notes(turns)),
        action_list=[json.dumps(turn, separators=(",", ":")) for turn in turns],
    )
