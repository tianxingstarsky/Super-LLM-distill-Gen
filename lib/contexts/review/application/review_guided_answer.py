"""Run the configured review policy and bind each decision to the draft actually inspected."""
from copy import deepcopy

from lib.contexts.workflows.contracts import review_answer_passages, routed_reading_excerpt
from lib.domain.learner_context import learner_messages
from lib.prompts.answer_delivery import revision_context
from lib.domain.workflow_quality import canonical, conversation_issue, text_issue
from ..domain.candidate_content import candidate_digest as digest
from ..domain.answer_delivery import delivery_feedback
from ..domain.document_revision import (
    UNREVIEWED, guided_publication_valid, revision_receipt, section_assignments, verified_document_changes,
)
from ..domain.reading_restore import restore_reading_draft, undo_editor_revision
from ..domain.guided_review import (
    admission_grade, answer_positions, can_edit_document_fragment, document_correction_requested, document_edits,
    single_document_review,
    next_hint, passes, returned_reading_scope,
    draft_was_revised, joint_delivery, resolved_author_objection, review_score, same_assignment, unchanged_task,
)
from ..domain.reading_commands import editor_access, editor_action_allowed, reading_protocol


def _before_surface_repair(target, row):
    """Reconstruct one comparison copy from verified edits, including any reused SFT opening."""
    messages = row["messages"]
    previous = messages.copy()
    multi = target == "multiturn"
    sources = row.get("turn_reviews", ()) if multi else (row,)
    for source in sources:
        repair = (source.get("native_generation") or {}).get("surface_repair") or {}
        if repair.get("status") != "edited":
            continue
        index = source.get("end_message_index") if multi else len(messages) - 1
        original = repair.get("original")
        if (type(index) is int and 0 <= index < len(messages) and messages[index].get("role") == "assistant"
                and not messages[index].get("tool_calls") and repair.get("after_sha256") == digest(messages[index])
                and isinstance(original, dict) and original.get("role") == "assistant" and not original.get("tool_calls")
                and isinstance(original.get("content"), str) and isinstance(original.get("reasoning_content"), str)
                and repair.get("before_sha256") == digest(original)):
            previous[index] = original
    return previous if previous != messages else None


class ReviewGuidedAnswer:
    def __init__(self, port, recipe, config):
        self.port, self.recipe, self.config = port, recipe, config

    def execute(self, target, original):
        if original.get("status") != "eligible":
            return [{**original, "_review_target": target}]
        messages = original.get("messages")
        problem = conversation_issue(messages)
        paired = self.config.get("paired_answers") is True
        if not problem:
            indices = answer_positions(messages)
            if (not indices or indices[-1] != len(messages)-1
                    or any(text_issue(messages[i].get("reasoning_content"))
                           for i in (indices if paired or target == "multiturn" else indices[-1:]))):
                problem = "guided_native_response_incomplete"
        if problem:
            return [{**original, "_review_target": target, "status": "quarantined", "reason": problem}]
        payload = self.port.payload(target, original)
        # Revisions receive a fresh record ID. The operator is following the
        # original assignment, including any subsequent reviews of that draft.
        review_unit_id = original.get("id")
        if "guided_review" in original or "review_repair" in original:
            if not guided_publication_valid(original, payload, self.config):
                return [{**original, "_review_target": target, "status": "quarantined",
                         "reason": "guided_review_receipt_missing_or_changed"}]
            return [{**original, "_review_target": target}]
        evidence = self.port.evidence(original)
        goal = (self.recipe.get("production_lead") or {}).get("goal", {})
        teacher_receipt = before_python = None
        if goal.get("teacher_python", {}).get("version") == 2:
            checked = self.port.teacher_readback(target, original, evidence)
            teacher_receipt = {k: v for k, v in checked.items() if k != "record"}
            readback = teacher_receipt.get("readback") or {}
            if readback.get("status") == "not_applied":
                # Failed proposals stay in the teacher checkpoint, out of the review request.
                teacher_receipt["readback"] = {k: readback[k] for k in ("status", "reason", "before", "after")}
            elif readback.get("notes") and text_issue(readback["notes"]):
                teacher_receipt["readback"] = {k: v for k, v in readback.items() if k != "notes"}
            if "record" in checked:
                if not unchanged_task(original, checked["record"], indices[-1]):
                    raise ValueError("teacher_check_task_changed")
                before_python, original = original, checked["record"]
                payload = self.port.payload(target, original)
        allowed = evidence
        if self.recipe.get("reading_excerpt_policy_version") == 1:
            excerpt = routed_reading_excerpt(self.recipe, original.get("qa_contract"), learner_messages(target, payload))
            if excerpt is not None:
                allowed = {"teacher_evidence": excerpt}
        history, hints, seen = [], [], set()
        current = original
        single = single_document_review(self.config, original)
        limit = self.config["guided_rounds"]
        editor = reading_protocol(self.config, target, original) == 2
        # A last local write has its own read-only inspection. It cannot
        # commission another author or buy an open-ended series of repairs.
        last_check = limit + int(editor and limit > 0)
        for step in range(last_check + 1):
            seen.add(digest(payload))
            visual = bool(self.recipe.get("visual_review") and current.get("images"))
            context = {}
            if history and (editor or visual or goal.get("conversation", {}).get("version") == 2):
                context["prior_attempts"] = history
            elif not goal and not visual and self.recipe["guided_review"].get("evidence_check"):
                # Compare the drafts without carrying forward an earlier grade, critique or hint.
                previous = history[-1]["payload"]["messages"] if history else _before_surface_repair(target, current)
                if previous:
                    context["previous_messages"] = previous
            observed = self.port.review_once(target, current, evidence, "guided_review_v1",
                review_unit_id=review_unit_id,
                **({"teacher_receipt": teacher_receipt} if not history and teacher_receipt else {}), **context)
            reassign = bool(history and history[-1].get("scope_return"))
            passed = passes(observed, self.config, payload) and (
                not reassign or resolved_author_objection(history[-1], observed, payload))
            entry = {"payload": payload, "observation": observed}
            history.append(entry)
            feedback = observed
            action = observed.get("action") if self.config.get("goal_review") else None
            # On images a correct rationale can mask a contradictory number
            # in the visible answer. Even an explicit release needs that view.
            if paired and not single and passed and (action != "release" or visual):
                delivery = joint_delivery(observed, payload)
                if delivery is None:
                    revisit = visual or any(a.get("delivery", {}).get("independent_basis") for a in history[:-1])
                    delivery = self.port.review_once(target, current, evidence, "answer_delivery_v1",
                        **({"prior_attempts": history[:-1]} if revisit and step else {}))
                entry["delivery"] = delivery
                passed = delivery.get("status") == "observed" and delivery.get("passed") is True
                if not passed and delivery.get("status") == "observed":
                    feedback = delivery_feedback(delivery, payload,
                        retain_by_id=self.recipe["guided_review"].get("delivery_version") == "answer-delivery/3")
            receipt = self._receipt(payload, observed, passed, step)
            if "delivery" in entry and not passed:
                receipt["review_status"] = "delivery_" + (
                    "rejected" if delivery["status"] == "observed" else delivery["status"])
            subject = {**current, "review_observation": observed, "review_repair": receipt,
                       "status": "eligible" if passed else "quarantined"}
            if not passed:
                subject["reason"] = "guided_review_" + receipt["review_status"]
            # The draft observation is saved before the final audit exists. Keep
            # its own delivery evidence separate from the lead's verdict.
            entry["experience"] = self.port.record_advisory_observation(target,
                {**subject, "delivery_observation": entry["delivery"]} if "delivery" in entry else subject)
            if observed.get("status") != "observed":
                stop = "review_" + observed["status"]
                break
            if (observed.get("memory_proposal") or {}).get("status") == "proposed" and (
                    "editor_command" in observed["verdict"]):
                entry["memory"] = self.port.record_review_memory(target, current, observed)
            if action == "hold":
                stop = "goal_held"
                break
            if reassign and not passed and action != "repair":
                stop = "scope_unresolved"
                break
            if ("editor_command" not in observed["verdict"] and (passed or not observed["verdict"]["keep"])
                    and receipt.get("grade") != "B"):
                # Unsupported approval is an audit event, not a positive example.
                entry["memory"] = self.port.record_review_memory(target, current, observed)
            if passed:
                stop = "accepted"
                break
            if "delivery" in entry and delivery["status"] != "observed":
                stop = receipt["review_status"]
                break
            if feedback["verdict"]["keep"] and not (single and document_correction_requested(feedback)):
                stop = "approval_not_supported"
                break
            if step == last_check:
                stop = "round_limit"
                break
            if editor and not editor_action_allowed(editor_access(limit, step), observed["raw_response"]["command"]):
                stop = "editor_action_unavailable"
                break
            restore, jobs = None, []
            if action == "restore":
                if target == "sft":
                    restore = (undo_editor_revision(history[-2], payload["messages"][-1], observed) if step
                               else restore_reading_draft(current, payload["messages"][-1], observed))
                if not restore:
                    stop = "reading_draft_change_mismatch"
                    break
                hint = {"turn": len(indices), "index": indices[-1], "restore": restore["passage_edit"]["restore"]}
            else:
                reading = goal.get("reading_composition") or {}
                available = allowed
                passages = ()
                if visual and (read := observed.get("independent_image_read")):
                    available = {"teacher_evidence": "\n".join([read["observations"], read["limits"]])}
                elif (anchor := feedback["focus"]["anchor"]) and anchor not in ((allowed or {}).get("teacher_evidence") or ""):
                    # A later lookup cannot authorize feedback to the author of an earlier answer.
                    passages = review_answer_passages(self.recipe, target, current, allowed)
                    for item in passages:
                        if feedback["focus"]["turn"] in item["turns"] and anchor in item["text"]:
                            available = {"teacher_evidence": item["text"]}
                            break
                hint = next_hint(target, current, feedback, available,
                                 numbered=reading.get("numbered_direct_edit") == 1,
                                 facts=(self.recipe.get("open_qa") or {}).get("facts", "") if paired else "")
                if single and document_edits(feedback):
                    jobs = section_assignments(target, current, feedback, allowed, passages=passages)
                    if not jobs and (feedback.get("response_details") or {}).get("document_tool_history"):
                        # A verified reviewer lookup is new evidence for the author,
                        # independent of any lookups in later dialogue turns.
                        citation = self.port.verified_review_passage(current, feedback, allowed)
                        if citation:
                            request = {**feedback, "focus": {**feedback["focus"], "anchor": citation["text"]}}
                            jobs = section_assignments(target, current, request, {"teacher_evidence": citation["text"]})
                            for job in jobs:
                                if job["turn"] == feedback["focus"]["turn"]:
                                    job["review_lookup"] = citation
                                    job.setdefault("guidance", []).append("请核对本次查阅的同源原文 " + citation["text"])
                    if jobs and all(self.port.supports_document_edit(target, current, job["turn"]) for job in jobs):
                        hint = next(job for job in jobs if job["turn"] == feedback["focus"]["turn"])
                    elif (not jobs or len(jobs) > 1 or self.config.get("document_preview_version")
                          or not feedback["task_notes"]):
                        stop = "passage_revision_unavailable"
                        break
                    else:
                        jobs = []
            if not hint:
                stop = "unsubstantiated_guidance"
                break
            if (goal.get("preservation") and action == "repair" and isinstance(hint["preserve"], str)
                    and hint["preserve"].strip()):
                hint["passage"] = feedback["focus"]["defect"]
            elif single and (self.recipe["guided_review"].get("evidence_check") or {}).get("document_repair"):
                # Send the authenticated selection to the original author. A short
                # answer with no surrounding text still needs a turn replacement.
                quote = hint.get("reconsider")
                turn = current["messages"][hint["index"]]
                if (can_edit_document_fragment(turn, quote)
                        and self.port.supports_document_edit(target, current, hint["turn"])):
                    hint.update(passage=quote, document_edit=True)
            elif feedback.get("response_details", {}).get("reading_selection"):
                # A sentence selection never delegates a full rewrite.
                stop = "unsubstantiated_guidance"
                break
            if reassign and ("passage" not in hint or same_assignment(history[-2]["hint"], hint)):
                stop = "assignment_not_changed"
                break
            if hint in hints:
                stop = "repeated_guidance"
                break
            entry["hint"] = hint
            hints.append(hint)
            support = [a["hint"] for a in history if not a.get("scope_return") and "restore" not in a["hint"]
                       and a["hint"]["index"] == hint["index"]]
            instruction = self.recipe["guided_review"]["author"] + "\n"
            if visual and (read := observed.get("independent_image_read")):
                # The writer of an earlier turn must not see the rejected answer,
                # its critique or later questions. Remeasure against the original.
                keep = [{k: v for k, v in item.items() if k != "reconsider"} for item in support]
                visual_policy = self.recipe["visual_review"]
                if visual_policy.get("author_evidence") == "landmarks":
                    # A blind visual read can itself be the source of a defect.
                    # Keep it in the audit, never present it as the writer's own finding.
                    instruction += visual_policy["author"]
                    if read.get("landmarks"):
                        instruction += "\n" + canonical({"landmarks": read["landmarks"]})
                    instruction += "\n" + revision_context(keep)
                else:
                    instruction += revision_context(keep)
                    if len(keep) > 1:
                        instruction += ("\n同一处读数有分歧时，以图像、刻度和可复算的关系核对最新意见。"
                                        "下方初读和早先建议可能有误，先前误读推导出的解释也要一并复核。")
                    instruction += "\n" + visual_policy.get("author", "") + "\n" + canonical(
                        {key: read[key] for key in ("observations", "limits", "landmarks")})
            else:
                instruction += revision_context(support) if paired else canonical(support)
            try:
                if target == "sft":
                    signal = {"guided_instruction": instruction, "review_sha256": digest(entry.get("delivery", observed))}
                    if restore:
                        signal["draft_restore"] = restore
                        signal["current_id"] = current["id"]
                    elif "passage" in hint:
                        signal["passage_hint"] = hint
                        signal["current_message"] = current["messages"][hint["index"]]
                        signal["current_id"] = current["id"]
                        signal["reasoning_origin"] = current.get("reasoning_origin")
                    # A prior full re-answer owns a new author session. Local edits must continue that version.
                    owner = current if "passage" in hint and goal.get("source_editor", {}).get("version") == 2 else original
                    replacement = self.port.optimize_native_sft(owner, evidence, signal, entry.get("memory"))
                elif jobs:
                    replacement = self._revise_sections(current, jobs)
                else:
                    replacement = self.port.optimize_native_dialogue(current, hint, instruction)
            except ValueError as error:
                if str(error) not in {"native_sft_optimization_author_session_required",
                                     "native_sft_optimization_author_changed"}:
                    raise
                stop = str(error)
                break
            entry["revision"] = {k: v for k, v in replacement.items() if k != "record"}
            updated = replacement.get("record")
            matches = (verified_document_changes(current, updated, observed, replacement["turn_edits"])
                       if "turn_edits" in replacement else unchanged_task(current, updated, hint["index"]))
            if not matches:
                stop = replacement.get("issue") or "incomplete_or_changed_task"
                if updated:
                    entry["failed_revision"] = updated
                note = (goal.get("reading_composition") or {}).get("scope_return")
                if (not updated and target == "sft" and note and step + 1 < self.config["guided_rounds"]
                        and not any(a.get("scope_return") for a in history) and returned_reading_scope(entry)):
                    reference = goal["reading_composition"].get("reference_editor") or {}
                    if reference.get("scope_review") == 2 and stop == "author_deferred":
                        entry["scope_review"] = 2
                        note = reference["objection"]
                    entry["scope_return"] = note
                    continue
                break
            revised = self.port.payload(target, updated)
            if digest(revised) in seen and not (restore and observed["raw_response"].get("command") == "rollback"):
                stop = "repeated_body"
                break
            current, payload = updated, revised
            if single:
                stop = UNREVIEWED
                break

        archive = {"record": deepcopy(original), "payload": history[0]["payload"],
                   "observation": history[0]["observation"], "memory_receipt": history[0].get("memory"),
                   "derived_snapshot": history[0].get("revision", {}).get("derived_snapshot")}
        if before_python is not None:
            archive["before_python"] = before_python
        audit = {"version": 2 if paired else 1, "attempts": history, "stop": stop, "target": target,
                 "archive_sha256": digest(archive)}
        row = {**subject, "_review_target": target, "guided_review": audit, "reviewed_first_draft": archive,
               "experience_observation": entry["experience"],
               "semantic_status": "model_assessed" if observed.get("status") == "observed" else "not_assessed",
               "review_repair": {**receipt, "guided_sha256": digest(audit)}}
        if stop == UNREVIEWED:
            receipt = revision_receipt(payload, audit, self.config)
            row = {**current, "_review_target": target, "guided_review": audit, "reviewed_first_draft": archive,
                   "semantic_status": UNREVIEWED, "review_repair": receipt}
            row.pop("review_observation", None)
        elif not passed:
            row["reason"] = "guided_review_" + stop
        if target == "multiturn":
            row["dialogue_progress"] = {**row.get("dialogue_progress", {}), "training_admission": row["status"]}
            row["multiturn_advisory_review"] = {**row.get("multiturn_advisory_review", {}),
                "status": receipt["status"], "model_called": bool(observed.get("checkpoint")),
                "review_status": receipt["review_status"]}
        if target == "sft":
            row["native_sft_review_evolution"] = {
                "version": 2, "candidate_sha256": digest(payload), "archive_sha256": digest(archive),
                "first_draft_candidate_sha256": digest(archive["payload"]),
                "action": ("revised" if stop == UNREVIEWED or draft_was_revised(history) else "accepted")
                          if passed or stop == UNREVIEWED else "not_optimized",
                "issue": None if passed or stop == UNREVIEWED else stop}
        if stop == UNREVIEWED and not guided_publication_valid(row, payload, self.config):
            row.update(status="quarantined", reason="guided_review_receipt_missing_or_changed")
        return [row]

    def _revise_sections(self, current, jobs):
        """Keep each author's tool conversation separate. Publish only the complete set."""
        edits = []
        for job in jobs:
            replacement = self.port.optimize_native_dialogue(current, job, canonical(job))
            updated = replacement.get("record")
            if not unchanged_task(current, updated, job["index"]) or not replacement.get("passage_edit"):
                return {**replacement, "record": None, "partial_edits": edits}
            edits.append({"turn": job["turn"], "passage_edit": replacement["passage_edit"],
                          "author_note": replacement.get("author_note", "")})
            current = updated
        return {"record": current, "turn_edits": edits}

    def _receipt(self, payload, observed, passed, step):
        check = observed.get("verdict")
        status = ("accepted" if passed else "rejected") if check else "not_assessed"
        grade = admission_grade(check, self.config) if passed and self.config.get("admission_version") else None
        return {"mode": "auto", "node": "review", "status": status, "attempts": step,
                "review_status": "accepted_with_caveat" if grade == "B" else status if check else observed["status"],
                **({"grade": grade} if grade else {}), "assessment": "guided_review",
                "candidate_sha256": digest(payload), "observation_sha256": digest(observed),
                "config_sha256": digest(self.config), "history": [],
                **({"verdict": check, "score": review_score(check)} if check else {})}
