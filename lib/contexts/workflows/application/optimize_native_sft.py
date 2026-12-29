"""Generate one same-task native replacement from a saved review observation."""
from copy import deepcopy
from functools import partial
import json

from lib.contexts.review.contracts import (
    review_evolution_step_snapshot, review_evolution_system_instruction,
)
from lib.contexts.models.contracts import (
    BudgetExceeded, ModelOutputLimitError, ModelQueueTimeout, ModelRequestError, ModelStreamError,
)
from ..domain.dialogue import dialogue_answer_issue, dialogue_digest
from ..domain.generation import directed_sft_instruction
from ..domain.generation_control import generation_controls_metadata
from ..domain.native_answer_examples import dialogue_revision_recipe, dialogue_turn_audit
from ..domain.native_sft_optimization import native_sft_optimization_input
from ..domain.passage_revision import (
    LinkedPassageScopeConflict, apply_document_edit, apply_passage, apply_selected_passage,
    passage_tool, prepare_document_edit, prepare_passage,
)
from ..domain.planned_sft_reanswer import authenticated_teacher_text
from ..domain.reading_composition import reading_replacement
from .native_generation import generate_native_turn
from .preview_document_edit import confirmed_answer_changes, preview_document_edit


def _restore_author_turn(messages, session, native, policy):
    """Keep a lead-edited working copy separate from the provider's own response."""
    if submission := session.get("reading_submission"):
        index = len(session["messages"])
        pair = messages[index]
        payload = {"current": {"reasoning": pair["reasoning_content"], "answer": pair["content"]}}
        messages[index:index + 1] = [deepcopy(submission), {
            "role": "tool", "tool_call_id": submission["tool_calls"][0]["id"],
            "content": json.dumps(payload, ensure_ascii=False)}]
        return
    receipt = native.get("source_edit") or {}
    if receipt.get("version") != 2:
        return
    index = len(session["messages"])
    current = messages[index]
    if current == receipt["original"]:
        return
    draft = {"reasoning": current["reasoning_content"], "answer": current["content"]}
    messages[index] = deepcopy(receipt["original"])
    messages.insert(index + 1, {"role": "system", "content":
        policy["working_copy"] + "\n" + json.dumps(draft, ensure_ascii=False)})


class OptimizeNativeSft:
    def __init__(self, port, recipe, run_id):
        self.port, self.recipe, self.run_id = port, recipe, run_id

    def apply_teacher_edit(self, target, original, evidence, edit):
        """Recheck the author's last turn locally, before any review or repair is counted."""
        prefix, current = original["messages"][:-1], original["messages"][-1]
        if edit["passage_edit"]["before"] != dialogue_digest(current):
            return {"issue": "teacher_edit_draft_changed"}
        if target == "multiturn":
            if issue := dialogue_answer_issue(edit["answer"]):
                return {"issue": issue}
            reviews = original["turn_reviews"]
            turn = len(reviews)
            if (not turn or reviews[-1]["turn"] != turn or reviews[-1]["end_message_index"] != len(prefix)):
                return {"issue": "guided_dialogue_turn_unbound"}
            provided = reviews[-1]["provided_source_context"]
            unit, source, policy = self._dialogue_turn_inputs(original, turn)
        elif target == "sft":
            unit = original["source_context"]
            provided = original["provided_source_context"]
            policy = None
            if provided["scope"] == "learner_dialogue_only":
                source = ""
            elif provided["scope"] == "prepared_source" and not unit.get("source_context_pack"):
                source = unit.get("text", "")
            else:
                source = authenticated_teacher_text(original, evidence, recipe=self.recipe)
        else:
            return {"issue": "teacher_edit_target_unsupported"}
        native = generate_native_turn(self.port, self.recipe, stage=target, unit=unit,
            messages=prefix, style=original.get("generation_style"), source_text=source,
            source_scope=provided["scope"], response_policy=policy, authored_edit=edit, draft=True)
        if native.get("status") != "eligible":
            return {"issue": native["reason"]}
        if (native["messages"][:-1] != prefix or native["provided_source_context"] != provided
                or dialogue_digest(native["messages"][-1]) != edit["passage_edit"]["after"]):
            return {"issue": "teacher_edit_context_changed"}
        row = deepcopy(original)
        if target == "multiturn":
            _replace_dialogue_turn(row, turn, native)
        else:
            for key in ("messages", "reasoning", "answer", "reasoning_origin", "native_generation", "task_delivery"):
                row[key] = native[key]
        return {"record": row}

    def _edit_passage(self, identity, author, current, hint, *, earlier=()):
        """Continue the authenticated author, keeping tool deliberation out of both training channels."""
        native = author.get("native_generation", {})
        session = native.get("author_session")
        if not session and native.get("author_session_sha256"):
            session = self.port.recover_edit_session(author.get("reasoning_call") or {}, native["author_session_sha256"])
        if not session:
            return {"issue": "passage_author_session_missing"}
        if hint.get("document_edit"):
            settings = self.recipe["guided_review"]["evidence_check"]
            instruction = settings["document_repair"]
            try:
                if policy := settings.get("document_preview"):
                    edit = preview_document_edit(self.port, identity, session, current, hint,
                                                 instruction, policy, earlier)
                else:
                    channel, draft, messages, tool = prepare_document_edit(instruction, session, current, hint)
                    turn = self.port.edit_document([identity, dialogue_digest([instruction, tool])],
                                                   session, messages, tool, opening=hint["turn"] == 1)
                    edit = apply_document_edit(current, hint, turn, tool, channel, draft)
            except ValueError as error:
                return {"issue": "passage_revision_unavailable", "reason": str(error)}
            if edit.get("issue"):
                return edit
            edit["details"] = _edit_details(author, session)
            return edit
        goal = self.recipe["production_lead"]["goal"]
        skill = goal["preservation"]
        allow_expansion = goal.get("conversation", {}).get("tool_history") == 1
        try:
            reading = goal.get("reading_composition") or {}
            channel, messages = prepare_passage(skill, session, current, hint,
                                                linked_instruction=reading.get("linked_author"))
            replacement = hint.get("lead_replacement")
            if replacement and reading.get("reference_editor", {}).get("direct_edit") == 1:
                updated, change = apply_selected_passage(current, hint, channel, hint["passage"], replacement)
                return {"reasoning": updated["reasoning_content"], "answer": updated["content"],
                        "passage_edit": {"editor": "lead", "field": channel, "change": change,
                                         "before": dialogue_digest(current), "after": dialogue_digest(updated)},
                        "details": _edit_details(author, session)}
            _restore_author_turn(messages, session, native, goal.get("source_editor"))
            flat = reading.get("linked_format") == 2
            tool = passage_tool(allow_expansion=allow_expansion, related=hint.get("related"), flat=flat)
            instruction_id = (dialogue_digest(["linked_reading", reading["linked_repair"], reading["linked_author"]])
                              if hint.get("related") else skill["sha256"])
            composition = native.get("reading_composition") or {}
            report = reading.get("author_observation") if composition.get("version") == 2 else None
            if report:
                tool["function"]["parameters"]["properties"]["reason"]["description"] = report
                instruction_id = dialogue_digest([instruction_id, report])
            turn = self.port.edit_passage([identity, instruction_id], session, messages, tool)
            render = None
            if composition.get("version") == 2 and reading.get("linked_repair") == 1:
                render = partial(reading_replacement, passage=author["qa_contract"]["visible_context"],
                                 composition=composition)
            edit = apply_passage(current, hint, channel, turn, allow_expansion=allow_expansion, render=render,
                                 flat=flat, report_observation=bool(report),
                                 allow_answer_omission=render is not None and reading.get("answer_block_omission") == 1,
                                 linked_scope_return=render is not None and reading.get("linked_scope_return") == 1)
        except LinkedPassageScopeConflict as conflict:
            return {"issue": "linked_passage_scope_conflict", "reason": str(conflict), "conflicts": conflict.conflicts}
        except ValueError as error:
            return {"issue": "passage_revision_unavailable", "reason": str(error)}
        if edit.get("issue"):
            return edit
        if aside := turn["assistant"].get("content"):
            edit["author_note"] = aside
        edit["passage_edit"]["skill"] = instruction_id
        edit["details"] = _edit_details(author, session)
        return edit

    def _attempt_key(self, name, identity, hint):
        key = [name, identity]
        if hint and hint.get("document_edit"):
            settings = self.recipe["guided_review"]["evidence_check"]
            if policy := settings.get("document_preview"):
                key.append(dialogue_digest(["author_batch_v1", policy, settings["document_repair"], hint]))
        return key

    def execute(self, original, evidence, observation, memory_receipt):
        self.port.authorize_native_sft_optimization(original)
        prepared = native_sft_optimization_input(original, self.recipe, evidence)
        snapshot = review_evolution_step_snapshot(observation, self.recipe)
        identity = dialogue_digest([self.run_id, "native_sft_review_evolution_v1", original["id"],
            dialogue_digest(observation), dialogue_digest(memory_receipt)])

        def generate_once():
            try:
                edit = None
                if restored := observation.get("draft_restore"):
                    # The selected text is already authored. Reuse the generation checks
                    # and the actual tool session without asking the writer to copy it.
                    native = original["native_generation"]
                    edit = {**restored, "details": _edit_details(original, native.get("author_session"))}
                elif hint := observation.get("passage_hint"):
                    edit = self._edit_passage(identity, original, observation["current_message"], hint)
                    if edit.get("issue"):
                        return edit
                    edit["details"]["reasoning_origin"] = observation.get("reasoning_origin")
                row = generate_native_turn(self.port, self.recipe, stage="sft", unit=prepared["unit"],
                    messages=prepared["messages"], style=deepcopy(original.get("generation_style")),
                    source_text=prepared["source_text"], source_scope=prepared["source_scope"],
                    draft=bool(observation.get("guided_instruction")), guided_instruction=observation.get("guided_instruction"),
                    identity=identity, authored_edit=edit, instruction=(directed_sft_instruction(self.recipe, original["qa_contract"])
                        + "\n" + review_evolution_system_instruction(observation)))
            except (BudgetExceeded, ModelOutputLimitError, ModelQueueTimeout, ModelRequestError, ModelStreamError) as error:
                return {"record": None, "derived_snapshot": snapshot,
                    "issue": "native_sft_optimization_request_failed", "error_type": type(error).__name__}
            row.update({key: deepcopy(original[key]) for key in (
                "source_context", "qa_contract", "family_id", "source_name", "location",
                "source_location", "control_text_config", "control_text_node", "images") if key in original})
            if observation.get("guided_instruction") and "tools" in original and "tools" not in row:
                row["tools"] = deepcopy(original["tools"])
            if edit:
                row["parent_id"] = observation["current_id"]
                if ((restored or edit["passage_edit"].get("editor") == "lead")
                        and edit["passage_edit"]["field"] == "reasoning_content"):
                    row["reasoning_origin"] = "lead_passage_edit"
                if row.get("status") != "eligible":
                    return {"issue": row.get("reason"), "failed_revision": row, "passage_edit": edit["passage_edit"]}
            current = native_sft_optimization_input(row, self.recipe, evidence)
            return {"record": row, **(_edit_receipt(edit) if edit else {}),
                "task_identity": {"original": prepared["task_sha256"],
                "current": current["task_sha256"]}, "derived_snapshot": snapshot}

        key = self._attempt_key("native_sft_optimization_attempt_v1", identity, observation.get("passage_hint"))
        return self.port.checkpoint(key, generate_once)

    def _dialogue_turn_inputs(self, current, turn):
        unit = deepcopy(current["source_context"])
        style = current.get("generation_style")
        prepared = self.port.prepare_source(unit, style)
        source = prepared.evidence_text if prepared.evidence_text is not None else unit.get("text", "")
        contract = unit.get("qa_contract") or {}
        step = next((s for s in current.get("dialogue_steps", []) if s.get("turn") == turn), None)
        if turn > 1 and self.recipe.get("dialogue_style_context_version") == 1:
            unit.update({"dialogue_step": step, "dialogue_state": step.get("dialogue_state")}
                        if step else {"dialogue_contexts": []})
        policy = (step or {}).get("response_policy") if turn > 1 else contract.get("answer_policy")
        return unit, source, policy

    def revise_turn(self, current, hint, instruction):
        """Regenerate one answer from the original node, with no later dialogue in the request."""
        from lib.domain.human_augmentation import human_generation_instruction

        turn, index = hint["turn"], hint["index"]
        reviews = current["turn_reviews"]
        if (not 1 <= turn <= len(reviews) or reviews[turn-1].get("turn") != turn
                or reviews[turn-1].get("end_message_index") != index):
            return {"issue": "guided_dialogue_turn_unbound"}
        original = reviews[turn-1]
        unit, source, policy = self._dialogue_turn_inputs(current, turn)
        style = current.get("generation_style")
        contract = unit.get("qa_contract") or {}
        prefix = current["messages"][:index]
        identity = dialogue_digest([self.run_id, "guided_dialogue_turn_v1", current["id"],
                                    current["messages"], turn, instruction])
        key = self._attempt_key("guided_dialogue_turn_v1", identity, hint)
        earlier = []
        if hint.get("document_edit") and "passage" in hint:
            for number, prior in enumerate(reviews[:turn-1], 1):
                end = prior.get("end_message_index")
                if (prior.get("turn") != number or type(end) is not int or not 0 <= end < len(prefix)
                        or prefix[end].get("role") != "assistant"):
                    continue
                changes = confirmed_answer_changes(prior, prefix[end])
                if changes:
                    earlier.append({"turn": prior["turn"], "changes": changes})
            if any("ref" in change for item in earlier for change in item["changes"]):
                key.append(dialogue_digest(["numbered_answer_changes_v2", earlier]))

        def generate_once():
            try:
                recipe = dialogue_revision_recipe(self.recipe, hint)
                edit = None
                if "passage" in hint:
                    edit = self._edit_passage(identity, original, current["messages"][index], hint, earlier=earlier)
                    if edit.get("issue"):
                        return edit
                native = generate_native_turn(self.port, recipe, stage="multiturn", unit=unit,
                    messages=prefix, style=style, source_text=source, identity=identity, draft=True,
                    source_scope=original["provided_source_context"]["scope"], response_policy=policy, authored_edit=edit,
                    instruction="\n".join([self.recipe.get("qa_director", {}).get("answer_rules", ""),
                        human_generation_instruction(contract), instruction]))
            except (BudgetExceeded, ModelOutputLimitError, ModelQueueTimeout, ModelRequestError, ModelStreamError) as error:
                return {"issue": "guided_dialogue_request_failed", "error_type": type(error).__name__}
            if (native.get("status") != "eligible" or native["messages"][:-1] != prefix
                    or native["provided_source_context"] != original["provided_source_context"]):
                return {"issue": native.get("reason") or "guided_dialogue_context_changed",
                        "failed_revision": native}
            row = deepcopy(current)
            row.update(id=identity, parent_id=current["id"])
            audit = _replace_dialogue_turn(row, turn, native)
            audit["repair_attempts"] = audit.get("repair_attempts", 0) + 1
            return {"record": row, "turn": turn, "source": native["provided_source_context"],
                    **(_edit_receipt(edit) if edit else {}),
                    "author": audit["native_generation"], "prefix_sha256": dialogue_digest(prefix)}

        return self.port.checkpoint(key, generate_once)


def _replace_dialogue_turn(row, turn, native):
    audit = row["turn_reviews"][turn-1]
    row["messages"][audit["end_message_index"]] = native["messages"][-1]
    if turn == len(row["turn_reviews"]) and "reasoning_origin" in row and "reasoning_origin" in native:
        row["reasoning_origin"] = native["reasoning_origin"]
    for key in ("reasoning_origin", "reasoning_summary", "reasoning_call", "reasoning_api_format",
                "generation_control", "style_check", "qa_contract_check"):
        if key in ("style_check", "qa_contract_check") and key not in native:
            check = audit.get(key) or {}
            if check.get("status") == "deferred" and check.get("model_called") is False:
                continue
        audit.pop(key, None)
        if key in native:
            audit[key] = deepcopy(native[key])
    audit["native_generation"] = dialogue_turn_audit(native["native_generation"])
    row.pop("generation_controls", None)
    row.update(generation_controls_metadata((t["end_message_index"], t) for t in row["turn_reviews"]))
    return audit


def _edit_details(author, session):
    native = author["native_generation"]
    return {"author_session": session, "api_format": author.get("reasoning_api_format"),
            "checkpoint": author.get("reasoning_call"), "generation_control": author.get("generation_control"),
            "answer_examples": native.get("answer_examples"), "source_edit": native.get("source_edit"),
            "prior_knowledge_edit": native.get("knowledge_edit") or native.get("prior_knowledge_edit"),
            "reading_composition": native.get("reading_composition"),
            "reasoning_origin": author.get("reasoning_origin")}


def _edit_receipt(edit):
    return {key: edit[key] for key in ("passage_edit", "author_note", "author_observation") if key in edit}
