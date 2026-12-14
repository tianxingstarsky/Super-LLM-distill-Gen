"""Batch independent, verified repair observations without activating a global edition."""

import json

from lib.prompts.cli_repository import FAILURE_OBSERVATION
from .repository_learning import propose_repository_lesson, select_repository_lessons


def propose_repository_evolution(bank, failures, *, parent_id=None):
    """One induction for the distinct problems in this batch, with no private test material."""
    if any("episodes" in row for row in failures):
        if len(failures) != 1:
            raise ValueError("mixed_repository_contrast")
        return bank.learn_contrast("reasoning", failures[0]["episodes"], parent_id=parent_id)
    distinct = {}
    for failure in failures:
        distinct.setdefault(failure["issue"], failure)
    if not distinct:
        raise ValueError("repository_evolution_requires_failures")
    if parent_id:
        select_repository_lessons(bank.experience, [parent_id + ":1"])
    evidence = FAILURE_OBSERVATION + json.dumps(
        [row["counts"] for row in distinct.values()]
    )
    return propose_repository_lesson(
        bank,
        [row["attempt"] for row in distinct.values()],
        outcome="failure",
        evidence=evidence,
        parent_id=parent_id,
    )


def repository_trial_lessons(proposal):
    """Try the complete proposed edition as one unit. A no-update receipt creates no trial."""
    if proposal["status"] == "no_update":
        return []
    if proposal["status"] != "candidate" or not proposal.get("upstream_memory_items"):
        raise ValueError("repository_evolution_requires_candidate")
    indices = range(1, 1 + len(proposal["upstream_memory_items"]))
    return [proposal["id"] + ":" + ",".join(map(str, indices))]
