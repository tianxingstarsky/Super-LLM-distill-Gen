"""An opening held by a dialogue can only be recovered from its own review."""
from copy import deepcopy

import pytest

from lib.contexts.workflows.domain.dialogue import dialogue_digest
from lib.contexts.workflows.infrastructure.recovery_opening import RecoveryConflict, restored_opening
from lib.infrastructure.production_checkpoints import ProductionCheckpoints


@pytest.fixture
def dispute(tmp_path):
    db = ProductionCheckpoints(tmp_path / "history.sqlite")
    messages = [{"role": "user", "content": "How many?"}, {"role": "assistant", "content": "Two."}]
    approved = {"source_id": "source", "id": "first", "status": "eligible", "messages": messages}
    held = {**approved, "status": "quarantined", "reason": "opening_rejected_in_dialogue", "disputed_in": "full"}
    attempt = {"payload": {"messages": deepcopy(messages)},
               "observation": {"status": "observed", "focus": {"turn": 1, "defect": "Two."},
                               "verdict": {"keep": True}},
               "hint": {"turn": 1, "reconsider": "Two."}, "revision": {"partial_edits": [{"turn": 1}]}}
    failed = {"id": "full", "status": "quarantined", "source_id": "source",
              "sft_followup": {"opening_id": "first", "opening_sha256": dialogue_digest(messages)},
              "guided_review": {"attempts": [attempt]}}
    db.put("review", "approved", approved)
    return db, approved, held, failed


@pytest.mark.parametrize("disputed", [True, False])
def test_restore_sealed_opening_without_changing_delivery_decision(dispute, disputed):
    db, approved, held, failed = dispute
    if not disputed:
        failed.pop("guided_review")
        held["reason"] = "opening_followup_not_admitted"
    before = deepcopy((held, failed))
    assert restored_opening(db, held, failed) == approved
    assert (held, failed) == before
    db.delete("review", "approved")
    with pytest.raises(RecoveryConflict, match="recovery_opening_checkpoint_missing"):
        restored_opening(db, held, failed)


def test_integrity_error_is_not_a_deferrable_conflict(dispute, monkeypatch):
    db, _, held, failed = dispute

    def corrupted(stage, digest):
        raise ValueError("checkpoint_integrity_error")

    monkeypatch.setattr(db, "by_content", corrupted)
    with pytest.raises(ValueError, match="checkpoint_integrity_error") as error:
        restored_opening(db, held, failed)
    assert not isinstance(error.value, RecoveryConflict)


def test_parent_id_alone_cannot_reinstate_a_rejected_opening(dispute):
    db, approved, held, failed = dispute
    held.pop("disputed_in")
    failed["sft_followup"].pop("opening_sha256")
    failed.pop("guided_review")
    with pytest.raises(RecoveryConflict, match="recovery_opening_mismatch"):
        restored_opening(db, held, failed)
    held["reason"] = "opening_followup_not_admitted"
    assert restored_opening(db, held, failed) == approved


@pytest.mark.parametrize("change", [
    lambda row: row.update(id="unrelated"),
    lambda row: row.update(source_id="other"),
    lambda row: row["sft_followup"].update(opening_id="other"),
    lambda row: row["sft_followup"].update(opening_sha256="other"),
    lambda row: row["guided_review"]["attempts"][0]["payload"]["messages"][0].update(content="Different?"),
    lambda row: row.pop("guided_review"),
])
def test_dispute_requires_the_matching_first_turn_and_review(dispute, change):
    db, _, held, failed = dispute
    change(failed)
    with pytest.raises(RecoveryConflict, match="recovery_opening_mismatch"):
        restored_opening(db, held, failed)
