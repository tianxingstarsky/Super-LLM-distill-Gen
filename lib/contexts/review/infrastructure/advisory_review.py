"""One durable advisory observation; never retry, repair, or grant eligibility."""
from copy import deepcopy
import re

from lib.contexts.models.contracts import (
    BudgetExceeded, ModelJSONError, ModelOutputLimitError, ModelQueueTimeout,
    ModelRequestError, ModelStreamError,
)
from lib.domain.learner_context import learner_contract, learner_messages
from lib.contexts.workflows.contracts import routed_reading_excerpt
from lib.domain.workflow_quality import verdict
from lib.infrastructure.workflow_store import digest
from ..domain.control_text_suggestions import build_control_text_review_context
from .control_text_suggestions import request_with_control_suggestions


def _safe_error(error, fallback):
    code = getattr(error, "code", None) or str(error)
    return code if isinstance(code, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,127}", code) else fallback


def review_once(runtime, target, row, evidence, instruction):
    """Read an unchanged candidate once and checkpoint even an unavailable review.

    Original provider output remains in the ordinary request checkpoint. The
    observation is separately durable so resuming cannot buy another review
    after a malformed or unavailable reply. Cancellation and storage/program
    failures are not semantic advice and propagate instead of being swallowed.
    """
    candidate = runtime._review_payload(target, row)
    if runtime.recipe.get("reading_excerpt_policy_version") == 1 and target in {"sft", "multiturn", "cot"}:
        excerpt = routed_reading_excerpt(runtime.recipe, row.get("qa_contract"), learner_messages(target, candidate))
        if excerpt is not None:
            # Full evidence stays authenticated in the repair branch. A
            # reviewer cannot use private context to rescue the draft.
            evidence = {"teacher_evidence": excerpt, "source_kind": "learner_visible_excerpt"}
    payload = {"assessment": "single_pass_advisory", "target": target,
        "candidate": candidate, "source_evidence": deepcopy(evidence),
        "task_design_metadata": learner_contract(row.get("qa_contract")),
        "instruction": instruction or ""}
    evolving = (target == "sft" and runtime.recipe.get("native_sft_review_evolution_version") == 1)
    role = "jev" if runtime.recipe.get("package_review", {}).get("enabled") else "generation"
    control_context = build_control_text_review_context(target, row, candidate)
    examples = (runtime.recipe.get("native_review_examples") if evolving else
                runtime.recipe.get("dialogue_review_examples") if target == "multiturn" else None)
    dialogue_tool = False
    if target == "multiturn" and examples and examples.get("tool_prompt") and not control_context:
        client = runtime.client(role, stage="review")
        dialogue_tool = (getattr(client, "api_format", None) == "chat"
            and (getattr(client, "model_info", None) or {}).get("tools") is True
            and callable(getattr(client, "tool_turn", None)))
        if dialogue_tool:
            payload["submission_contract"] = "dialogue_verdict_flat_v1"
    if evolving:
        payload["assessment"] = "single_pass_review_evolution"
        payload["submission_contract"] = "review_evolution_flat_v1"
    # The observation wraps the tool checkpoint. Both identities must reflect
    # teaching changes, without putting practice cases into the candidate.
    identity = {"payload": payload}
    if examples:
        identity["review_examples"] = examples
    if target != "sft" and runtime.recipe.get("non_sft_advisory_prompt"):
        identity["advisory_prompt"] = runtime.recipe["non_sft_advisory_prompt"]
    request_hash = digest(identity if len(identity) > 1 else payload)
    key = ["single_pass_advisory_review", target, request_hash]
    observation_key = ["single_pass_advisory_observation", target, request_hash]

    def observe():
        runtime.check_cancel()
        try:
            if evolving or dialogue_tool:
                from .review_evolution_request import request_review_evolution
                parsed, raw, details = request_review_evolution(runtime, key, role, payload, examples=examples)
            else:
                raw = request_with_control_suggestions(runtime, key, role, "workflow.review_score", payload,
                    control_context=control_context, model_stage="review", prompt_stage="review",
                    structured_response_attempts=1)
        except (ModelJSONError, ModelOutputLimitError, ModelStreamError) as error:
            return {"status": "invalid", "error": _safe_error(error, "advisory_response_invalid"),
                    "request_sha256": request_hash, "request_key": deepcopy(key),
                    **({"response_details": deepcopy(error.response_details)}
                       if (evolving or dialogue_tool) and getattr(error, "response_details", None) else {})}
        except (ModelRequestError, ModelQueueTimeout, BudgetExceeded) as error:
            return {"status": "unavailable", "error": _safe_error(error, "advisory_request_unavailable"),
                    "request_sha256": request_hash, "request_key": deepcopy(key)}
        runtime.check_cancel()
        checkpoint = {"stage": runtime.stage, "key": deepcopy(key),
            "checkpoint_sha256": digest(["call", key]), "request_sha256": request_hash,
            "response_sha256": digest(raw)}
        try:
            check = parsed["verdict"] if evolving or dialogue_tool else verdict(raw)
        except ValueError as error:
            return {"status": "invalid", "error": _safe_error(error, "advisory_grade_invalid"),
                    "checkpoint": checkpoint, "raw_response": deepcopy(raw)}
        return {"status": "observed", "verdict": deepcopy(check),
                "checkpoint": checkpoint, "raw_response": deepcopy(raw),
                **({"task_notes": deepcopy(parsed["task_notes"]),
                    "memory_proposal": deepcopy(parsed["memory_proposal"])} if evolving else {}),
                **({"response_details": details} if evolving or dialogue_tool else {})}

    return runtime.checkpoint(observation_key, observe)
