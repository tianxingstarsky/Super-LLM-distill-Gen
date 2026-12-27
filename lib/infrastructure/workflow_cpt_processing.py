"""Source-grounded CPT cleaning with independent, checkpointed review."""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path

from lib.domain.cpt_processing import cleaned_corpus, corpus_preservation, validate_cpt_processing
from lib.domain.corpus_quality import inspect_corpus
from lib.domain.workflow_quality import accepted
from lib.domain.workflow_graph import SOURCE_CLEANING_RECIPE_VERSION
from lib.infrastructure.source_library import SourceLibrary
from lib.infrastructure.workflow_agent_experience import experience_system
from lib.infrastructure.workflow_rows import WorkflowRows, write_jsonl
from lib.infrastructure.document_reading_context import document_reading_summary


def _cleaning_policy(workflow):
    """Fingerprint the two CPT roles, never the downstream dialogue or export settings."""
    from lib.infrastructure.training_workflow import digest
    recipe = workflow.recipe
    roles = {}
    for role, field, prompt in (("generation", "generator", "workflow.cpt_clean"),
                                ("jev", "jev", "workflow.cpt_review")):
        binding = recipe.get("node_models", {}).get("cpt", {}).get(role)
        pin = recipe.get("endpoint_pins", {}).get("cpt", {}).get(role, {})
        endpoint = {k: pin.get(k) for k in ("base_url_sha256", "api_format")}
        client = getattr(workflow, field, None)
        if client is not None:
            sdk = getattr(client, "client", None)
            endpoint["injected"] = {
                "model": getattr(client, "model", type(client).__name__),
                "url": digest(str(getattr(sdk, "base_url", getattr(client, "base_url", "")))),
                "protocol": getattr(client, "api_format", "chat"),
                "reasoning": getattr(client, "reasoning", None),
            }
        elif not binding or not endpoint["base_url_sha256"]:
            # A loose role alias can resolve to a different service between CLI runs.
            return None
        roles[role] = [binding, endpoint, workflow.prompt_text(prompt, stage="cpt"),
                       experience_system(recipe, prompt)]
    return {"mode": "reviewed_cpt", "version": 1, "policy": digest([
        recipe["node_prompt_system"], roles, recipe.get("workflow_sampling"), workflow.cpt_processing()])}


def _reusable_cleaning(value):
    """Recheck the current verdict policy before sharing a completed pair."""
    if not isinstance(value, dict) or not isinstance(value.get("review"), dict):
        return False
    try:
        data = cleaned_corpus(value.get("cleaned"))
        check = corpus_preservation(value["review"])
    except ValueError:
        return False
    return not data["uncertain"] and accepted(check) and all(check["preservation"].values())


class WorkflowCPTProcessing:
    def shared_source_cleaning(self) -> bool:
        return (self.recipe.get("version", 0) >= SOURCE_CLEANING_RECIPE_VERSION
                and self.recipe.get("source_cleaning") is True
                and not self.recipe.get("repair_inputs"))

    def clean_source_unit(self, unit: dict) -> list[dict]:
        """Clean document evidence once; recorded conversations pass intact."""
        if unit.get("kind") != "document":
            return [deepcopy(unit)]
        from lib.infrastructure.training_workflow import digest
        rows = self.cpt(unit)
        for row in rows:
            row.setdefault("kind", "document")
            row["source_cleaning"] = {"version": 1,
                "status": "accepted" if row.get("status") == "eligible" else "rejected",
                "source_text_sha256": digest(unit["text"]),
                **({"cleaned_text_sha256": digest(row["text"])} if row.get("status") == "eligible" else {})}
        return rows

    def prepare_clean_sources(self, units, *, retrieval_tail=None):
        """Only qualified text feeds dialogue planning or sample expansion.

        The complete cleaning result stays on disk for review and optional CPT
        delivery. An unrequested CPT export does not suppress preprocessing.
        """
        if not self.shared_source_cleaning():
            return units
        rows = self.stage_items("cpt", units, self.clean_source_unit)
        self._shared_cleaned_rows = rows
        accepted_count = sum(row.get("status") in {"ready", "eligible"} for row in rows)
        rejected_count = sum(row.get("status") == "quarantined" for row in rows)
        self.state.setdefault("input_summary", {}).update(
            ready_after_cleaning=accepted_count,
            source_cleaning={"candidates": len(units), "accepted": accepted_count,
                             "quarantined": rejected_count})
        if self.cpt_processing()["mode"] == "model":
            self.state["input_summary"]["source_cleaning"]["library_hits"] = (
                self.state["stages"]["cpt"].get("library_hits", 0))
        self.save()
        def ready(row):
            return {**row, "status": "ready"}
        cleaned = WorkflowRows(rows.path, accepted_count,
                               predicate=lambda row: row.get("status") in {"ready", "eligible"},
                               transform=ready)
        from lib.infrastructure.workflow_source_context import prepare_source_context_packs
        extra = None
        if retrieval_tail is not None:
            coverage = {"indexed_extra": 0, "excluded": 0,
                        "cleaning_limited": self.cpt_processing()["mode"] == "model"}
            self.state["input_summary"]["answer_index"] = coverage
            if not coverage["cleaning_limited"]:
                extra = self._additional_answer_materials(cleaned, retrieval_tail, coverage)
        indexed = prepare_source_context_packs(self, cleaned, retrieval_only=extra)
        if self.recipe.get("document_branch"):
            from lib.bootstrap.document_branches import resolve_document_branch
            from lib.contexts.workflows.infrastructure.document_scenarios import prepare_question_sources
            definition, selection = resolve_document_branch(self.recipe["document_branch"])
            self.question_scenario, indexed = prepare_question_sources(self, definition, selection, indexed)
        return indexed

    def _additional_answer_materials(self, cleaned, deferred, coverage):
        """Only local checks on the remaining text of an active document.

        The model-cleaning path never enters here. This generator feeds only
        the private index, not the completed cleaning spool or its exports.
        """
        from lib.contexts.workflows.infrastructure.answer_retrieval import is_document_collection

        sources = {item["sha256"]: item for item in self.recipe.get("sources", ())}

        def document(row):
            if row.get("kind") != "document" or row.get("images"):
                return None
            source = row["source_id"]
            location = row.get("source_location") or {}
            if is_document_collection(sources.get(source, {}), location):
                record = location.get("record")
                return (source, record) if record is not None else None
            return source

        documents = {key for row in cleaned if (key := document(row)) is not None}
        if not documents:
            return
        for row in deferred:
            self.check_cancel()
            if document(row) not in documents:
                continue
            for material in self.clean_source_unit(row):
                if material["status"] == "eligible":
                    coverage["indexed_extra"] += 1
                    yield material
                else:
                    coverage["excluded"] += 1

    def shared_cpt_collection(self):
        """Reuse cleaned evidence for CPT; do not send it to the cleaner twice."""
        source_rows = self._shared_cleaned_rows
        destination = self.path / "stage-results" / "cpt-training-inputs.jsonl"
        count = 0
        self.stage = "cpt"
        def project():
            nonlocal count
            for row in source_rows:
                self.check_cancel()
                output = [row] if row.get("kind") == "document" else self.cpt(row)
                for record in output:
                    count += 1
                    yield record
        write_jsonl(destination, project())
        return WorkflowRows(destination, count)

    def cpt_processing(self) -> dict:
        return validate_cpt_processing(self.recipe.get("cpt_processing"))

    def _reuse_reviewed_cleaning(self, unit, key, reading, image, produce):
        """Share only accepted model output. Rebuild all provenance in the active run."""
        from lib.infrastructure.training_workflow import digest
        receipt = next((row for row in self.state.get("source_library", {}).get("sources", [])
                        if row["sha256"] == unit.get("source_id") and row["name"] == unit.get("source_name")
                        and row.get("status") == "complete"), None)
        if not receipt or self.state.get("review_recovery"):
            return produce()
        policy = _cleaning_policy(self)
        if policy is None:
            return produce()
        source_id = digest([receipt["sha256"], Path(receipt["name"]).suffix.lower()])
        if receipt.get("source_id") != source_id:
            return produce()
        # The file ordinal in unit["id"] is local to a run. Match the actual
        # parser, location, source text, whole reading and visual evidence.
        evidence = [receipt["id"], unit.get("source_location"), key[-1], digest(reading),
                    digest(image) if image else None]
        value, hit = SourceLibrary(self.path.parent.parent).cached_value(
            {"id": source_id}, policy, evidence, produce, valid=_reusable_cleaning,
            refresh_invalid=True, check_cancel=self.check_cancel)
        if hit:
            # A partially completed request in this run remains authoritative
            # even if another run published a different draft in the meantime.
            if self.checkpoint_has(["call", key]):
                return produce()
            with self._lock:
                stage = self.state["stages"]["cpt"]
                stage["library_hits"] = stage.get("library_hits", 0) + 1
        return value

    def model_clean_corpus(self, unit: dict) -> list[dict]:
        """Do not synthesize extra facts or compensate for a quantity target."""
        config = self.cpt_processing()
        from lib.infrastructure.training_workflow import digest
        original = unit["text"]
        reading = unit.get("document_reading")
        reading = reading if isinstance(reading, dict) else {}
        image = None
        review_mode = config["review_mode"]
        if config["review_mode"] == "vision":
            # Visual fidelity requires the original pinned page. Never change
            # an explicitly requested image review into an ordinary text judge.
            image = self.cpt_source_image(unit)
            if not image:
                location = unit.get("source_location") or {}
                suffix = Path(location.get("file") or unit.get("source_name", "")).suffix.lower()
                visual_expected = (suffix in {".pdf", ".png", ".jpg", ".jpeg", ".webp"}
                                   or ":image:" in str(location.get("record", ""))
                                   or bool(reading.get("image_sha256")))
                if visual_expected:
                    return [{**self.rejected(unit, "cpt_visual_source_unavailable"),
                             "source_text_sha256": digest(original)}]
                # The UI explicitly defines mixed-source review: plain text
                # and DOCX text blocks are checked against their source text.
                review_mode = "text"
        key = [unit["id"], "cpt_clean", digest(original)]
        pair = self._reuse_reviewed_cleaning(unit, key, reading, image, lambda:
            self._clean_and_review(unit, key, reading, image, review_mode))
        data = pair["cleaned"]
        trace = {"mode": "model", "review_mode": review_mode,
                 "requested_review_mode": config["review_mode"],
                 "source_text_sha256": digest(original), "cleaned_text_sha256": digest(data["text"]),
                 "removed_noise": data["removed_noise"], "cleaning_reason": data["reason"]}
        quality = inspect_corpus(data["text"])
        if data["uncertain"] or not quality["keep"]:
            return [{**self.rejected(unit, "cpt_clean_uncertain" if data["uncertain"] else quality["reason"]),
                     "quality": quality, "cpt_processing": trace}]
        reading_evidence = {"source_text": reading.get("source_text"), "parsed_text": reading.get("parsed_text")}
        if any(value is not None for value in reading_evidence.values()):
            trace["reading_evidence_sha256"] = digest(reading_evidence)
        if isinstance(reading.get("source_text"), str) and reading["source_text"] == reading.get("parsed_text"):
            trace["reading_verification"] = "identical_source_text"
        check = pair["review"]
        if not accepted(check) or not all(check["preservation"].values()):
            return [{**self.rejected(unit, "cpt_source_review_rejected"), "quality": quality,
                     "judge": check, "cpt_processing": trace}]
        return [{**unit, "text": data["text"], "status": "eligible", "quality": quality,
                 **({"source_context": unit} if self.recipe.get("review_repair") is not None
                    or self.skips_post_generation_review("cpt") else {}),
                 "judge": check, "cpt_processing": trace,
                 "retention_reason": "source_text_cleaned_and_independently_reviewed",
                 "evidence_level": ("model_reviewed_visual_source" if image else "model_reviewed_source_text")}]

    def _clean_and_review(self, unit, key, reading, image, review_mode):
        from lib.infrastructure.training_workflow import digest
        original = unit["text"]
        reading_metadata = document_reading_summary(reading)
        data = self.ask(key, "generation", "workflow.cpt_clean", {
            "source_text": original, "source_location": unit.get("source_location"),
            # Only this chunk is editable. Whole parser input/output bodies
            # belong to fidelity review, not to every cleaner request.
            "source_reading": reading_metadata,
            "scope": "Clean this source unit only; retain substantive facts, never expand to meet a sample goal.",
        }, allow_reasoning_fallback=False)
        try:
            data = cleaned_corpus(data)
        except ValueError:
            self.invalidate_checkpoint(["call", key])
            raise
        if data["uncertain"] or not inspect_corpus(data["text"])["keep"]:
            return {"cleaned": data}
        reading_identical = (isinstance(reading.get("source_text"), str)
                             and reading["source_text"] == reading.get("parsed_text"))
        if reading_identical:
            # Exact equality establishes full reading preservation without
            # repeatedly sending two identical page bodies for each chunk.
            reading_metadata = {**reading_metadata, "reading_verification": "identical_source_text"}
        key = [unit["id"], "cpt_source_review", digest(original), digest(data["text"])]
        if reading.get("parsed_text") is not None:
            key.append(digest({"source_text": reading.get("source_text"), "parsed_text": reading["parsed_text"]}))
        check = self.ask(key, "jev", "workflow.cpt_review", {
            "original_source_text": original, "cleaned_text": data["text"],
            "reading_source_text": None if reading_identical else reading.get("source_text"),
            "parsed_source_text": None if reading_identical else reading.get("parsed_text"),
            "source_reading": reading_metadata,
            "source_location": unit.get("source_location"), "removed_noise": data["removed_noise"],
            "review_mode": review_mode,
            "scope": "First verify the full reading_source_text to parsed_source_text for substantive coverage and fidelity when both are supplied. Then verify this original_source_text chunk to cleaned_text. Other chunks must be retained in parsed_source_text, not copied into this cleaned chunk. A failure in either comparison rejects the chunk.",
        }, image=image, allow_reasoning_fallback=False)
        try:
            check = corpus_preservation(check)
        except ValueError:
            self.invalidate_checkpoint(["call", key])
            raise
        return {"cleaned": data, "review": check}
