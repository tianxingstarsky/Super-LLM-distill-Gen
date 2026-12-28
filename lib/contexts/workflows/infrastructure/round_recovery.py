"""Replay isolated adaptive conversations from their own sealed checkpoints.

Only the failed derived decisions are recomputed. The original round stays
readable up to the single atomic change of its receipt, including on cancellation.
"""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path
import os
import shutil
from uuid import uuid4

from lib.infrastructure.workflow_rows import WorkflowRows
from lib.io_utils import atomic_json
from ..application.production_ports import PreparedProductionRound
from ..domain.production_rounds import ProductionRoundPlan
from .production_storage import ProductionCollections, _digest, _hash_file, _production_collection_file


def _only(path: Path):
    row, = WorkflowRows(path, 1)
    return row


class RoundRecovery:
    """One item per window. Never reuse a review solely on the basis of a row ID."""

    def __init__(self, checkpoints, opening, followup, *, recheck=False, generated_by=None):
        self.checkpoints = checkpoints
        self.opening = None
        self.failed = followup or opening
        self.reason = self.failed.get("reason")
        self.identity = _digest(self.failed)
        self.recheck = recheck
        self.generated_by = generated_by
        self.replan = self.reason in {"question_not_suitable", "qa_director_plan_invalid_after_repair"}
        if followup:
            # Delivery withholds approved openings when a follow-up fails. Read
            # back the exact prior *review result* from the integrity-checked DB.
            saved = {k: v for k, v in opening.items() if k not in {"disputed_in", "reason"}}
            saved["status"] = "eligible"
            if (opening.get("reason") != "opening_followup_not_admitted"
                    or followup.get("sft_followup", {}).get("opening_id") != saved["id"]):
                raise ValueError("recovery_opening_mismatch")
            self.opening = checkpoints.by_content("review", _digest(saved))
            if self.opening != saved:
                raise ValueError("recovery_opening_checkpoint_missing")
        observed = self.failed.get("review_observation") or {}
        self.review_context = observed.get("production_lead")
        self.review_target = ("multiturn" if followup else "sft") if self.review_context else None
        self.slot = (observed.get("checkpoint") or observed).get("request_sha256")
        self.namespace = "recheck_evidence_v1" if recheck else "replay_quarantine_v1"
        if self.review_target and self.slot and not recheck:
            # The old parser cached "invalid" for complete ballots returned
            # instead of deltas. Reparse only the derived result, never invalidate
            # the model's request, the original vote or its field completion.
            key = ["single_pass_advisory_observation", self.review_target, self.slot]
            found, prior = checkpoints.get("review", _digest(self.observation_key(key)))
            if (found and prior.get("status") == "invalid"
                    and (prior.get("response_details") or {}).get("field_completion")):
                self.namespace = "replay_completion_v2"

    def submission(self, key):
        if self.recheck or key[1] != self.review_target or key[2] != self.slot:
            return None
        found, old = self.checkpoints.get("review", _digest(key))
        if not found:
            return None
        details = deepcopy(old.get("response_details", {}))
        history = details.pop("document_tool_history", [])
        if history and history[-1] == {} and details.get("incomplete_response"):
            # The old transport captured an empty envelope after the last
            # successful lookup. Keep the raw receipt, never send {} as a turn.
            history.pop()
        if not history:
            return None
        # Reuse only paired lookups and the final submission. Never synthesize
        # a tool call or execute text found in a model's reasoning channel.
        pending = set()
        for turn in history[:-1] if history[-1]["role"] == "assistant" else history:
            if turn["role"] == "assistant" and not pending:
                pending = {call["id"] for call in turn["tool_calls"]}
            elif turn["role"] == "tool" and turn["tool_call_id"] in pending:
                pending.remove(turn["tool_call_id"])
            else:
                raise ValueError("recovery_tool_history_mismatch")
        if pending:
            raise ValueError("recovery_tool_history_mismatch")
        return history, details

    def observation_key(self, key):
        if key[2] != self.slot and not self.recheck:
            raise ValueError("recovery_review_identity_changed")
        return [self.namespace, self.identity, key]

    def checkpoint(self, stage, key, run):
        if key[:2] == ["production_lead", "sft"] and self.opening:
            return deepcopy(self.opening)
        if self.generated_by and (stage == "director" or key[0] == "item"):
            # The original recovery may have generated the missing turns. Keep
            # those exact requests and redirect only the disputed review.
            return self.generated_by.checkpoint(stage, key, run)
        recalculate = key[0] == "production_lead" or (self.replan and stage == "director")
        if key[0] == "item":
            found, rows = self.checkpoints.get(stage, _digest(key))
            if found and rows and all(row.get("status") == "eligible" for row in rows):
                return rows
            recalculate = True
        if recalculate:
            return run([self.namespace, self.identity, key])
        return run(key)


def publish_recovery(directory, staged, prior, updated):
    """Version the files first. One receipt publishes the whole conversation."""
    if (any(prior["eligible"].values()) or sum(updated["eligible"].values()) != 1
            or any(updated[k] != prior[k] for k in ("round", "attempts", "attempted", "planned_ready"))
            or set(updated["rows"]) != set(prior["rows"])):
        raise ValueError("invalid_recovery_delivery")
    folder = directory / f"round-{prior['round']:06d}"
    revision = uuid4().hex
    result = {**updated, "files": {}, "sha256": dict(prior["sha256"])}
    for target in updated["rows"]:
        name = f"{target}.recovered-{revision}.jsonl"
        source = staged / f"{target}.jsonl"
        with source.open("rb") as src, (folder / name).open("xb") as dest:
            shutil.copyfileobj(src, dest)
            dest.flush()
            os.fsync(dest.fileno())
        expected = updated["sha256"][source.name]
        if _hash_file(folder / name) != expected:
            raise ValueError("recovery_integrity_error")
        result["files"][target] = name
        result["sha256"][name] = expected
    atomic_json(staged / "prior-receipt.json", prior)
    result["recovery"] = {"prior": _digest(prior), "version": 1}
    atomic_json(folder / "receipt.json", result)
    return result


def retry_conversation(adapter, progress, number):
    runtime = adapter._runtime
    directory = adapter._directory
    if (type(number) is not int or not 1 <= number <= len(progress.receipts)
            or runtime.recipe.get("adaptive_sft_version") != 1
            or set(runtime.recipe["targets"]) != {"sft", "multiturn"}):
        raise ValueError("unsupported_round_recovery")
    prior = progress.receipts[number - 1]
    if any(prior["eligible"].values()):
        return "already_delivered"
    if (prior["attempted"] != 1 or prior["planned_ready"] != 1 or prior["rows"]["sft"] != 1
            or prior["rows"]["multiturn"] not in (0, 1) or "planning" in prior):
        raise ValueError("unsupported_round_recovery")
    opening = _only(_production_collection_file(directory, prior, "sft"))
    followup = _only(_production_collection_file(directory, prior, "multiturn")) if prior["rows"]["multiturn"] else None
    recovery = RoundRecovery(runtime._production_checkpoints, opening, followup)
    if recovery.failed.get("status") != "quarantined":
        return "not_quarantined"
    base = directory / f"round-{number:06d}"
    generated = WorkflowRows(base / "generated.jsonl", 1)
    unit = _only(generated.path)
    if (unit["status"] != "ready" or unit["source_id"] != opening["source_id"]
            or unit["id"] != (opening.get("source_context") or opening)["id"]):
        raise ValueError("recovery_input_mismatch")
    source = base / "source-batch.jsonl"
    with source.open("rb") as src:
        count = sum(1 for line in src if line.strip())
    batch = PreparedProductionRound(generated, generated, WorkflowRows(source, count), 0, 1, None)
    plan = ProductionRoundPlan(number, 1, 1, number - 1, list(prior["attempts"]))

    def replay(attempt):
        runtime.check_cancel()
        staged = runtime.path / "recovery" / base.name / uuid4().hex
        staged.mkdir(parents=True)
        runtime.round_recovery = attempt
        adapter._round_directory = staged
        runtime._production_destination = staged / "artifacts"
        runtime._production_collecting = True
        if lead := getattr(runtime, "production_lead", None):
            lead.begin_window(plan.targets)
        runtime.event("production_recovery_started", round=number, reason=attempt.reason, recheck=attempt.recheck)
        return staged, adapter.execute_and_commit(progress, plan, batch)

    try:
        staged, receipt = replay(recovery)
        if not any(receipt["eligible"].values()):
            # The first attempt can have repaired an opening and uncovered
            # a different issue in the follow-up. Recheck that actual draft.
            current = _only(staged / "sft.jsonl")
            later = _only(staged / "multiturn.jsonl") if receipt["rows"]["multiturn"] else None
            issue = (later or current).get("reason", "not_admitted")
            if issue != "guided_review_passage_revision_unavailable":
                return issue
            if (current["source_id"] != opening["source_id"]
                    or opening.get("qa_contract") and current.get("qa_contract") != opening["qa_contract"]):
                raise ValueError("recovery_input_mismatch")
            retry = RoundRecovery(runtime._production_checkpoints, current, later, recheck=True, generated_by=recovery)
            if not retry.review_target:
                return issue
            staged, receipt = replay(retry)
            followup = followup or later
        if not any(receipt["eligible"].values()):
            target = "multiturn" if receipt["rows"]["multiturn"] else "sft"
            return _only(staged / f"{target}.jsonl").get("reason", "not_admitted")
        if followup and not receipt["eligible"]["multiturn"]:
            raise ValueError("recovery_lost_followup")
        active = "multiturn" if receipt["eligible"]["multiturn"] else "sft"
        row = _only(staged / f"{active}.jsonl")
        if row["status"] != "eligible" or row["source_id"] != opening["source_id"]:
            raise ValueError("recovery_delivery_mismatch")
        if opening.get("qa_contract") and row.get("qa_contract") != opening["qa_contract"]:
            raise ValueError("recovery_contract_changed")
        if followup:
            def dialogue(record):
                return [m for m in record["messages"] if m["role"] != "assistant"]
            if dialogue(row) != dialogue(followup) or len(row["messages"]) != len(followup["messages"]):
                raise ValueError("recovery_dialogue_changed")
        runtime.check_cancel()
        progress.receipts[number - 1] = publish_recovery(directory, staged, prior, receipt)
        if lead := getattr(runtime, "production_lead", None):
            lead.reset_committed()
            for committed in progress.receipts:
                lead.committed.trial = None
                for target in runtime.recipe["targets"]:
                    for record in ProductionCollections(directory, [committed], target):
                        lead.committed.observe(target, record)
            runtime.state["production_lead"] = lead.committed.snapshot()
        adapter.refresh_progress(progress)
        return "admitted"
    finally:
        runtime.round_recovery = None


def recover_pending(adapter, progress, requested):
    """Run under the ordinary workflow lock before scheduling new questions."""
    rt = adapter._runtime
    if requested:
        pending = list(dict.fromkeys(requested))
        if any(type(n) is not int or not 1 <= n <= len(progress.receipts) for n in pending):
            raise ValueError("invalid_recovery_selection")
        if (rt.recipe.get("adaptive_sft_version") != 1
                or set(rt.recipe["targets"]) != {"sft", "multiturn"}
                or any(progress.receipts[n - 1]["attempted"] != 1 for n in pending)):
            raise ValueError("unsupported_round_recovery")
        queue = rt.state.setdefault("round_recovery", {"pending": [], "results": {}})
        queue["pending"] = list(dict.fromkeys([*pending, *queue["pending"]]))
        rt.requested_recovery = ()
        rt.save()
    queue = rt.state.get("round_recovery")
    while queue and queue["pending"]:
        rt.check_cancel()
        number = queue["pending"][0]
        outcome = retry_conversation(adapter, progress, number)
        if outcome in {"admitted", "already_delivered"}:
            # Even an interrupted publication may already have changed the
            # receipt. Rebuild and verify the delivery before advancing the cursor.
            rt._production_partial_export("running", None)
            if not rt.state["production"].get("partial_export"):
                raise ValueError("recovery_export_failed")
            from lib.infrastructure.json_stream import iter_json_records
            receipt = progress.receipts[number - 1]
            for target, count in receipt["eligible"].items():
                if not count:
                    continue
                saved = _only(_production_collection_file(adapter._directory, receipt, target))
                records = rt.path / "artifacts" / f"{target}.records.json"
                if not any(row == saved for row in iter_json_records(records)):
                    raise ValueError("recovery_delivery_mismatch")
            if receipt.get("recovery"):
                outcome = "admitted"
        queue["results"][str(number)] = outcome
        queue["pending"].pop(0)
        rt.event("production_recovery_completed", round=number, outcome=outcome)
        adapter.refresh_progress(progress)
