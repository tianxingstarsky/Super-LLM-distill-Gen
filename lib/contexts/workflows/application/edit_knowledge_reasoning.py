"""An optional, single-tool correction of private-source references by the same author."""
import json

from lib.prompts.workflow_knowledge_reasoning import KNOWLEDGE_ATTRIBUTION_PATCH, KNOWLEDGE_ATTRIBUTION_PATCH_V2
from .generation_ports import NativeAnswerPort
from ..domain.dialogue import dialogue_digest
from ..domain.knowledge_edit_scope import attribution_findings, check_edit_scope, knowledge_edit_scope
from ..domain.knowledge_reasoning_editor import (
    apply_local_edits, knowledge_reasoning_editor_tool, prepare_self_edit_messages,
)


def inspect_attribution(reasoning, answer, *, question, contract, learning_goal, stage, public_system_positions,
                        version=1):
    """Same local check for an author patch and for read-only editor feedback."""
    if (stage not in {"sft", "multiturn"} or learning_goal != "knowledge_application"
            or contract.get("visible_context") or contract.get("qa_type") not in (None, "closed_book")
            or not reasoning or not answer):
        return None, []
    trigger, spans = knowledge_edit_scope(reasoning, question, contract, public_system_positions,
                                          answer=answer, version=version)
    if not trigger:
        return None, []
    return {"version": version, "stage": stage, "trigger": trigger, "reason": trigger,
            "content_sha256": dialogue_digest([reasoning, answer]),
            "semantic_status": "not_assessed", "status": "needs_review"}, spans


def _literal_anchors(original, spans, version):
    """Bind repeated cues to unique text without granting edits to their neighbours."""
    anchors = []
    previous_end = 0
    for i, (start, end) in enumerate(spans):
        target = original[start:end]
        anchor = {"left": original[max(0, start - 64):start], "target": target, "right": original[end:end + 64]}
        if version == 2:
            limit = spans[i + 1][0] if i + 1 < len(spans) else len(original)
            for width in (0, 4, 8, 16, 32, 64):
                left, right = max(previous_end, start - width), min(limit, end + width)
                old = original[left:right]
                if original.find(old) == left and original.find(old, left + 1) < 0:
                    anchor["patch"] = dict(old_text=old, new_text=original[left:start] + original[end:right])
                    previous_end = right
                    break
            else:
                raise ValueError("knowledge_reasoning_editor_ambiguous_edit")
        anchors.append(anchor)
    return anchors


class EditKnowledgeReasoning:
    def __init__(self, port: NativeAnswerPort):
        self.port = port

    def execute(self, row, *, learning_goal, stage, public_system_positions=(), check_only=False, version=1,
                allow_surface_repair=False):
        contract = row.get("qa_contract") or {}
        original, answer = (row.get("reasoning") or [""])[0], row.get("answer", "")
        question = row.get("question", [])
        audit, spans = inspect_attribution(original, answer, question=question, contract=contract,
            public_system_positions=public_system_positions, learning_goal=learning_goal, stage=stage, version=version)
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
            anchors = _literal_anchors(original, spans, version)
            prompt = KNOWLEDGE_ATTRIBUTION_PATCH_V2 if version == 2 else KNOWLEDGE_ATTRIBUTION_PATCH
            messages, preparation = prepare_self_edit_messages(
                session["messages"], assistant,
                prompt.template + json.dumps(anchors, ensure_ascii=False),
                allow_visible_history=stage == "multiturn")
            audit.update(preparation=preparation, prompt_version=prompt.version)
            key = [row["id"], stage, f"knowledge_self_edit_v{version}", identity, preparation["sha256"]]
            options = {"require_tool": True} if version == 2 else {}
            turn = self.port.edit_knowledge_reasoning(key, session, messages, [knowledge_reasoning_editor_tool()],
                                                       **options)
            audit["author_continuation"] = turn["author_continuation"]
            details = turn.get("response_details") or {}
            if details.get("incomplete_response") or details.get("finish_reason") not in (None, "stop", "tool_calls"):
                return {**audit, "reason": "knowledge_edit_incomplete_response"}
            derived, patch = apply_local_edits(original, turn["assistant"], final_answer=answer,
                candidates=[a["patch"] for a in anchors] if version == 2 else None)
            audit["patch"] = patch
            findings = (attribution_findings(patch["issues"], derived, question, answer, contract)
                        if version == 2 and patch["issues"] else [])
            if patch["status"] != "edited" or (patch["issues"] and not findings):
                return {**audit, "reason": "knowledge_edit_unresolved"}
            check_edit_scope(original, patch["edits"], spans)
            if findings or knowledge_edit_scope(derived, question, contract, public_system_positions, version=version)[0]:
                if version == 2 and allow_surface_repair:
                    # This intermediate text is not a candidate. The caller
                    # commits it only with a successful, rechecked repair.
                    audit.update(proposed_reasoning=derived, findings=findings)
                return {**audit, "reason": "knowledge_edit_reference_remains"}
            return {**audit, "status": "edited", "reason": trigger, "derived_reasoning": derived}
        except ValueError as error:
            # Preserve protocol failures without swallowing cancellation, storage,
            # authentication, budget or other model runtime failures.
            reason = str(error)
            if not reason.startswith(("knowledge_edit_", "knowledge_reasoning_editor_", "native_feedback_")):
                raise
            return {**audit, "reason": reason}
