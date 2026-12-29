"""Replaying a failed stage must not rewrite a paid result or an existing delivery."""
import json

import pytest

from lib.contexts.workflows.infrastructure.production_storage import _digest, _hash_file, _production_collection_file
from lib.contexts.workflows.infrastructure.round_recovery import RoundRecovery, publish_recovery
from lib.infrastructure.production_checkpoints import ProductionCheckpoints
from lib.io_utils import atomic_json


def test_sealed_opening_and_paired_review_can_be_reused_but_not_transferred(tmp_path):
    db = ProductionCheckpoints(tmp_path / "history.sqlite")
    opening = {"id": "a", "status": "eligible", "messages": [{"role": "user", "content": "q"}]}
    held = {**opening, "status": "quarantined", "reason": "opening_followup_not_admitted"}
    followup = {"sft_followup": {"opening_id": "a"},
                "review_observation": {"production_lead": {"round": 3}, "request_sha256": "request"}}
    with pytest.raises(ValueError, match="checkpoint_missing"):
        RoundRecovery(db, held, followup)
    db.put("review", "old-window", opening)
    recovery = RoundRecovery(db, held, followup)
    assert recovery.checkpoint("review", ["production_lead", "sft", "new", "key"], pytest.fail) == opening
    key = ["single_pass_advisory_observation", "multiturn", "request"]
    history = [{"role": "assistant", "tool_calls": [{"id": "read"}]},
               {"role": "tool", "tool_call_id": "read", "content": "evidence"},
               {"role": "assistant", "tool_calls": [{"id": "submit"}]}]
    db.put("review", _digest(key), {"response_details": {"document_tool_history": history}})
    assert recovery.submission(key) == (history, {})
    assert recovery.checkpoint("review", recovery.observation_key(key), lambda k: k)[-1] == key
    with pytest.raises(ValueError, match="identity_changed"):
        recovery.observation_key([*key[:-1], "other"])
    history[1]["tool_call_id"] = "not-this-call"
    db.put("review", _digest(key), {"response_details": {"document_tool_history": history}})
    with pytest.raises(ValueError, match="history_mismatch"):
        recovery.submission(key)
    incomplete = {"incomplete_response": {"status": "incomplete"}}
    db.put("review", _digest(key), {"response_details": {"document_tool_history": [{}], **incomplete}})
    assert recovery.submission(key) == ([], incomplete)


def test_recheck_targets_newly_failed_followup_and_reuses_approved_opening(tmp_path):
    from types import SimpleNamespace
    from lib.contexts.workflows.infrastructure.round_recovery import retry_conversation

    db = ProductionCheckpoints(tmp_path / "history.sqlite")
    rt = SimpleNamespace(path=tmp_path, _production_checkpoints=db, check_cancel=lambda: None,
                         recipe={"adaptive_sft_version": 1, "targets": ["sft", "multiturn"]},
                         event=lambda *args, **kwargs: None)
    folder = tmp_path / "production" / "round-000001"
    folder.mkdir(parents=True)
    unit = {"id": "a", "source_id": "source", "status": "ready"}
    opening = {**unit, "status": "eligible", "messages": [{"role": "user", "content": "q"}]}
    original = {**opening, "status": "quarantined", "reason": "guided_review_review_invalid",
                "review_observation": {"production_lead": {"round": 1}, "request_sha256": "first"}}
    followup = {**opening, "id": "b", "sft_followup": {"opening_id": "a"},
                "messages": [*opening["messages"], {"role": "user", "content": "next"}]}
    failed = {**followup, "status": "quarantined", "reason": "guided_review_passage_revision_unavailable",
              "review_observation": {"production_lead": {"round": 2}, "request_sha256": "second"}}

    def write(directory, name, row):
        path = directory / f"{name}.jsonl"
        path.write_text(json.dumps(row) + "\n", encoding="utf-8")
        return _hash_file(path)

    write(folder, "generated", unit)
    write(folder, "source-batch", unit)
    prior = {"round": 1, "attempts": {"sft": 1, "multiturn": 1}, "attempted": 1, "planned_ready": 1,
             "rows": {"sft": 1, "multiturn": 0}, "eligible": {"sft": 0, "multiturn": 0},
             "sha256": {"sft.jsonl": write(folder, "sft", original)}}
    progress = SimpleNamespace(receipts=[prior])
    calls = []

    def execute(progress, plan, batch):
        recovery = rt.round_recovery
        calls.append((recovery.review_target, recovery.recheck))
        if len(calls) == 1:
            db.put("review", "approved", opening)
            first = {**opening, "status": "quarantined", "reason": "opening_followup_not_admitted"}
            second = failed
        else:
            assert recovery.failed == failed and recovery.slot == "second"
            assert recovery.checkpoint("review", ["production_lead", "sft"], pytest.fail) == opening
            first, second = {**opening, "status": "continued"}, followup
        staged = adapter._round_directory
        return {**prior, "rows": {"sft": 1, "multiturn": 1},
                "eligible": {"sft": 0, "multiturn": int(second["status"] == "eligible")},
                "sha256": {"sft.jsonl": write(staged, "sft", first),
                           "multiturn.jsonl": write(staged, "multiturn", second)}}

    adapter = SimpleNamespace(_runtime=rt, _directory=folder.parent, execute_and_commit=execute,
                              refresh_progress=lambda progress: None)
    assert retry_conversation(adapter, progress, 1) == "admitted"
    assert calls == [("sft", False), ("multiturn", True)]


def test_interrupted_publication_keeps_selecting_the_original(tmp_path, monkeypatch):
    folder = tmp_path / "round-000001"
    staged = tmp_path / "staged"
    folder.mkdir()
    staged.mkdir()
    name = "multiturn.jsonl"
    (folder / name).write_bytes(b"original")
    (staged / name).write_bytes(b"checked")
    prior = {"round": 1, "attempts": {"multiturn": 1}, "attempted": 1, "planned_ready": 1,
             "rows": {"multiturn": 1}, "eligible": {"multiturn": 0}, "sha256": {name: _hash_file(folder / name)}}
    new = {**prior, "eligible": {"multiturn": 1}, "sha256": {name: _hash_file(staged / name)}}
    receipt = folder / "receipt.json"
    atomic_json(receipt, prior)
    with monkeypatch.context() as patch:
        def interrupted(path, payload):
            if path == receipt:
                raise OSError("interrupted")
            atomic_json(path, payload)
        patch.setattr("lib.contexts.workflows.infrastructure.round_recovery.atomic_json", interrupted)
        with pytest.raises(OSError, match="interrupted"):
            publish_recovery(tmp_path, staged, prior, new)
    assert json.loads(receipt.read_bytes()) == prior
    assert _production_collection_file(tmp_path, prior, "multiturn").read_bytes() == b"original"
    current = publish_recovery(tmp_path, staged, prior, new)
    assert _production_collection_file(tmp_path, current, "multiturn").read_bytes() == b"checked"
    assert (folder / name).read_bytes() == b"original"
    with pytest.raises(ValueError, match="invalid_recovery_delivery"):
        publish_recovery(tmp_path, staged, current, new)


def test_export_interruption_resumes_without_repeating_the_author(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from lib.contexts.workflows.infrastructure import round_recovery

    rt = SimpleNamespace(path=tmp_path, state={"production": {}}, check_cancel=lambda: None,
                         recipe={"adaptive_sft_version": 1, "targets": ["sft", "multiturn"]},
                         save=lambda: None, event=lambda *args, **kwargs: None)
    adapter = SimpleNamespace(_runtime=rt, _directory=tmp_path, refresh_progress=lambda progress: None)
    item = {"id": "one", "status": "eligible"}
    folder = tmp_path / "round-000001"
    folder.mkdir()
    (folder / "multiturn.jsonl").write_text(json.dumps(item) + "\n", encoding="utf-8")
    receipt = {"round": 1, "attempted": 1, "eligible": {"multiturn": 1}, "recovery": {"version": 1},
               "rows": {"multiturn": 1}, "sha256": {"multiturn.jsonl": "hash"}}
    progress = SimpleNamespace(receipts=[receipt])
    outcomes = iter(("admitted", "already_delivered"))
    monkeypatch.setattr(round_recovery, "retry_conversation", lambda *args: next(outcomes))
    rt._production_partial_export = lambda *args: None
    with pytest.raises(ValueError, match="recovery_export_failed"):
        round_recovery.recover_pending(adapter, progress, [1, 1])
    assert rt.state["round_recovery"] == {"pending": [1], "results": {}}
    (tmp_path / "artifacts").mkdir()
    atomic_json(tmp_path / "artifacts" / "multiturn.records.json", [item])
    rt._production_partial_export = lambda *args: rt.state["production"].update(partial_export=True)
    round_recovery.recover_pending(adapter, progress, ())
    assert rt.state["round_recovery"] == {"pending": [], "results": {"1": "admitted"}}


def test_link_conflict_does_not_poison_next_round_or_hide_database_damage(tmp_path, monkeypatch):
    import sqlite3
    from threading import Event
    from types import SimpleNamespace
    from lib.contexts.workflows.infrastructure import round_recovery

    rt = SimpleNamespace(path=tmp_path, state={}, check_cancel=lambda: None, _abort=Event(),
                         recipe={"adaptive_sft_version": 1, "targets": ["sft", "multiturn"]},
                         _production_counts={"multiturn": 0}, save=lambda: None, event=lambda *a, **kw: None)
    db = sqlite3.connect(":memory:")
    db.execute("create table accepted (id integer primary key)")
    adapter = SimpleNamespace(_runtime=rt, _identities=db, refresh_progress=lambda p: None)
    progress = SimpleNamespace(receipts=[{"attempted": 1} for _ in range(3)])

    def attempt(adapter, progress, number):
        assert not rt._abort.is_set() and rt._production_counts == {"multiturn": 0}
        db.execute("insert into accepted values (1)")
        rt._production_counts["multiturn"] += 1
        if number == 1:
            rt._abort.set()
            raise round_recovery.RecoveryConflict("recovery_opening_mismatch")
        if number == 2:
            return "not_admitted"
        raise ValueError("checkpoint_integrity_error")

    monkeypatch.setattr(round_recovery, "retry_conversation", attempt)
    with pytest.raises(ValueError, match="checkpoint_integrity_error"):
        round_recovery.recover_pending(adapter, progress, [1, 2, 3])
    assert rt.state["round_recovery"] == {"pending": [3], "results": {
        "1": "recovery_opening_mismatch", "2": "not_admitted"}}
    assert list((tmp_path / "recovery/round-000001").glob("conflict-*.json"))
    db.close()
