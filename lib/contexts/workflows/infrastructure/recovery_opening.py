"""Recover a sealed opening only as input to its own disputed dialogue."""

from .dialogue_delivery import delivered_openings
from .production_storage import _digest


class RecoveryConflict(ValueError):
    """This dialogue's linkage cannot be verified. Leave it pending and do not reuse it."""


def _matches_hold(saved, opening, followup):
    link = followup.get("sft_followup")
    if (opening.get("status") != "quarantined" or not saved.get("id") or not isinstance(link, dict)
            or link.get("opening_id") != saved["id"] or saved.get("source_id") != followup.get("source_id")):
        return False
    reason = opening.get("reason")
    if reason == "opening_followup_not_admitted" and "disputed_in" not in opening and "opening_sha256" not in link:
        # A parent ID alone can identify a legacy hold but cannot prove a rejection.
        return True
    keys = (saved["id"], saved.get("source_id"), followup.get("id"), link.get("opening_sha256"))
    if (reason not in ("opening_followup_not_admitted", "opening_rejected_in_dialogue")
            or followup.get("status") not in ("quarantined", "duplicate", "surplus")
            or not all(isinstance(key, str) and key for key in keys) or not saved.get("messages")
            or opening.get("disputed_in") != followup["id"]):
        return False
    # Replay the packaging decision against a copy. The ledger checks the exact
    # opening digest and whether this review actually disputed its first turn.
    replay = dict(saved)
    with delivered_openings({"adaptive_sft_version": 1, "targets": ["sft", "multiturn"]}) as ledger:
        ledger.observe_review(followup)
        ledger.reconcile("sft", replay)
    return replay == opening


def restored_opening(checkpoints, opening, followup):
    """Return the original approved record without changing either held row."""
    try:
        saved = {k: v for k, v in opening.items() if k not in {"disputed_in", "reason"}}
        saved["status"] = "eligible"
        matches = _matches_hold(saved, opening, followup)
    except (AttributeError, KeyError, TypeError) as error:
        raise RecoveryConflict("recovery_opening_mismatch") from error
    if not matches:
        raise RecoveryConflict("recovery_opening_mismatch")
    sealed = checkpoints.by_content("review", _digest(saved))
    if sealed != saved:
        raise RecoveryConflict("recovery_opening_checkpoint_missing")
    return sealed
