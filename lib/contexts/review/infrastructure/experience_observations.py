"""Record one review as learning material; never score, repair or adopt it."""
from copy import deepcopy
from lib.contexts.workflows.contracts import PREFERENCE_TARGETS, routed_reading_excerpt
from lib.domain.learner_context import learner_messages
from ..domain.candidate_content import candidate_digest

def record_advisory_review_observation(runtime, target, record, evolution):
    if runtime.recipe.get("review_advisory_policy_version") != 1:
        return None
    # A replay of a saved candidate must not recursively archive this collector's
    # own receipt and become a supposedly new experience every time.
    original = deepcopy(record)
    original.pop("experience_observation", None)
    receipt = original.get("review_repair") or {}
    conversation = {}
    if isinstance(original.get("messages"), list) and original["messages"]:
        conversation["messages"] = deepcopy(original["messages"])
    else:
        for field in ("question", "answer", "reasoning", "prompt", "chosen", "rejected", "text"):
            if field in original:
                conversation[field] = deepcopy(original[field])
    for field in ("tools", "turn_reviews"):
        if field in original:
            conversation[field] = deepcopy(original[field])
    episode = {"id": str(original["id"]), "target": target, "conversation": conversation,
        "review": deepcopy(receipt),
        "actual_delivery": {"status": original.get("status"), "reason": original.get("reason")},
        "assessment_meaning": "Reviewer advice is an observation, not independently established truth. "
            "Advisory release does not prove correctness or successful learning."}
    agent_optimization = target == "agent" and runtime.recipe.get("agent_trajectory_optimization_version") == 1
    comparison = target in PREFERENCE_TARGETS and runtime.recipe.get("preference_review_version") == 1
    if comparison:
        # One review belongs to the authored pair, not to each export format.
        # Unknown outcomes and reused failed answers aren't demonstrations
        # of this writer. Keep their evidence in the review, off the queue.
        assessment = original.get("preference_assessment") or {}
        if (original.get("preference_negative_source")
                or original.get("review_observation", {}).get("status") != "observed"
                or assessment.get("preferred") == "uncertain"
                or original["preference"]["chosen"]["keep"] is not True):
            return None
        episode.update(preference_episode_projection_version=1, contrast_source="alternative",
            design=deepcopy(runtime.recipe["preference_design"]),
            comparison_feedback={"design_issue": assessment.get("design_issue"),
                "relationship": deepcopy(assessment.get("contrast")),
                "comparison": assessment["comparison_reason"]})
        episode["conversation"] = {key: deepcopy(original[key]) for key in ("prompt", "chosen", "rejected")
                                   if key in original}
    if target == "multiturn" and runtime.recipe.get("dialogue_episode_projection_version") == 1:
        episode["dialogue_episode_projection_version"] = 1
    if receipt.get("assessment") == "guided_review" and "delivery_observation" in original:
        # Provider details stay in the source record. The batch projection needs
        # the actual decision and its supporting checks, including a refusal.
        episode["delivery_observation"] = {key: deepcopy(value)
            for key, value in original["delivery_observation"].items()
            if key in {"status", "passed", "raw_response", "checkpoint", "error", "request_sha256"}}
    if agent_optimization:
        episode.update(agent_episode_projection_version=1, source_outcome="unknown",
            agent_optimization={key: deepcopy(value) for key, value in original.get("agent_optimization", {}).items()
                if key in {"version", "status", "message_index", "source_messages_sha256", "derived_messages_sha256",
                           "edits", "issues", "flow_suggestions", "reasoning_origin", "source_outcome", "semantic_status"}},
            reasoning_provenance=deepcopy(original.get("conversation_reasoning", {})))
    for field in ("review_observation", "native_generation", "learner_context_check"):
        if field in original:
            if field == "native_generation":
                episode[field] = {key: deepcopy(value) for key, value in original[field].items()
                    if key in {"issues", "instruction_scope_evidence", "leakage_evidence", "raw_reasoning_preserved"}}
            else:
                episode[field] = deepcopy(original[field])
    if original.get("claim_review"):
        episode["claim_audit_ref"] = {"sha256": candidate_digest(original["claim_review"]),
            "complete_audit_retained_in_source_record": True}
    source = original.get("checkpoint_context", {}).get("evidence", {})
    if not source:
        source = original.get("source_context") or {}
    if runtime.recipe.get("reading_excerpt_policy_version") == 1 and target in {"sft", "multiturn", "cot"}:
        learner = learner_messages(target, original)
        if not learner:
            # Incomplete candidates cannot establish a visible source.
            source = {}
        elif (excerpt := routed_reading_excerpt(runtime.recipe, original.get("qa_contract"), learner)) is not None:
            source = {"teacher_evidence": excerpt, "source_kind": "learner_visible_excerpt"}
    if source and not comparison:
        episode["source_evidence"] = {key: deepcopy(source[key]) for key in (
            "teacher_evidence", "text", "task", "source_kind", "source_id", "source_line_ranges") if key in source}
    native = runtime.recipe.get("node_generation", {}).get(target, {}).get("answer_mode") == "native_joint"
    scope = "cpt" if target == "cpt" else "reasoning" if target == "cot" or native or agent_optimization else "answer"
    if comparison:
        scope = "preference"
    return evolution.record_observation(scope, episode, run_id=runtime.state["id"],
        outcome="advisory_release" if original.get("status") == "eligible" else "unknown",
        evidence_status="model_assessed" if receipt.get("verdict") else "unverified",
        source_record=original, source_receipt={"kind": "workflow_advisory_review", "target": target,
            "recipe_sha256": runtime.state.get("recipe_hash"), "policy_version": 1,
            "experience": deepcopy(runtime.recipe.get("agent_experience", {}))})
