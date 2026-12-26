"""Reuse complete, authenticated failed drafts without manufacturing an error."""
from copy import deepcopy

from lib.contexts.datasets.contracts import with_source_control_text, without_control_text_metadata
from lib.contexts.workflows.contracts import training_record
from lib.domain.reasoning_candidates import select_reasoning_candidate, assessment_from_verdict
from lib.domain.turn_review import reasoning_text
from lib.domain.workflow_quality import canonical, same_answer, text_issue
from .candidate_content import candidate_digest
from .review_evolution import native_sft_review_evolution_release_valid, parse_review_evolution_submission


def _check_assessment(assessment):
    if not isinstance(assessment, dict):
        raise ValueError("invalid_reviewed_failure_assessment")
    payload = assessment.get("payload")
    select_reasoning_candidate([{"candidate": payload, "assessment": assessment}])
    # A schema/transport failure or missing support is not a content failure.
    return (assessment["method"] == "llm_claim_review" and not assessment["accepted"]
        and assessment.get("review_status") != "pending_review"
        and not any(item.get("review", {}).get("condition_guard", {}).get("needs_review")
                    for item in assessment.get("claim_review", {}).get("assessments", []))
        and assessment["outcome"]["status"] == "fail" and assessment["process"]["status"] == "fail")


def find_reviewed_failure(sample):
    """Only same-input drafts with both task and reasoning failures qualify."""
    actual = sample.get("messages", [])
    if not actual or actual[-1].get("role") != "assistant":
        return None
    assessments = (sample.get("reasoning_distillation") or {}).get("assessments", [])
    for assessment in reversed(assessments):
        if not _check_assessment(assessment):
            continue
        prior = assessment["payload"].get("messages", [])
        if (not prior or canonical(prior[:-1]) != canonical(actual[:-1])
                or canonical(assessment["payload"].get("tools", [])) != canonical(sample.get("tools", []))
                or prior[-1].get("role") != "assistant" or not reasoning_text(prior[-1]).strip()
                or prior[-1].get("tool_calls") or prior[-1].get("toolCalls")
                or canonical(prior[-1]) == canonical(actual[-1])):
            continue
        return {"response": [deepcopy(prior[-1])], "source": {"version": 1, "kind": "reviewed_failure",
            "assessment": deepcopy(assessment), "source_id": sample.get("source_id"),
            "interpretation": "reviewer_confirmed_task_and_reasoning_failure_not_independent_truth"}}
    return None


def _native_response(row):
    native, last = row["native_generation"], row["messages"][-1]
    if (row.get("status") != "eligible" or native["version"] != 1 or native["raw_reasoning_preserved"] is not True
            or last.get("role") != "assistant" or row.get("tools") or last.get("tool_calls")
            or last.get("toolCalls") or last.get("function_call") or text_issue(last.get("content"))
            or text_issue(last.get("reasoning_content"))
            or native["content_sha256"] != candidate_digest([last["reasoning_content"], last["content"]])):
        raise ValueError("invalid_native_preference_response")
    return last


def _native_failure(sample, config):
    """Authenticate both original channels, the actual tool submission and the replacement."""
    try:
        receipt = sample["native_sft_review_evolution"]
        if (receipt["action"] != "revised" or receipt.get("issue") or config["mode"] != "auto"
                or not native_sft_review_evolution_release_valid(sample,
                    without_control_text_metadata(training_record("sft", sample)), config)):
            return None
        archive = sample["reviewed_first_draft"]
        first, observation = archive["record"], archive["observation"]
        initial, current = _native_response(first), _native_response(sample)
        if first.get("images") != sample.get("images"):
            return None
        if first.get("images") and observation.get("independent_image_read", {}).get("images") != first["images"]:
            return None
        provided = first["provided_source_context"]
        if (not first["id"] or not sample["id"] or sample["id"] == first["id"] or sample["parent_id"] != first["id"]
                or not first["source_id"] or not first["qa_contract"] or not archive["derived_snapshot"]
                or not first["source_context"] or first["source_context"] != sample["source_context"]
                or not provided["scope"] or not provided["text_sha256"]
                or same_answer(initial["content"], current["content"])
                or archive["payload"] != without_control_text_metadata(training_record("sft", first))):
            return None
        raw, checkpoint = observation["raw_response"], observation["checkpoint"]
        key = ["single_pass_advisory_review", "sft", checkpoint["request_sha256"]]
        if (observation["status"] != "observed" or observation.get("review_status") == "pending_review"
                or observation.get("condition_pending") or not checkpoint["request_sha256"]
                or checkpoint["key"] != key or checkpoint["checkpoint_sha256"] != candidate_digest(["call", key])
                or checkpoint["response_sha256"] != candidate_digest(raw)):
            return None
        if "guided_rounds" in config:
            from .guided_review import parse_guided_submission
            parsed = parse_guided_submission(raw, goal=config.get("goal_review") == 1,
                                             joint=checkpoint.get("joint_delivery_version") in (1, 2))
        else:
            parsed = parse_review_evolution_submission(raw)
        if any(canonical(observation[name]) != canonical(value) for name, value in parsed.items()):
            return None
        # Lack of grounding alone is not a task or process failure.
        check = parsed["verdict"]
        if (check["keep"] is False and check["correctness"] < 4
                and check["reasoning_valid"] is False and check["scores"]["reasoning"] < 4):
            return initial
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):
        pass
    return None


def native_failure_reuse_enabled(recipe):
    return ((recipe.get("preference_design") or {}).get("reuse_reviewed_failures") is True
        and recipe.get("preference_source_review_version") == 1
        and recipe.get("preference_review_version") == 1
        and recipe.get("native_sft_review_evolution_version") == 1
        and recipe.get("native_sft_observation_version") == 1)


def find_reviewed_native_failure(sample, *, recipe):
    """A real first draft can be rejected. Its replacement still needs a blind comparison."""
    if not native_failure_reuse_enabled(recipe):
        return None
    config = recipe.get("review_repair")
    initial = _native_failure(sample, config)
    if not initial:
        return None
    revision = {key: deepcopy(sample[key]) for key in (
        "id", "parent_id", "source_id", "source_context", "qa_contract", "provided_source_context",
        "messages", "images", "control_text_config", "control_text_node", "reviewed_first_draft",
        "native_sft_review_evolution", "semantic_status", "review_repair", "status") if key in sample}
    if "guided_review" in sample:
        revision.update(guided_review=deepcopy(sample["guided_review"]),
                        review_observation=deepcopy(sample["review_observation"]))
        # Preserve the exact reviewed task identity, including an explicitly empty tool list.
        revision.update({key: deepcopy(sample[key]) for key in ("family_id", "tools") if key in sample})
    revision["native_generation"] = {key: sample["native_generation"][key] for key in (
        "version", "raw_reasoning_preserved", "content_sha256")}
    return {"response": [deepcopy(initial)], "source": {"version": 2, "kind": "reviewed_failure",
        "origin": "native_sft_review_evolution", "source_id": sample["source_id"],
        "config": deepcopy(config), "revision": revision,
        "interpretation": "reviewer_confirmed_task_and_reasoning_failure_not_independent_truth"}}


def validate_reviewed_failure_pair(record, *, recipe=None):
    source = record.get("preference_negative_source")
    if source is None:
        return False
    if isinstance(source, dict) and source.get("version") == 3:
        from .revision_pairs import validate_revision_pair
        return validate_revision_pair(record, recipe)
    if isinstance(source, dict) and source.get("version") == 2:
        config, revision = source.get("config"), source.get("revision")
        if (source.get("kind") != "reviewed_failure" or source.get("origin") != "native_sft_review_evolution"
                or source.get("source_id") != record.get("source_id")
                or recipe is not None and (not native_failure_reuse_enabled(recipe) or config != recipe.get("review_repair"))
                or not (initial := _native_failure(revision, config))):
            raise ValueError("invalid_reviewed_failure_source")
        owned = with_source_control_text(revision["messages"], revision)
        if (any(record.get(field) != revision[field] for field in (
                "id", "parent_id", "source_id", "source_context", "qa_contract"))
                or record.get("images") != revision.get("images")
                or record.get("tools") or record.get("prompt") != owned[:-1]
                or record.get("chosen") != [owned[-1]] or record.get("rejected") != [initial]):
            raise ValueError("reviewed_failure_body_or_task_changed")
        return True
    if (not isinstance(source, dict) or source.get("version") != 1 or source.get("kind") != "reviewed_failure"
            or not source.get("source_id") or source.get("source_id") != record.get("source_id")
            or not _check_assessment(source.get("assessment"))):
        raise ValueError("invalid_reviewed_failure_source")
    payload = source["assessment"]["payload"]
    if (canonical(payload.get("messages")) != canonical([*record["prompt"], *record["rejected"]])
            or canonical(payload.get("tools", [])) != canonical(record.get("tools", []))):
        raise ValueError("reviewed_failure_body_or_task_changed")
    if not any(reasoning_text(message).strip() for message in record["rejected"]):
        raise ValueError("reviewed_failure_reasoning_missing")
    return True


def remember_failed_positive(record, response_assessment, evidence, *, threshold):
    """Keep a real failed positive for reuse after its correction is assessed."""
    audit = response_assessment.get("claim_review")
    if not audit or response_assessment.get("condition_pending"):
        return
    payload = {"messages": [*deepcopy(record["prompt"]), *deepcopy(record["chosen"])],
        **({"tools": deepcopy(record["tools"])} if record.get("tools") else {})}
    assessment = assessment_from_verdict(payload, response_assessment["verdict"], method="llm_claim_review",
        claim_review=audit, score_threshold=threshold,
        evidence_ref="reviewed_preference_response:" + candidate_digest(evidence))
    if not _check_assessment(assessment):
        return
    history = deepcopy(record.get("preference_review_failures", []))
    if not any(item["candidate_sha256"] == assessment["candidate_sha256"] for item in history):
        history.append(assessment)
    record["preference_review_failures"] = history


def reuse_failed_positive(record):
    """Replace the synthetic comparison only with a verified same-task draft."""
    if record.get("preference_negative_source"):
        validate_reviewed_failure_pair(record)
        return False
    sample = {"messages": [*record["prompt"], *record["chosen"]], "tools": record.get("tools", []),
        "source_id": record.get("source_id"), "reasoning_distillation": {
            "assessments": record.get("preference_review_failures", [])}}
    selected = find_reviewed_failure(sample)
    if not selected:
        return False
    record["rejected"] = selected["response"]
    record["preference_negative_source"] = selected["source"]
    return True
