"""Score and repair one candidate without editing its user task or evidence.

The bounded loop, repeated-body detection, pending-review stop and exact receipt
binding are application policy. Provider protocols and source reads stay behind
AutomaticReviewPort. Every historical recipe branch retains its original keys.
"""
from __future__ import annotations
from copy import deepcopy
from .automatic_ports import AutomaticReviewPort
from ..domain.repair import validate_review_repair
from ..domain.candidate_content import (_manual_patch, _payload_issue, _immutable_tool_facts,
    candidate_digest as digest)
from ..domain.automatic_rules import _authored_warmup_requirements
from ..domain.training_lineage import repaired_candidate_identity
from lib.domain.workflow_quality import canonical, accepted
from lib.contexts.workflows.contracts import PREFERENCE_TARGETS, preference_score_issue, rlaif_feedback_issue


class ReviewCandidate:
    def __init__(self, port: AutomaticReviewPort, recipe: dict):
        self._port = port
        self.recipe = recipe

    def execute(self, item):
        target, original = item["target"], item["record"]
        config = validate_review_repair(self.recipe["review_repair"])
        if target == "agent" and self.recipe.get("agent_trajectory_optimization_version") == 1:
            from lib.contexts.workflows.contracts import valid_agent_optimization_record
            row = deepcopy(original)
            if row.get("status") == "eligible" and (not valid_agent_optimization_record(row)
                    or row["agent_optimization"].get("status") not in {"unchanged", "edited"}):
                row.update(status="needs_attention", reason="agent_optimization_consistency_changed")
            row["_review_target"] = target
            return [row]
        from ..domain.review_evolution import native_sft_review_evolution_enabled
        from ..domain.guided_review import requires_guided_review
        if target in {"sft", "multiturn"} and requires_guided_review(self.recipe, target, original):
            from .review_guided_answer import ReviewGuidedAnswer
            return ReviewGuidedAnswer(self._port, self.recipe, config).execute(target, original)
        if (target == "sft" and native_sft_review_evolution_enabled(self.recipe, original)
                and config["mode"] == "auto"):
            from .review_native_sft import ReviewNativeSft
            return ReviewNativeSft(self._port, self.recipe, config).execute(original)
        missing_dialogue = original.get("messages") is None or original.get("messages") == []
        historical_terminal = (self.recipe.get("multiturn_terminal_review_version") == 1
            and (original.get("reason") == "multiturn_natural_end_insufficient_turns"
                 or original.get("reason") == "multiturn_turn_failed_after_repair" and missing_dialogue))
        contract_output_terminal = (type(self.recipe.get("multiturn_failure_audit_version")) is int
            and self.recipe["multiturn_failure_audit_version"] == 1
            and original.get("reason") == "multiturn_contract_output_invalid" and missing_dialogue)
        advisory_generation = (self.recipe.get("review_advisory_policy_version") == 1
            and config["mode"] == "auto" and not item.get("revision_context") and not item.get("checkpoint_context"))
        no_draft = missing_dialogue and (advisory_generation or (self.recipe.get("production_lead") or {}).get("goal")
            or (config["mode"] == "auto" and original.get("reason") in {
                "qa_director_plan_invalid_after_repair", "duplicate_qa_contract",
                "duplicate_qa_contract_in_batch", "duplicate_knowledge_agent_task"}))
        if (original.get("status") == "quarantined"
                and ((target == "multiturn" and (historical_terminal or contract_output_terminal))
                     or (target in {"sft", "multiturn"} and no_draft))):
            # A failed request can leave only diagnostics, with no per-turn
            # validation marker. Never review a partial prefix or failed_generation
            # in place of the absent draft, or convert a failure into an approval.
            row = deepcopy(original)
            reason = original.get("reason") or "generation_draft_missing"
            try:
                candidate_hash = digest(self._port.payload(target, row)) if row.get("messages") is not None else None
            except (KeyError, TypeError, ValueError):
                candidate_hash = None
            row["reason"] = reason
            row["review_repair"] = {"mode": config["mode"], "status": "rejected", "score": None,
                "attempts": 0, "history": [], "node": "review", "terminal": True,
                "assessment": "not_performed_terminal_generation", "reason": reason,
                "original_reason": reason, "candidate_sha256": candidate_hash,
                "config_sha256": digest(config)}
            row["_review_target"] = target
            return [row]
        if target == "cot" and config.get("native_regeneration") is True:
            return self._port.regenerate_native(item)
        from lib.contexts.workflows.contracts import is_initial_native_dialogue_failure
        if (target == "multiturn" and self.recipe.get("native_dialogue_continuation_version") == 1
                and not (self.recipe.get("multiturn_advisory_review_version") == 1
                         and not item.get("revision_context"))
                and is_initial_native_dialogue_failure(original)):
            if not item.get("revision_context") or not self._port.authenticated_revision:
                raise ValueError("native_dialogue_continuation_parent_not_authenticated")
            if config["mode"] != "auto" or config["max_rounds"] < 1:
                raise ValueError("native_dialogue_continuation_requires_explicit_auto_repair")
            rows = self._port.continue_native_dialogue(item)
            for revised in rows:
                # Tool-feedback repair can stop before any dialogue assessment.
                # Bind the actual coverage; never buy an extra pass here.
                try:
                    candidate_hash = digest(self._port.payload(target, revised))
                except (KeyError, TypeError, ValueError):
                    candidate_hash = None
                reused = self.recipe.get("reuse_initial_native_response") is True
                native = revised.get("native_generation", {})
                feedback = native.get("review_guidance", native.get("tool_feedback"))
                feedback_unassessed = isinstance(feedback, dict) and feedback.get("semantic_status") == "not_assessed"
                revised["review_repair"] = {"mode": "auto", "node": "review", "attempts": 0 if reused else 1,
                    "status": "not_assessed" if feedback_unassessed else
                        "accepted" if revised.get("status") == "eligible" else "rejected",
                    "score": None, "assessment": "not_assessed" if feedback_unassessed else "ordinary_multiturn_checks",
                    "original_reason": original.get("reason"),
                    "history": [{"action": "reuse_first_native_answer_for_diagnostic_continuation" if reused
                        else "regenerate_first_native_answer_with_system_notes" if feedback_unassessed and "review_guidance" in native
                        else "repair_first_native_answer_with_tool_feedback" if feedback_unassessed
                        else "repair_first_native_answer_then_continue",
                        "parent_sha256": digest(original)}],
                    "candidate_sha256": candidate_hash,
                    "config_sha256": digest(config)}
                revised["_review_target"] = target
            return rows
        row = _manual_patch(target, original, item)
        if item.get("checkpoint_context"):
            if not self._port.authenticated_revision:
                raise ValueError("checkpoint_review_parent_not_authenticated")
            row["checkpoint_context"] = deepcopy(item["checkpoint_context"])
            row.update(deepcopy(item["checkpoint_context"]["author_control"]))
            if self.recipe.get("revision_recheck_version") == 1:
                from ..domain.reviewed_failure import validate_reviewed_failure_pair
                # Restore candidacy for comparison only. The original tie stays
                # sealed, and review_preference_once still requires a new verdict.
                if (target != "dpo" or row.get("reason") not in {"preference_tie", "preference_review_invalid"}
                        or row.get("status") != "quarantined" or row["checkpoint_context"]["version"] != 2
                        or self.recipe.get("preference_review_version") != 1
                        or self.recipe.get("review_advisory_policy_version") != 1
                        or row.get("preference_negative_source", {}).get("version") != 3
                        or not validate_reviewed_failure_pair(row, recipe=self.recipe)):
                    raise ValueError("invalid_revision_recheck")
                row.pop("reason")
                row["status"] = "eligible"
        if self.recipe.get("review_advisory_policy_version") == 1 and config["mode"] == "auto":
            if target in PREFERENCE_TARGETS and self.recipe.get("preference_review_version") == 1:
                from .review_preference_view import review_preference_once
                return review_preference_once(self._port, self.recipe, config, row, item.get("instruction", ""))
            from .release_advisory_candidate import ReleaseAdvisoryCandidate
            return ReleaseAdvisoryCandidate(self._port, config).execute(target, row)
        if item.get("revision_context"):
            row["revision_context"] = deepcopy(item["revision_context"])
            row["id"] = repaired_candidate_identity(self._port.run_id, target, row, item["revision_context"],
                format_lineage=(self.recipe.get("training_format_lineage_version") == 1
                                and self._port.authenticated_revision))
            if row.get("qa_contract"):
                row["qa_contract"] = deepcopy(row["qa_contract"])
                row["qa_contract"]["revision_context"] = deepcopy(item["revision_context"])
        instruction = item.get("instruction", "")
        receipt = {"mode": config["mode"], "status": "pending", "score": None,
                   "attempts": 0, "history": [], "node": "review", "score_threshold": config["score_threshold"]}
        row["review_repair"] = receipt
        evidence = self._port.evidence(row)
        issue = _payload_issue(target, row)
        if canonical(_immutable_tool_facts(row)) != canonical(_immutable_tool_facts(original)):
            issue = "review_repair_tool_facts_changed"
        # An explicit correction cannot rehabilitate forged trajectories or
        # missing facts by changing the text. These require new verified input.
        blocked = any(token in original.get("reason", "") for token in (
            "source_snapshot", "tool_error", "simulated_tool", "unverified", "trajectory", "orphan_tool", "missing_tool"))
        if ((issue in {"training_surface_hidden_source_reference", "training_surface_internal_process_reference"}
                or self.recipe.get("knowledge_application_voice_version") == 3
                and issue == "training_surface_knowledge_source_narration")
                and config["mode"] == "auto" and config["max_rounds"] > 0
                and (self.recipe.get("reasoning_revision_protocol_version") == 1
                     or item.get("revision_context") and self._port.authenticated_revision)
                and evidence is not None and not blocked):
            # This selected parent has already been authenticated as an
            # explicit correction. A leaked old body is editable input, not
            # an approval: repair and final surface checks must still pass.
            receipt["initial_surface_issue"] = issue
            issue = None
        if issue or blocked or evidence is None:
            receipt.update(status="rejected", reason=issue or "review_repair_source_evidence_unavailable")
            row.update(status="quarantined", reason=receipt["reason"])
        elif config["mode"] == "human":
            if "score" not in item:
                receipt.update(status="waiting_manual_review", reason="manual_review_required")
                row.update(status="quarantined", reason="manual_review_required")
            else:
                score = item["score"]
                keep = item["approved"] and score >= config["score_threshold"]
                if target == "rlaif" and (rlaif_feedback_issue(row)
                        or canonical(self._port.payload(target, row)) != canonical(self._port.payload(target, original))):
                    keep = False
                    receipt["reason"] = "manual_rlaif_change_requires_ai_review"
                receipt.update(status="accepted" if keep else "rejected", score=score,
                    approved=item["approved"], reason=receipt.get("reason") or instruction or "manual_review_submitted")
                row.update(status="eligible" if keep else "quarantined")
                if keep:
                    row.pop("reason", None)
                else:
                    row["reason"] = receipt["reason"] if receipt["reason"] == "manual_rlaif_change_requires_ai_review" else "manual_review_rejected"
        else:
            row, receipt = self._review_automatically(target, original, row, evidence, instruction, item, config, receipt)
        if item.get("checkpoint_context"):
            issues = (original.get("native_generation") or {}).get("issues", [])
            if issues:
                # A new score cannot remove a known generation defect from an
                # unchanged, explicitly review-only checkpoint selection.
                receipt["preserved_generation_issues"] = deepcopy(issues)
                if row.get("status") == "eligible":
                    receipt.update(semantic_status=receipt["status"], status="waiting_manual_review",
                                   reason="checkpoint_generation_issues_unresolved")
                    row.update(status="quarantined", reason=original.get("reason")
                               or "checkpoint_generation_issues_unresolved")
        if target == "cot" and receipt["status"] == "accepted" and row["status"] == "eligible":
            row.update(self._port.independent_cot_assessment(row, human=config["mode"] == "human"))
        # Binding the receipt to exactly the content that was assessed prevents
        # cached/manual approval from being reused after another content edit.
        try:
            receipt["candidate_sha256"] = digest(self._port.payload(target, row))
        except (ValueError, KeyError, TypeError):
            receipt["candidate_sha256"] = None
        receipt["config_sha256"] = digest(config)
        row["_review_target"] = target
        return [row]

    def _review_automatically(self, target, original, row, evidence, instruction, item, config, receipt):
        check = None
        audit_enabled = (type(self.recipe.get("reasoning_distillation_audit_version")) is int
            and self.recipe["reasoning_distillation_audit_version"] == 1
            and bool(_authored_warmup_requirements(self.recipe, target, row)))
        assessed_candidates = []
        # Each entry belongs to this one item's fixed evidence, prompt and
        # instruction. A repair that returns to an already rejected body
        # has made no progress; another paid score cannot add new evidence.
        scored_candidates = {}
        score_fields = ("preference", "rlaif", "learner_context_check")
        contrastive = target in PREFERENCE_TARGETS and self.recipe.get("preference_design_version") in {1, 2, 3}
        if contrastive:
            score_fields += ("preference_assessment",)
        if self.recipe.get("claim_review_protocol_version") in {1, 2}:
            score_fields += ("claim_review", "reasoning_assessment_method", "reasoning_assessment_reference")
            if self.recipe.get("claim_refutation_release_version") == 1:
                score_fields += ("claim_release_decision",)
        elif audit_enabled:
            score_fields += ("reasoning_assessment_method", "reasoning_assessment_reference")
        force_repair = bool(item.get("revision_context")) and config["max_rounds"] > 0 and not contrastive
        if self.recipe.get("review_reference_reassessment_version") == 1 and config.get("reference_sources"):
            # Newly supplied verified facts may resolve an old uncertainty
            # without changing a single character of the training record.
            force_repair = False
        pair_scope = (digest({"candidate": self._port.payload(target, row), "evidence": evidence,
            "instruction": instruction, "design": self.recipe.get("preference_design"),
            "requirements": (row.get("revision_context") or {}).get("design_requirements", {})}) if contrastive else None)
        candidate_limit = config["max_rounds"] if force_repair else config["max_rounds"] + 1
        for attempt in range(candidate_limit):
            key = [row["id"], target, "review_repair", attempt]
            if contrastive:
                key = [row["id"], "shared_preference_v1", pair_scope, attempt]
            if force_repair or attempt:
                from lib.contexts.workflows.contracts import investigation_feedback
                row, issue = self._port.repair(target, row, evidence, key,
                    investigation_feedback(check or original.get("review_repair", {}).get("verdict") or original.get("judge")
                        or {"reason": instruction or original.get("reason", "")}), instruction)
                receipt = row["review_repair"]
                receipt["attempts"] += 1
                if issue:
                    receipt["history"].append({"attempt": attempt, "repair_issue": issue})
                    check = {"reason": issue}
                    force_repair = False
                    continue
            candidate_hash = digest(self._port.payload(target, row))
            if candidate_hash in scored_candidates:
                check, score_metadata = scored_candidates[candidate_hash]
                for field in score_fields:
                    row.pop(field, None)
                row.update(deepcopy(score_metadata))
                score = min(check["scores"].values()) / 5
                receipt["history"].append({"attempt": attempt, "score": score,
                    "status": "rejected", "verdict": deepcopy(check),
                    "reused_assessment": True, "repair_issue": "review_repair_repeated_candidate"})
                receipt.update(status="rejected", score=score, verdict=deepcopy(check),
                    reason=check["reason"], stop_reason="review_repair_repeated_candidate")
                row.update(status="quarantined", reason="review_repair_exhausted")
                break
            check = self._port.score(target, row, evidence, key, instruction)
            checklist_config = self.recipe.get("node_generation", {}).get("cot", {}).get("self_check")
            if target == "cot" and checklist_config and checklist_config["version"] != 7 and accepted(check):
                from lib.contexts.workflows.contracts import checklist_bound_to_record
                saved = row.get("reasoning_checklist")
                if (not isinstance(saved, dict) or not checklist_bound_to_record(row, saved)
                        or saved.get("version") != checklist_config["version"]
                        or saved.get("rules") != checklist_config["rules"] or self._port.authenticated_revision):
                    saved = self._port.check_reasoning(row, evidence, key, checklist_config)
                    row["reasoning_checklist"] = deepcopy(saved)
                if not saved.get("passed"):
                    # Preserve the raw model score and verdict. The combined
                    # admission decision fails on a separate, evidenced rule.
                    check = {**check, "quality_verdict": deepcopy(check), "keep": False,
                        "reason": "reasoning_checklist_failed", "reasoning_checklist": deepcopy(saved)}
            if audit_enabled:
                from lib.domain.reasoning_candidates import assessment_from_verdict
                payload = deepcopy(self._port.payload(target, row))
                assessment_reference = row.get("reasoning_assessment_reference",
                    {"kind": "supplied_review_verdict", "attempt_key": key})
                if row.get("reasoning_assessment_method") == "llm_claim_review":
                    # Full per-turn checkpoint keys live in the separately
                    # authenticated claim receipt; a bounded reference must
                    # not truncate them or exceed the historic ref limit.
                    assessment_reference = {"kind": "llm_claim_review",
                        "reference_sha256": digest(assessment_reference),
                        "claim_review_sha256": digest(row["claim_review"])}
                assessment = assessment_from_verdict(payload, check,
                    evidence_ref=canonical({"assessment": assessment_reference,
                        "source_sha256": digest(evidence)}),
                    score_threshold=config["score_threshold"],
                    method=row.get("reasoning_assessment_method", "llm_review"),
                    **({"claim_review": row["claim_review"]}
                       if row.get("reasoning_assessment_method") == "llm_claim_review" else {}))
                assessed_candidates.append({"candidate": payload, "assessment": assessment})
            scored_candidates[candidate_hash] = (deepcopy(check),
                {field: deepcopy(row[field]) for field in score_fields if field in row})
            score = min(check["scores"].values()) / 5
            keep = accepted(check) and score >= config["score_threshold"]
            if target in PREFERENCE_TARGETS and preference_score_issue(row):
                keep = False
            receipt["history"].append({"attempt": attempt, "score": score,
                "status": "accepted" if keep else "rejected", "verdict": deepcopy(check),
                **({"claim_release_decision": deepcopy(row["claim_release_decision"])}
                   if self.recipe.get("claim_refutation_release_version") == 1
                   and "claim_release_decision" in row else {})})
            receipt.update(score=score, verdict=deepcopy(check), reason=check["reason"])
            # Only the investigation used by this decision may pause repair.
            # An older incomplete audit cannot mask a newly established defect.
            investigation = check.get("reasoning_checklist", {})
            if (target == "cot" and investigation.get("version") in (3, 4, 5, 6)
                    and not investigation.get("passed")
                    and investigation.get("issue") != "reasoning_agent_found_gap"):
                # Incomplete investigation is not evidence that the candidate is wrong.
                # Keep the original body and paid evidence instead of buying a rewrite.
                receipt.update(status="waiting_manual_review", reason="reasoning_agent_incomplete",
                               stop_reason="reasoning_agent_incomplete")
                receipt["history"][-1]["status"] = "waiting_manual_review"
                row.update(status="quarantined", reason="reasoning_agent_incomplete")
                break
            force_repair = False
            from ..domain.consolidated_claim_review import resolved_claim_assessments
            if (self.recipe.get("claim_review_condition_contract_version") == 1
                    and (any(entry.get("condition_guard", {}).get("needs_review")
                        for entry in resolved_claim_assessments(row.get("claim_review", {})))
                        or contrastive and row.get("preference_assessment", {}).get("stop_reason") == "condition_support_pending_review")):
                # Missing support is not an error verdict. Keep the body
                # and raw scores; don't pay for speculative auto-rewrites.
                receipt.update(status="waiting_manual_review", reason="condition_support_pending_review",
                               stop_reason="condition_support_pending_review")
                receipt["history"][-1]["status"] = "waiting_manual_review"
                row.update(status="quarantined", reason="condition_support_pending_review")
                break
            if keep:
                receipt["status"] = "accepted"
                row.update(status="eligible", judge=deepcopy(check))
                row.pop("reason", None)
                if receipt["attempts"] > 0:
                    self._port.record_revision_style(target, original, row)
                break
        else:
            receipt["status"] = "rejected"
            row.update(status="quarantined", reason="review_repair_exhausted")
        if audit_enabled:
            from lib.domain.reasoning_candidates import select_reasoning_candidate
            selection = select_reasoning_candidate(assessed_candidates,
                {"candidate_limit": candidate_limit})
            # The existing score/repair node owns retries and early stopping.
            # Keep every assessed body, not just the last verdict. These
            # are feedback-conditioned revisions, not IID samples or RL.
            if ((selection["status"] == "accepted") != (receipt["status"] == "accepted")):
                raise ValueError("reasoning_distillation_selection_mismatch")
            selected = selection.pop("candidate")
            if selected is not None and digest(selected) != digest(self._port.payload(target, row)):
                raise ValueError("reasoning_distillation_selected_body_mismatch")
            selection.update(candidate_policy="bounded_feedback_revisions",
                training_method="supervised_distillation_data_only",
                stop_reason=receipt.get("stop_reason") or (
                    "first_passing_candidate" if selected is not None else "review_limit_reached"),
                final_candidate_sha256=digest(self._port.payload(target, row)),
                final_status=receipt["status"])
            selection["selection_status"] = selection["status"]
            selection["unused_assessment_slots"] = selection["remaining"]
            selection["remaining"] = 0  # This review invocation has stopped.
            selection["repair_attempts_consumed"] = receipt["attempts"]
            selection["status"] = ("accepted" if selected is not None else
                "waiting_manual_review" if receipt["status"] == "waiting_manual_review" else
                "rejected" if receipt.get("stop_reason") else "exhausted")
            if original.get("reasoning_distillation"):
                selection["parent_audit_sha256"] = digest(original["reasoning_distillation"])
            row["reasoning_distillation"] = selection
        return row, receipt
