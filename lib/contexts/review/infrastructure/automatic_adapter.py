"""Connect the review use case to authenticated sources and checkpointed model calls."""
from __future__ import annotations
from .review_style import _record_accepted_revision_style


class CheckpointedReviewAdapter:
    def __init__(self, runtime):
        self._runtime = runtime

    @property
    def run_id(self):
        return self._runtime.state["id"]

    @property
    def authenticated_revision(self):
        return getattr(self._runtime, "_authenticated_repair_branch", False)

    def regenerate_native(self, item):
        from lib.infrastructure.workflow_native_regeneration import regenerate_native_cot_item
        return regenerate_native_cot_item(self._runtime, item)

    def continue_native_dialogue(self, item):
        from lib.bootstrap.dialogue_generation import continue_native_dialogue
        return continue_native_dialogue(self._runtime, item)

    def record_revision_style(self, target, original, updated):
        return _record_accepted_revision_style(self._runtime, target, original, updated)

    def payload(self, *args, **kwargs):
        return self._runtime._review_payload(*args, **kwargs)

    def evidence(self, *args, **kwargs):
        from copy import deepcopy
        row = args[0] if args else kwargs.get("row")
        if isinstance(row, dict) and row.get("sft_reanswer"):
            from lib.contexts.workflows.contracts import valid_reanswer_receipt
            if not self.authenticated_revision or not valid_reanswer_receipt(row):
                raise ValueError("sft_reanswer_parent_not_authenticated")
            return deepcopy(row["sft_reanswer"]["parent_context"]["evidence"])
        if isinstance(row, dict) and row.get("checkpoint_context"):
            if not self.authenticated_revision:
                raise ValueError("checkpoint_review_parent_not_authenticated")
            return deepcopy(row["checkpoint_context"]["evidence"])
        return self._runtime._review_evidence(*args, **kwargs)

    def repair(self, *args, **kwargs):
        return self._runtime._repair_content(*args, **kwargs)

    def score(self, *args, **kwargs):
        return self._runtime._review_score(*args, **kwargs)

    def teacher_readback(self, target, original, evidence):
        lead = self._runtime.production_lead
        if not lead or not lead.teacher_check:
            return {"status": "unavailable", "reason": "teacher_check_unavailable"}
        return lead.teacher_check(target, original, evidence)

    def review_once(self, *args, **kwargs):
        from .advisory_review import review_once
        return review_once(self._runtime, *args, **kwargs)

    def record_advisory_observation(self, target, row):
        from lib.bootstrap.experience_evolution import record_advisory_review_observation
        return record_advisory_review_observation(self._runtime, target, row)

    def record_review_memory(self, target, original, observation):
        from lib.bootstrap.review_evolution import record_review_memory
        return record_review_memory(self._runtime, target, original, observation)

    def supports_document_edit(self, target, current, turn):
        author = current if target == "sft" else current["turn_reviews"][turn - 1]
        stage = (author.get("reasoning_call") or {}).get("stage") or target
        if stage != target and not (stage == "sft" and turn == 1 and current.get("sft_followup")):
            return False
        client = self._runtime.client("generation", stage=stage)
        capabilities = getattr(client, "model_info", None) or {}
        return (getattr(client, "api_format", None) == "chat" and callable(getattr(client, "tool_turn", None))
                and capabilities.get("tools") is not False and capabilities.get("reasoning") is not False)

    def verified_review_passage(self, row, observed, evidence):
        from .document_lookup import verified_review_passage
        return verified_review_passage(self._runtime, row, observed, evidence)

    def optimize_native_sft(self, original, evidence, observation, memory_receipt):
        from lib.bootstrap.node_generation import native_sft_optimizer
        return native_sft_optimizer(self._runtime).execute(original, evidence, observation, memory_receipt)

    def optimize_native_dialogue(self, current, hint, instruction):
        from lib.bootstrap.node_generation import native_sft_optimizer
        return native_sft_optimizer(self._runtime, stage="multiturn").revise_turn(current, hint, instruction)

    def check_reasoning(self, record, evidence, key, config):
        from lib.bootstrap.reasoning_checklist import reasoning_checklist
        reasoning = record.get("reasoning", "")
        if isinstance(reasoning, list):
            reasoning = "\n\n".join(reasoning)
        return reasoning_checklist(self._runtime, config).execute([*key, "revised_checklist_v1"],
            {"prompt": record.get("question"), "source": evidence,
             "generation_style": record.get("generation_style")},
            {"reasoning": reasoning, "answer": record.get("answer", "")}, phase="final")

    def independent_cot_assessment(self, *args, **kwargs):
        return self._runtime.independent_cot_assessment(*args, **kwargs)


class StreamingReviewCollectionsAdapter(CheckpointedReviewAdapter):
    @property
    def finalizing(self):
        return getattr(self._runtime, "_production_finalizing", False)

    def skip_review(self):
        stages = self._runtime.state["stages"]
        if "review" in stages:
            stages["review"].update(status="skipped", done=0, total=0, outputs=0, eligible=0)

    def check_cancel(self):
        self._runtime.check_cancel()

    def review_item(self, item):
        return self._runtime._review_repair_item(item)

    def review_items(self, items, action):
        return self._runtime.stage_items("review", items, action)

    def split_reviewed(self, rows, collections, *, targets):
        return self._runtime._split_review_rows(rows, collections, targets=targets)

    def align_native_cot(self, result):
        from copy import deepcopy
        from lib.contexts.workflows.contracts import native_sft_to_cot_record
        from lib.infrastructure.workflow_rows import MappedRows
        from ..domain.candidate_content import candidate_digest as digest

        def project(record):
            self._runtime.check_cancel()
            row = native_sft_to_cot_record(record)
            receipt = deepcopy(row.get("review_repair", {}))
            if receipt:
                try:
                    candidate_hash = digest(self.payload("cot", row))
                except (KeyError, TypeError, ValueError):
                    candidate_hash = None
                receipt.update(derived_from={"target": "sft", "candidate_id": row["id"]},
                               candidate_sha256=candidate_hash)
                row["review_repair"] = receipt
            return row

        result["cot"] = MappedRows(result["sft"], project)

    def align_cot_sft(self, result, collections):
        from copy import deepcopy
        from lib.domain.workflow_reasoning_route import finalized_cot_sft_row
        from lib.infrastructure.workflow_rows import RowSpool
        from ..domain.candidate_content import candidate_digest as digest
        runtime = self._runtime
        canonical, unlinked = iter(result["cot"]), iter(result["sft"])
        spool = RowSpool(runtime.path / "stage-results" / "review-sft-from-cot.jsonl")
        try:
            for original in collections["sft"]:
                runtime.check_cancel()
                derived = original.get("reasoning_route") == "sft_via_cot"
                row = next(canonical if derived else unlinked, None)
                if row is None or row.get("id") != original.get("id"):
                    raise ValueError("cot_sft_lineage_mismatch")
                if derived:
                    row = finalized_cot_sft_row(row)
                    receipt = deepcopy(row.get("review_repair", {}))
                    try:
                        candidate_hash = digest(runtime._review_payload("sft", row))
                    except (KeyError, TypeError, ValueError):
                        # A failed canonical row may intentionally have no
                        # trainable content. Keep the failure and lineage;
                        # never reconstruct the earlier accepted SFT body.
                        candidate_hash = None
                    receipt.update(derived_from={"target": "cot", "candidate_id": row["id"]},
                                   candidate_sha256=candidate_hash)
                    row["review_repair"] = receipt
                spool.append(row)
            if next(canonical, None) is not None or next(unlinked, None) is not None:
                raise ValueError("cot_sft_lineage_mismatch")
        finally:
            spool.close()
            for iterator in (canonical, unlinked):
                if callable(close := getattr(iterator, "close", None)):
                    close()
        result["sft"] = spool


class AuthenticatedRepairAdapter:
    def __init__(self, runtime, *, copy_images=None):
        self._runtime = runtime
        self._copy_images = copy_images

    @property
    def run_id(self):
        return self._runtime.state["id"]

    def authenticate(self, inputs):
        from lib.infrastructure.human_revision import verified_revision_batch, verified_revision_parent
        from ..domain.candidate_content import candidate_digest as digest
        runtime = self._runtime
        from .checkpoint_parent import verify_checkpoint_review_input
        for item in inputs:
            if "checkpoint_context" in item:
                verify_checkpoint_review_input(runtime.path.parent.parent, item)
        revisions = [item for item in inputs if "revision_context" in item]
        # Authenticate every selected immutable parent before any model request.
        with verified_revision_batch(runtime.path.parent.parent, runtime.state["id"],
                                     [item["revision_context"] for item in revisions]):
            for item in revisions:
                actual = verified_revision_parent(runtime.path.parent.parent, runtime.state["id"], item["revision_context"])
                if digest(actual) != digest(item["record"]):
                    raise ValueError("human_session_result_changed")
                from lib.contexts.workflows.contracts import is_initial_native_dialogue_failure
                if (runtime.recipe.get("native_dialogue_continuation_version") == 1
                        and item["target"] == "multiturn" and is_initial_native_dialogue_failure(actual)):
                    from lib.infrastructure.training_workflow import read_json, run_path
                    parent = read_json(run_path(runtime.path.parent.parent,
                        item["revision_context"]["parent_run_id"]) / "recipe.json")
                    author = parent.get("node_models", {}).get("multiturn", {}).get("generation")
                    pin = parent.get("endpoint_pins", {}).get("multiturn", {}).get("generation")
                    if (not author or not pin
                            or runtime.recipe.get("node_models", {}).get("multiturn", {}).get("generation") != author
                            or runtime.recipe.get("endpoint_pins", {}).get("multiturn", {}).get("generation") != pin):
                        raise ValueError("native_dialogue_continuation_author_changed")

    def prepare(self, inputs):
        from lib.infrastructure.workflow_rows import write_json_array
        runtime = self._runtime
        visual = runtime.recipe.get("visual_sft_version") == 1
        if visual:
            self._copy_images(runtime.path, inputs)
        for stage, metrics in runtime.state["stages"].items():
            if stage not in {"review", "package"}:
                metrics.update(status="skipped", done=0, total=0)
        runtime.state["stages"]["ingest"].update(status="completed", phase="verified_repair_inputs",
            done=len(inputs), total=len(inputs), outputs=len(inputs), eligible=len(inputs))
        runtime.state["input_summary"] = {"units": len(inputs), "ready": len(inputs), "quarantined": 0,
            "skipped": 0, "deferred": 0, "generation_candidates": 0, "repair_candidates": len(inputs),
            "targets": list(runtime.recipe["targets"])}
        write_json_array(runtime.path / "input_records.json", [{"id": item["record"]["id"], "status": "ready",
            **({"images": item["record"]["images"]} if visual and item["record"].get("images") else {}),
            "source_id": (item["revision_context"]["source_id"] if "revision_context" in item
                          else item["checkpoint_context"]["evidence"]["source_id"]),
            "kind": "checkpoint_review_candidate" if "checkpoint_context" in item else "repair_candidate"} for item in inputs])

    def review(self, inputs):
        runtime = self._runtime
        # Only authenticated explicit inputs can repair an initially leaked
        # body. Ordinary review and arbitrary revision metadata cannot opt in.
        runtime._authenticated_repair_branch = True
        try:
            if runtime.recipe.get("sft_reanswer_version") == 1:
                from lib.bootstrap.planned_sft_reanswer import planned_sft_regenerator
                generator = planned_sft_regenerator(runtime)
                generated = runtime.stage_items("sft", inputs, generator.execute)
                from lib.infrastructure.workflow_rows import MappedRows
                inputs = MappedRows(generated, lambda row: {"target": "sft", "record": row})
            rows = runtime.stage_items("review", inputs, runtime._review_repair_item)
        finally:
            runtime._authenticated_repair_branch = False
        return rows

    def publish(self, rows):
        from lib.infrastructure.workflow_store import now
        runtime = self._runtime
        collections = runtime._split_review_rows(rows)
        runtime.stage = "package"
        runtime.state["stages"]["package"].update(status="running", done=0, total=1)
        runtime.save()
        runtime.package(collections)
        runtime.state["stages"]["package"].update(status="completed", phase="completed", done=1, total=1, finished_at=now())
        return runtime.state["quality"]["targets"]

    def complete(self, status):
        self._runtime.state["status"] = status
        self._runtime.event("run_finished")
        return self._runtime.state
