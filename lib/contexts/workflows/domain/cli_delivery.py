"""Deterministic release criteria for the built-in single-module handovers."""

import json
from hashlib import sha256

from .maintenance_metrics import measure_change
from .maintenance_workloads import workload

# Each fixed workload has at least 50,000 inputs and at most 100 output rows.
# Leave room for the result and working dictionaries, but less than one array
# of 32-bit indexes over the smallest input. This is not a general RSS limit.
MAX_PEAK_BYTES = 50_000 * 4


def _matching_receipt(record, command, digest):
    return (
        record["command"] == command
        and record["before_sha256"] == record["after_sha256"] == digest
        and record["exit_code"] == 0
        and not record["truncated"]
        and not record["stderr"].strip()
    )


def _workload_issues(task, review, digest):
    profile = review["original"].get("profile")
    if not profile or review["workload_confirmed"] is not True:
        return ["workload_unconfirmed"]
    record = profile["record"]
    measured = profile["measurement"]
    if (
        profile["workload"] != workload(task)[0]
        or not _matching_receipt(record, "profile", digest)
        or measured != json.loads(record["stdout"])
    ):
        return ["verification_mismatch"]
    peak = measured["peak_bytes"]
    if measured["output_matches"] is not True or type(peak) is not int or peak <= 0:
        return ["workload_unconfirmed"]
    return ["workload_memory"] if peak >= MAX_PEAK_BYTES else []


def style_issues(style: dict) -> list[str]:
    if style.get("status") != "measured":
        return ["ruff_unavailable"]
    issues = []
    if style.get("format_clean") is not True:
        issues.append("ruff_format")
    if type(style.get("lint_count")) is not int or style["lint_count"] != 0 or style.get("diagnostics") != []:
        issues.append("ruff_lint")
    return issues


def signature_issues(parent_source: str, source: str) -> list[str]:
    """Compare the supplied modules themselves. A saved diff may describe a previous edit."""
    changed = measure_change(parent_source, source)["changed_public_signatures"]
    if changed is None:
        return ["signature_unconfirmed"]
    return ["public_signature_changed"] if changed else []


def delivery_issues(task: str, parent_source: str, source: str, review: dict) -> list[str]:
    """Check a freshly measured delivery. An empty list still requires semantic acceptance."""
    try:
        digest = sha256(source.encode()).hexdigest()
        binding = review["binding"]
        if (
            binding["task"] != task
            or binding["source_sha256"] != sha256(parent_source.encode()).hexdigest()
            or review["source_sha256"] != digest
        ):
            return ["verification_mismatch"]
        suites = review["original"], review["extension"]
        if review["functional_pass"] is not True or not all(s["checks_passed"] is True for s in suites):
            return ["functional_checks"]
        if not all(
            _matching_receipt(s["public"], "test", digest)
            and _matching_receipt(s["holdout"], "verify", digest)
            for s in suites
        ):
            return ["verification_mismatch"]
        return (
            _workload_issues(task, review, digest)
            + style_issues(review["style"])
            + signature_issues(parent_source, source)
        )
    except (AttributeError, KeyError, TypeError, ValueError, RecursionError):
        return ["verification_mismatch"]
