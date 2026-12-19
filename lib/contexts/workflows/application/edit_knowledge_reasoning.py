"""An optional, single-tool correction of private-source references by the same author."""
import json

from lib.prompts.workflow_knowledge_reasoning import KNOWLEDGE_ATTRIBUTION_PATCH
from .generation_ports import NativeAnswerPort
from ..domain.dialogue import dialogue_digest
from ..domain.knowledge_edit_scope import check_edit_scope, knowledge_edit_scope
from ..domain.knowledge_reasoning_editor import (
    apply_local_edits, knowledge_reasoning_editor_tool, prepare_self_edit_messages,
)


def inspect_attribution(reasoning, answer, *, question, contract, learning_goal, stage, public_system_positions):
    """Same local check for an author patch and for read-only editor feedback."""
    if (stage not in {"sft", "multiturn"} or learning_goal != "knowledge_application"
            or contract.get("visible_context") or contract.get("qa_type") not in (None, "closed_book")
            or not reasoning or not answer):
        return None, []
    trigger, spans = knowledge_edit_scope(reasoning, question, contract, public_system_positions, answer=answer)
    if not trigger:
        return None, []
    return {"version": 1, "stage": stage, "trigger": trigger, "reason": trigger,
            "content_sha256": dialogue_digest([reasoning, answer]),
            "semantic_status": "not_assessed", "status": "needs_review"}, spans


class EditKnowledgeReasoning:
    def __init__(self, port: NativeAnswerPort):
        self.port = port

    def execute(self, row, *, learning_goal, stage, public_system_positions=(), check_only=False):
        contract = row.get("qa_contract") or {}
        original, answer = (row.get("reasoning") or [""])[0], row.get("answer", "")
        question = row.get("question", [])
        audit, spans = inspect_attribution(original, answer, question=question, contract=contract,
            public_system_positions=public_system_positions, learning_goal=learning_goal, stage=stage)
        if check_only or not audit:
            return audit
        trigger, identity = audit["trigger"], audit["content_sha256"]
        if not spans:
            return {**audit, "reason": trigger if trigger == "knowledge_answer_false_attribution"
                    else "knowledge_edit_no_safe_span"}
        native = row["native_generation"]
        session = native.get("author_session")
        if (identity != native.get("content_sha256") or not session or session.get("stage") != stage
                or not session.get("messages") or session["messages"][-1] != question[-1]):
            return {**audit, "reason": "knowledge_edit_unbound_author_session"}
        assistant = {"role": "assistant", "content": answer, "reasoning_content": original}
        try:
            # Some chat templates omit previous reasoning channels. Supply only
            # the bound literal ranges and immutable context needed to locate them.
            anchors = [{"left": original[max(0, a - 64):a], "target": original[a:b], "right": original[b:b + 64]}
                       for a, b in spans]
            messages, preparation = prepare_self_edit_messages(
                session["messages"], assistant,
                KNOWLEDGE_ATTRIBUTION_PATCH.template + json.dumps(anchors, ensure_ascii=False),
                allow_visible_history=stage == "multiturn")
            audit.update(preparation=preparation, prompt_version=KNOWLEDGE_ATTRIBUTION_PATCH.version)
            key = [row["id"], stage, "knowledge_self_edit_v1", identity, preparation["sha256"]]
            turn = self.port.edit_knowledge_reasoning(key, session, messages, [knowledge_reasoning_editor_tool()])
            audit["author_continuation"] = turn["author_continuation"]
            details = turn.get("response_details") or {}
            if details.get("incomplete_response") or details.get("finish_reason") not in (None, "stop", "tool_calls"):
                return {**audit, "reason": "knowledge_edit_incomplete_response"}
            derived, patch = apply_local_edits(original, turn["assistant"], final_answer=answer)
            audit["patch"] = patch
            if patch["status"] != "edited" or patch["issues"]:
                return {**audit, "reason": "knowledge_edit_unresolved"}
            check_edit_scope(original, patch["edits"], spans)
            if knowledge_edit_scope(derived, question, contract, public_system_positions)[0]:
                return {**audit, "reason": "knowledge_edit_reference_remains"}
            return {**audit, "status": "edited", "reason": trigger, "derived_reasoning": derived}
        except ValueError as error:
            # Preserve protocol failures without swallowing cancellation, storage,
            # authentication, budget or other model runtime failures.
            reason = str(error)
            if not reason.startswith(("knowledge_edit_", "knowledge_reasoning_editor_", "native_feedback_")):
                raise
            return {**audit, "reason": reason}
