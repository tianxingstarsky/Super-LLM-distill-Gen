"""Evidence for learning from repository attempts and comparing isolated lesson editions."""

from lib.prompts.cli_repository import LEARNING_VERSION

from .cli_repository import repository_verdict
from .dialogue import dialogue_digest


def _confirmed(group):
    total, failures = group.get("total"), group.get("failures")
    return (
        type(total) is int
        and type(failures) is int
        and 0 <= failures <= total
        and total > 0
        and group.get("status") == ("failed" if failures else "passed")
    )


def _assessment(summary, *, learning=False):
    """The first failing suite in the verdict can hide missing evidence in later suites."""
    usage = summary.get("usage", {})
    if usage.get("unconfirmed") != 0 or not usage.get("calls"):
        return None
    baseline, current = summary.get("baseline", {}), summary.get("candidate", {})
    if not {"public", "holdout"} <= baseline.keys() or not all(
        map(_confirmed, baseline.values())
    ):
        return None
    submitted = summary.get("activity", {}).get("submitted")
    if (
        type(submitted) is not bool
        or repository_verdict(baseline, {}, False) != "incomplete"
    ):
        return None
    if current or submitted:
        if current.keys() != baseline.keys() or not all(
            map(_confirmed, current.values())
        ):
            return None
        if any(
            group["total"] > baseline[key]["total"] for key, group in current.items()
        ):
            return None
    if summary.get("status") != repository_verdict(baseline, current, submitted):
        return None
    if summary["activity"].get("protocol") == LEARNING_VERSION:
        # Earlier runs did not record the active self-checks. Only learn a measured failure.
        if (
            not learning
            or not submitted
            or not any(
                group["failures"] for key, group in current.items() if key != "public"
            )
        ):
            return None
    else:
        evidence = summary.get("evidence", {})
        if "checks" not in evidence or evidence.get("public") not in (
            "passed",
            "failed",
            "untested",
        ):
            return None
        checks = evidence["checks"].values()
        if any(status not in ("passed", "failed") for status in checks):
            return None
        if submitted and (evidence["public"] != "passed" or "failed" in checks):
            return None
    return dict(
        submitted=submitted,
        missing_tests=sum(
            baseline[key]["total"] - group["total"] for key, group in current.items()
        ),
        failures={key: group["failures"] for key, group in current.items()},
    )


def repository_failure(issue, summary, attempt):
    """Join a replayed, code-free action projection with confirmed execution counts."""
    assessment = _assessment(summary, learning=True)
    if not issue or not assessment or summary["status"] == "checks_passed":
        return None
    if (
        attempt["submitted"] != assessment["submitted"]
        or (attempt["submitted"] and not attempt["tested_latest"])
        or bool(attempt["changed_files"]) != bool(summary["candidate"])
        or len(attempt["actions"]) != summary["usage"]["calls"]
    ):
        return None
    failures = assessment["failures"]
    return dict(
        issue=issue,
        attempt=attempt,
        counts=dict(
            submitted=assessment["submitted"],
            public_failures=failures.get("public"),
            independent_failures=sum(failures.values()) - failures["public"]
            if failures
            else None,
            missing_tests=assessment["missing_tests"] if failures else None,
        ),
    )


def comparable_repository_control(summary):
    assessment = _assessment(summary)
    return bool(
        assessment and assessment["failures"] and not assessment["missing_tests"]
    )


def exploration_arms(mode, summary):
    """Bound extra work. A technical failure cannot justify another model attempt."""
    assessment = _assessment(summary)
    if mode == "off" or not assessment or assessment["missing_tests"]:
        return ()
    edited = bool(summary["candidate"])
    if mode == "adaptive":
        if summary["status"] == "checks_passed":
            return ()
        return ("refine",) if edited else ("independent",)
    branches = []
    if mode in ("parallel", "both"):
        branches.append("independent")
    if edited and mode in ("sequential", "both"):
        branches.append("refine")
    return tuple(branches)


def select_repository_arm(attempts):
    """Prefer the incumbent. Never splice patches or accept a mere drop in failure count."""
    original = attempts["control"]
    for name, summary in attempts.items():
        if (
            summary["status"] == "checks_passed"
            and summary["baseline"] == original["baseline"]
            and comparable_repository_control(summary)
        ):
            return name
    return None


def compare_repository_trials(control, trial, *, source_issues):
    """Only a newly completed repair can win. A lost check in any group is a regression."""
    issue = control.get("issue")

    def inconclusive(reason):
        return dict(issue=issue, status="inconclusive", reason=reason)

    if not issue or issue != trial.get("issue") or issue in source_issues:
        return inconclusive("not_independent")
    left, right = control.get("manifest", {}), trial.get("manifest", {})
    required = {
        "pack",
        "protocol",
        "prompt",
        "model",
        "max_calls",
        "context_tokens",
        "max_tokens",
    }
    settings = {
        k: v
        for k, v in left.items()
        if k not in ("lesson_items", "demonstration_sha256")
    }
    if not required <= settings.keys() or settings != {
        k: v
        for k, v in right.items()
        if k not in ("lesson_items", "demonstration_sha256")
    }:
        return inconclusive("different_settings")
    if (
        "lesson_items" not in left
        or not right.get("lesson_items")
        or left["lesson_items"] == right["lesson_items"]
        or not left.get("demonstration_sha256")
        or not right.get("demonstration_sha256")
        or left["demonstration_sha256"] == right["demonstration_sha256"]
    ):
        return inconclusive("no_lesson_contrast")
    previous, current = control.get("summary", {}), trial.get("summary", {})
    if previous.get("baseline") != current.get("baseline"):
        return inconclusive("different_baseline")
    before, after = _assessment(previous), _assessment(current)
    if any(
        not row or not row["failures"] or row["missing_tests"]
        for row in (before, after)
    ):
        return inconclusive("incomplete_evidence")
    if before["submitted"] and not after["submitted"]:
        status, reason = "regressed", "lost_submission"
    elif any(after["failures"][k] > n for k, n in before["failures"].items()):
        status, reason = "regressed", "more_failures"
    elif current["status"] == "checks_passed" and previous["status"] != "checks_passed":
        status, reason = "improved", "newly_passed"
    else:
        status, reason = "unchanged", "no_new_pass"
    # Keep a decision tied to a single pair of editions and fixed author settings across tasks.
    pair = dialogue_digest(
        [{k: v for k, v in arm.items() if k != "pack"} for arm in (left, right)]
    )
    return dict(issue=issue, pair=pair, status=status, reason=reason)


def repository_evolution_decision(comparisons, *, minimum_trials):
    """Decide for the local queue only. Duplicate problems cannot increase the trial count."""
    if type(minimum_trials) is not int or minimum_trials < 1:
        raise ValueError("invalid_repository_trial_minimum")
    outcomes, pairs = {}, set()
    for comparison in comparisons:
        issue, status = comparison["issue"], comparison["status"]
        if (
            status not in ("improved", "unchanged")
            or outcomes.setdefault(issue, status) != status
        ):
            return "reject"
        pairs.add(comparison["pair"])
    if len(pairs) > 1:
        return "reject"
    if len(outcomes) < minimum_trials:
        return "pending"
    return "adopt" if "improved" in outcomes.values() else "reject"
