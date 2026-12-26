"""Execution decisions that do not depend on files, workers or model clients."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from .targets import PREFERENCE_TARGETS


class WorkflowCancelled(Exception):
    """Cooperative cancellation, distinct from a failed model request."""


ExecutionRoute = Literal["batch", "production", "repair"]

FORMAT_FAILURES = frozenset({"guided_review_review_invalid", "guided_review_delivery_invalid"})


def revision_recheck_reason(state, recipe):
    """One comparison per sealed tie, plus recovery of a missing transport reply."""
    previous = state.get("review_recovery") or {}
    if (state.get("status") not in {"completed", "needs_attention"}
            or recipe.get("repair_inputs") and (not previous.get("revision_pairs") or previous.get("receipt_version"))
            or (recipe.get("revision_preference") or {}).get("version") != 2
            or not (recipe.get("preference_design") or {}).get("reviewed_only")
            or recipe.get("preference_review_version") != 1
            or recipe.get("review_advisory_policy_version") != 1
            or (recipe.get("review_repair") or {}).get("max_rounds") != 0):
        return None
    reasons = state.get("quality", {}).get("targets", {}).get("dpo", {}).get("reasons", {})
    if reasons.get("preference_review_invalid"):
        return "preference_review_invalid"
    if not recipe.get("repair_inputs") and reasons.get("preference_tie"):
        return "preference_tie"
    return None


def recoverable_reviews(state, recipe):
    """Sealed, directed SFT batches can reuse their original author checkpoints."""
    previous = state.get("review_recovery") or {}
    targets = state.get("quality", {}).get("targets", {})
    # An earlier rescue can reach a new review after a real revision. A
    # repeated failure at the same draft must never start a retry chain.
    assessed = sum(r.get("guided_review", {}).get("assessed_drafts", 0) for r in targets.values())
    if (state.get("status") != "needs_attention"
            or previous and not (previous.get("round_sha256") and
                                 (not previous.get("receipt_version") or assessed > previous.get("assessed_drafts", 0)))
            or recipe.get("repair_inputs") or not recipe.get("production_lead")
            or not (recipe.get("qa_director") or {}).get("enabled")
            or not set(recipe.get("targets", ())) <= {"sft", "multiturn", "dpo"}):
        return 0
    if config := recipe.get("production"):
        # Replaying a later round would need the exact committed history and
        # deduplication index. Never duplicate a delivered batch or expand its quota.
        ledger = state.get("production") or {}
        if (ledger.get("round") != 1 or ledger.get("attempted") != 1
                or ledger.get("counts") != dict.fromkeys(recipe["targets"], 0)
                or any(row.get("eligible") for row in targets.values())
                or not (config.get("max_attempts") == 1 or (
                    config.get("quantity_policy") == "quality_first"
                    and max(config.get("goals", {}).values(), default=0) == 1))):
            return 0
    return sum(count for target in targets.values() for reason, count in target.get("reasons", {}).items()
               if reason in FORMAT_FAILURES)


def execution_route(*, repair_requested: bool, production_enabled: bool) -> ExecutionRoute:
    # A repair run must never regenerate its original source batch.
    if repair_requested:
        return "repair"
    return "production" if production_enabled else "batch"


@dataclass(frozen=True)
class BatchGenerationPlan:
    """Selected exports and their implicit generation dependencies."""

    targets: frozenset[str]
    director_enabled: bool
    reading_session: bool = False
    native_cot_projection: bool = False
    review_before_pairing: bool = False
    dialogue_preferences: bool = False

    @property
    def needs_sft(self) -> bool:
        return bool(self.targets & (PREFERENCE_TARGETS | {"sft", "cot"}))

    @property
    def needs_candidates(self) -> bool:
        return self.needs_sft or "multiturn" in self.targets

    @property
    def needs_preferences(self) -> bool:
        return bool(self.targets & PREFERENCE_TARGETS)

    @property
    def can_plan_from_brief(self) -> bool:
        return bool(self.targets & ({"cpt", "multiturn", "sft", "cot"} | PREFERENCE_TARGETS))


@dataclass(frozen=True)
class TargetOutcome:
    target: str
    eligible: int
    negative: int = 0
    review_rejected: int = 0


@dataclass(frozen=True)
class BatchOutcome:
    """Completion facts; a successful export can still need human attention."""

    targets: tuple[TargetOutcome, ...]
    quarantined_targets: frozenset[str]
    source_quarantined: int
    input_quarantined: int
    deferred_inputs: int
    arithmetic_exhausted_cleanly: bool
    shared_sft_goal: bool = False

    @property
    def status(self) -> Literal["completed", "needs_attention"]:
        delivered_dialogue = self.shared_sft_goal and any(
            item.target in {"sft", "multiturn"} and item.eligible for item in self.targets)
        for outcome in self.targets:
            empty_is_expected = ((outcome.target == "gsm8k" and self.arithmetic_exhausted_cleanly)
                                 or (outcome.target in {"sft", "multiturn"} and delivered_dialogue))
            if ((not outcome.eligible and not empty_is_expected)
                    or outcome.negative or outcome.review_rejected):
                return "needs_attention"
        if (self.quarantined_targets or self.source_quarantined > 0
                or self.input_quarantined > 0 or self.deferred_inputs > 0):
            return "needs_attention"
        return "completed"
