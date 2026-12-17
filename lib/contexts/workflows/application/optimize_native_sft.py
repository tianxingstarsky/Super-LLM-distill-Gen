"""Generate one same-task native replacement from a saved review observation."""
from copy import deepcopy

from lib.contexts.review.contracts import (
    review_evolution_step_snapshot, review_evolution_system_instruction,
)
from lib.contexts.models.contracts import (
    BudgetExceeded, ModelOutputLimitError, ModelQueueTimeout, ModelRequestError, ModelStreamError,
)
from ..domain.dialogue import dialogue_digest
from ..domain.generation import directed_sft_instruction
from ..domain.native_sft_optimization import native_sft_optimization_input
from ..domain.passage_revision import apply_passage, passage_tool, prepare_passage
from .native_generation import generate_native_turn


class OptimizeNativeSft:
    def __init__(self, port, recipe, run_id):
        self.port, self.recipe, self.run_id = port, recipe, run_id

    def _edit_passage(self, identity, author, current, hint):
        """Continue the authenticated author, keeping tool deliberation out of both training channels."""
        native = author.get("native_generation", {})
        session = native.get("author_session")
        if not session and native.get("author_session_sha256"):
            session = self.port.recover_edit_session(author.get("reasoning_call") or {}, native["author_session_sha256"])
        if not session:
            return {"issue": "passage_author_session_missing"}
        goal = self.recipe["production_lead"]["goal"]
        skill = goal["preservation"]
        allow_expansion = goal.get("conversation", {}).get("tool_history") == 1
        try:
            channel, messages = prepare_passage(skill, session, current, hint)
            tool = passage_tool(allow_expansion=allow_expansion)
            turn = self.port.edit_passage([identity, skill["sha256"]], session, messages, tool)
            edit = apply_passage(current, hint, channel, turn, allow_expansion=allow_expansion)
        except ValueError as error:
            return {"issue": "passage_revision_unavailable", "reason": str(error)}
        if edit.get("issue"):
            return edit
        if aside := turn["assistant"].get("content"):
            edit["author_note"] = aside
        edit["passage_edit"]["skill"] = skill["sha256"]
        edit["details"] = {"author_session": session, "api_format": author.get("reasoning_api_format"),
                           "checkpoint": author.get("reasoning_call"),
                           "generation_control": author.get("generation_control"),
                           "answer_examples": native.get("answer_examples"),
                           "reasoning_origin": author.get("reasoning_origin")}
        return edit

    def execute(self, original, evidence, observation, memory_receipt):
        self.port.authorize_native_sft_optimization(original)
        prepared = native_sft_optimization_input(original, self.recipe, evidence)
        snapshot = review_evolution_step_snapshot(observation, self.recipe)
        identity = dialogue_digest([self.run_id, "native_sft_review_evolution_v1", original["id"],
            dialogue_digest(observation), dialogue_digest(memory_receipt)])

        def generate_once():
            try:
                edit = None
                if hint := observation.get("passage_hint"):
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
                "source_location", "control_text_config", "control_text_node") if key in original})
            if observation.get("guided_instruction") and "tools" in original and "tools" not in row:
                row["tools"] = deepcopy(original["tools"])
            if edit:
                row["parent_id"] = observation["current_id"]
                if row.get("status") != "eligible":
                    return {"issue": row.get("reason"), "failed_revision": row, "passage_edit": edit["passage_edit"]}
            current = native_sft_optimization_input(row, self.recipe, evidence)
            return {"record": row, **(_edit_receipt(edit) if edit else {}),
                "task_identity": {"original": prepared["task_sha256"],
                "current": current["task_sha256"]}, "derived_snapshot": snapshot}

        return self.port.checkpoint(["native_sft_optimization_attempt_v1", identity], generate_once)

    def revise_turn(self, current, hint, instruction):
        """Regenerate one answer from the original node, with no later dialogue in the request."""
        from lib.domain.human_augmentation import human_generation_instruction
        from ..domain.native_answer_examples import dialogue_revision_recipe, dialogue_turn_audit
        from ..domain.generation_control import generation_controls_metadata

        turn, index = hint["turn"], hint["index"]
        reviews = current["turn_reviews"]
        if (not 1 <= turn <= len(reviews) or reviews[turn-1].get("turn") != turn
                or reviews[turn-1].get("end_message_index") != index):
            return {"issue": "guided_dialogue_turn_unbound"}
        original = reviews[turn-1]
        unit = deepcopy(current["source_context"])
        style = current.get("generation_style")
        prepared = self.port.prepare_source(unit, style)
        source = prepared.evidence_text if prepared.evidence_text is not None else unit.get("text", "")
        contract = unit.get("qa_contract") or {}
        step = next((s for s in current.get("dialogue_steps", []) if s.get("turn") == turn), None)
        if turn > 1 and self.recipe.get("dialogue_style_context_version") == 1:
            unit.update({"dialogue_step": step, "dialogue_state": step.get("dialogue_state")}
                        if step else {"dialogue_contexts": []})
        prefix = current["messages"][:index]
        policy = (step or {}).get("response_policy") if turn > 1 else contract.get("answer_policy")
        identity = dialogue_digest([self.run_id, "guided_dialogue_turn_v1", current["id"],
                                    current["messages"], turn, instruction])

        def generate_once():
            try:
                recipe = dialogue_revision_recipe(self.recipe, hint)
                edit = None
                if "passage" in hint:
                    edit = self._edit_passage(identity, original, current["messages"][index], hint)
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
            row["messages"][index] = native["messages"][-1]
            audit = row["turn_reviews"][turn-1]
            for k in ("reasoning_origin", "reasoning_summary", "reasoning_call", "reasoning_api_format",
                      "generation_control", "style_check", "qa_contract_check"):
                audit.pop(k, None)
                if k in native:
                    audit[k] = deepcopy(native[k])
            audit.update(native_generation=dialogue_turn_audit(native["native_generation"]),
                         repair_attempts=audit.get("repair_attempts", 0)+1)
            row.pop("generation_controls", None)
            row.update(generation_controls_metadata((t["end_message_index"], t) for t in row["turn_reviews"]))
            return {"record": row, "turn": turn, "source": native["provided_source_context"],
                    **(_edit_receipt(edit) if edit else {}),
                    "author": audit["native_generation"], "prefix_sha256": dialogue_digest(prefix)}

        return self.port.checkpoint(["guided_dialogue_turn_v1", identity], generate_once)


def _edit_receipt(edit):
    return {key: edit[key] for key in ("passage_edit", "author_note") if key in edit}
