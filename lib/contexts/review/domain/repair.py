"""One review node owns scoring, correction and the bounded recheck loop."""
from __future__ import annotations

from copy import deepcopy
from math import isfinite

from lib.domain.human_augmentation import validate_revision_context
from lib.domain.workflow_quality import canonical, conversation_issue, text_issue
from lib.contexts.workflows.contracts import TARGETS, TRAINING_FIELDS


def validate_review_repair(value):
    if value is None:
        return None
    options = ("native_regeneration", "reference_sources", "guided_rounds", "paired_answers", "goal_review",
               "admission_version", "reading_admission_version", "qwen4_visual_repetition", "document_review",
               "document_tools", "document_preview_version")
    if (not isinstance(value, dict) or set(value) - {"mode", "max_rounds", "score_threshold", *options}
            or value.get("mode", "auto") not in {"auto", "human"}):
        raise ValueError("invalid_review_repair")
    if (type(value.get("native_regeneration", False)) is not bool
            or value.get("native_regeneration") and value.get("mode", "auto") != "auto"):
        raise ValueError("invalid_native_regeneration")
    if type(value.get("reference_sources", False)) is not bool:
        raise ValueError("invalid_review_reference_sources")
    if "qwen4_visual_repetition" in value and (
            type(value["qwen4_visual_repetition"]) is not bool or "guided_rounds" not in value):
        raise ValueError("invalid_review_repair")
    if "document_review" in value and (
            value["document_review"] not in ("single", "independent") or "guided_rounds" not in value):
        raise ValueError("invalid_document_review")
    if "document_tools" in value and (type(value["document_tools"]) is not bool or
            "guided_rounds" not in value or value.get("document_review", "single") != "single"):
        raise ValueError("invalid_document_tools")
    if "document_preview_version" in value and (type(value["document_preview_version"]) is not int
            or value["document_preview_version"] != 1 or value.get("document_review") != "single"):
        raise ValueError("invalid_document_preview_version")
    if "paired_answers" in value and (value["paired_answers"] is not True or "guided_rounds" not in value):
        raise ValueError("paired_answers_require_guidance")
    if "admission_version" in value and (type(value["admission_version"]) is not int
            or value["admission_version"] != 1 or value.get("paired_answers") is not True):
        raise ValueError("invalid_guided_admission")
    if "reading_admission_version" in value and (
            type(value["reading_admission_version"]) is not int or value["reading_admission_version"] not in (1, 2)
            or value.get("admission_version") != 1 or value.get("goal_review") != 1):
        raise ValueError("invalid_reading_admission")
    if "goal_review" in value and (type(value["goal_review"]) is not int or value["goal_review"] != 1
                                   or value.get("paired_answers") is not True):
        raise ValueError("invalid_goal_review")
    rounds = value.get("max_rounds", 0 if "guided_rounds" in value else 2)
    threshold = value.get("score_threshold", .8)
    if (type(rounds) is not int or not 0 <= rounds <= 5 or type(threshold) not in {int, float}
            or not isfinite(threshold) or not 0 <= threshold <= 1):
        raise ValueError("invalid_review_repair")
    if value.get("native_regeneration") and rounds == 0:
        raise ValueError("native_regeneration_requires_review_round")
    if "guided_rounds" in value and (type(value["guided_rounds"]) is not int
            or not 0 <= value["guided_rounds"] <= 10 or value.get("mode", "auto") != "auto"
            or value.get("native_regeneration") or rounds != 0):
        raise ValueError("invalid_guided_review_rounds")
    return {"mode": value.get("mode", "auto"), "max_rounds": rounds, "score_threshold": float(threshold),
            **{name: value[name] for name in options if name in value}}


def validate_repair_inputs(value, config=None):
    if value is None:
        return None
    if not config or not isinstance(value, list) or not 1 <= len(value) <= 200:
        raise ValueError("invalid_review_repair_inputs")
    fields = {"target", "record", "revision_context", "checkpoint_context", "instruction", "question", "answer", "messages", "score", "approved", "corrected_record"}
    result, identities = [], set()
    for item in value:
        if (not isinstance(item, dict) or not {"target", "record"} <= set(item)
                or ("revision_context" in item) == ("checkpoint_context" in item)
                or set(item) - fields or item["target"] not in TARGETS or not isinstance(item["record"], dict)):
            raise ValueError("invalid_review_repair_inputs")
        row = deepcopy(item)
        if "checkpoint_context" in row:
            from .checkpoint_parent import validate_checkpoint_context
            from .candidate_content import candidate_digest
            if (set(row) != {"target", "record", "checkpoint_context"}
                    or config.get("mode") != "auto" or config.get("max_rounds") != 0
                    or config.get("native_regeneration") or config.get("reference_sources")):
                raise ValueError("checkpoint_review_requires_unmodified_review_only")
            context = validate_checkpoint_context(row["checkpoint_context"])
            if (context["target"] != row["target"] or row["record"].get("id") != context["candidate_id"]
                    or candidate_digest(row["record"]) != context["candidate_sha256"]):
                raise ValueError("checkpoint_review_candidate_changed")
            identity = (context["parent_run_id"], row["target"], context["candidate_id"])
            if identity in identities:
                raise ValueError("duplicate_review_repair_input")
            identities.add(identity)
            row["checkpoint_context"] = context
            result.append(row)
            continue
        row["revision_context"] = validate_revision_context(row["revision_context"], review=True)
        if (config.get("native_regeneration", False) != row["revision_context"].get("native_regeneration", False)
                or config.get("native_regeneration") and row["target"] != "cot"):
            raise ValueError("invalid_native_regeneration_input")
        if row["target"] != row["revision_context"]["target"]:
            raise ValueError("invalid_review_repair_inputs")
        identity = (row["revision_context"]["parent_run_id"], row["target"], row["revision_context"]["candidate_id"])
        if identity in identities:
            raise ValueError("duplicate_review_repair_input")
        identities.add(identity)
        for field, limit in (("instruction", 6000), ("question", 24000), ("answer", 24000)):
            if field in row and row[field] is not None:
                if not isinstance(row[field], str) or len(row[field]) > limit or "\x00" in row[field] or (row[field].strip() and text_issue(row[field])):
                    raise ValueError("invalid_review_repair_inputs")
        if "messages" in row and (not isinstance(row["messages"], list) or len(row["messages"]) > 17
                or conversation_issue(row["messages"])):
            raise ValueError("invalid_review_repair_inputs")
        if "corrected_record" in row:
            patch = row["corrected_record"]
            if (not isinstance(patch, dict) or set(patch) - set(TRAINING_FIELDS[row["target"]])
                    or len(canonical(patch)) > 100_000):
                raise ValueError("invalid_review_repair_inputs")
        if "score" in row and (type(row["score"]) not in {int, float} or not isfinite(row["score"]) or not 0 <= row["score"] <= 1):
            raise ValueError("invalid_review_repair_inputs")
        if "approved" in row and type(row["approved"]) is not bool:
            raise ValueError("invalid_review_repair_inputs")
        if config["mode"] == "human" and not {"score", "approved"} <= set(row):
            raise ValueError("manual_review_score_required")
        result.append(row)
    if len(canonical(result)) > 20_000_000:
        raise ValueError("review_repair_inputs_too_large")
    return result


def skips_post_generation_review(recipe, target):
    """Versioned delivery contracts can omit a separate model review.

    Agent consistency editing is unassessed, while CPT retains its cleaner's
    own outcome. Neither branch upgrades a rejected candidate to eligible.
    Historical recipes retain their saved review contract.
    """
    if target == "agent" and recipe.get("agent_trajectory_optimization_version") == 1:
        return True
    return (target == "cpt" and recipe.get("cpt_review_policy_version") == 1
            and not recipe.get("repair_inputs"))
