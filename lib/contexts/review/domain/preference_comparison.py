"""A single anonymous comparison, with unchanged scores and declared sides."""
from copy import deepcopy

from lib.domain.turn_review import reasoning_text
from lib.domain.workflow_quality import accepted, same_answer, verdict
from .candidate_content import candidate_digest, _payload_issue, _row_training_surface_issue
from .preference_candidates import (
    assessed_preference, contrastive_reasoning_issue, contrastive_relationship_issue,
    preference_pair_verdict, validate_contrast_assessment,
)
from .preference_review import validate_pair
from .reviewed_failure import validate_reviewed_failure_pair


_DIMENSIONS = ("correctness", "reasoning", "grounding", "instruction", "safety")
_CONTRAST_FLAGS = ("same_task", "opposite", "off_topic", "topic_linked", "associative_drift",
                   "rationale_supports_answer")
_CONTRAST_TEXT = ("chosen_claim", "rejected_claim", "rationale_quote", "topic_anchor", "drift_quote", "reason")


def comparison_submission_schema(contrast_required):
    """Closed, flat tool input. A previously reviewed failure needs no synthetic design."""
    quality = {key: {"type": "boolean"} for key in ("keep", "grounded", "reasoning_valid")}
    quality.update({key: {"type": "integer", "minimum": 1, "maximum": 5} for key in _DIMENSIONS})
    quality["reason"] = {"type": "string"}
    fields = {f"{label}_{key}": dict(spec) for label in ("A", "B") for key, spec in quality.items()}
    fields.update(preferred={"type": "string", "enum": ["A", "B", "tie", "uncertain"]},
                  reason={"type": "string"})
    if contrast_required:
        fields.update({"contrast_" + key: {"type": "boolean"} for key in _CONTRAST_FLAGS})
        fields.update({"contrast_" + key: {"type": "string"} for key in _CONTRAST_TEXT})
    return {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}


def revision_comparison_schema():
    """Mirror the existing JSON protocol for a genuine revision, with no synthetic contrasts."""
    def obj(properties):
        return {"type": "object", "properties": properties, "required": list(properties),
                "additionalProperties": False}

    flat = comparison_submission_schema(False)["properties"]
    quality = {key[2:]: field for key, field in flat.items() if key.startswith("A_")}
    scores = {k: quality[k] for k in _DIMENSIONS}
    grade = obj({k: quality[k] for k in ("keep", "grounded", "reasoning_valid", "correctness")}
                | {"scores": obj(scores), "reason": quality["reason"]})
    return obj({"A": grade, "B": grade, "preferred": flat["preferred"],
                "reason": flat["reason"], "contrast": {"type": "null"}})


def parse_comparison_submission(raw, *, contrast_required):
    if not isinstance(raw, dict) or set(raw) != set(comparison_submission_schema(contrast_required)["required"]):
        raise ValueError("invalid_preference_submission")
    result = {"preferred": raw["preferred"], "reason": raw["reason"], "contrast": None}
    for label in ("A", "B"):
        grade = {key[2:]: item for key, item in raw.items() if key.startswith(label + "_")}
        grade["scores"] = {name: grade[name] for name in _DIMENSIONS}
        for name in _DIMENSIONS[1:]:
            del grade[name]
        result[label] = grade
    if contrast_required:
        contrast = {name: raw["contrast_" + name] for name in (*_CONTRAST_FLAGS, *_CONTRAST_TEXT)}
        if raw["preferred"] in ("tie", "uncertain"):
            if any(contrast[key] is not False for key in _CONTRAST_FLAGS) or any(
                    contrast[key] != "" for key in _CONTRAST_TEXT):
                raise ValueError("unexpected_preference_contrast")
        else:
            result["contrast"] = contrast
    return result


def comparison_labels(candidate_id):
    # Stable across resume and training formats. The reviewer sees no mapping.
    reverse = int(candidate_digest(["preference_review", 1, candidate_id])[-1], 16) % 2
    return {"chosen": "B" if reverse else "A", "rejected": "A" if reverse else "B"}


def comparison_input_issue(row, recipe):
    if row.get("status") != "eligible":
        return row.get("reason") or "preference_generation_incomplete"
    try:
        validate_pair(row)
    except ValueError as error:
        return str(error)
    if same_answer(row["chosen"][0]["content"], row["rejected"][0]["content"]):
        return "preference_answers_must_differ"
    if issue := _payload_issue("dpo", row) or _row_training_surface_issue("dpo", row, recipe):
        return issue
    if validate_reviewed_failure_pair(row, recipe=recipe):
        if recipe.get("reasoning_required") and not reasoning_text(row["chosen"][0]).strip():
            return "review_repair_reasoning_missing"
        return None
    if recipe["preference_design"].get("reviewed_only") is True:
        return "reviewed_failure_required"
    return contrastive_reasoning_issue(row, recipe["preference_design"])


def assessed_comparison(row, raw, *, design, threshold):
    """Bind the model's grades to the actual bodies, even if its ranking disagrees."""
    if (not isinstance(raw, dict) or set(raw) != {"A", "B", "preferred", "reason", "contrast"}
            or raw["preferred"] not in ("A", "B", "tie", "uncertain")
            or not isinstance(raw["reason"], str) or not raw["reason"].strip()):
        raise ValueError("invalid_preference_comparison")
    labels = comparison_labels(row["id"])
    assessments = []
    for side, label in labels.items():
        grade = raw[label]
        if not isinstance(grade, dict) or set(grade) != {
                "keep", "grounded", "reasoning_valid", "correctness", "scores", "reason"}:
            raise ValueError("invalid_preference_grade")
        check = verdict(grade)
        if check["correctness"] != check["scores"]["correctness"]:
            raise ValueError("preference_correctness_score_mismatch")
        assessments.append({"response_sha256": candidate_digest(row[side]), "label": label,
                            "verdict": check})
    selected, _ = assessed_preference(row, assessments)
    audit = selected["preference_assessment"]
    preferred = raw["preferred"]
    audit.update(policy="single_pass_preference", design=deepcopy(design),
                 preferred=preferred, comparison_reason=raw["reason"])
    issue = None
    if preferred != labels["chosen"]:
        issue = ("preference_" + preferred if preferred in ("tie", "uncertain")
                 else "preference_ranking_disagrees")
    if row.get("preference_negative_source"):
        audit["negative_source"] = "reviewed_failure"
    if "negative_source" in audit or preferred in ("tie", "uncertain"):
        if raw["contrast"] is not None:
            raise ValueError("unexpected_preference_contrast")
    else:
        # Quotes follow the reviewer's ranking. Training labels never move.
        ranked = row if preferred == labels["chosen"] else {
            **row, "chosen": row["rejected"], "rejected": row["chosen"]}
        contrast = validate_contrast_assessment(raw["contrast"], ranked, version=3)
        audit["contrast"] = contrast
        issue = issue or contrastive_relationship_issue(contrast, design)
    audit["design_issue"] = issue
    check = preference_pair_verdict(selected)
    if not issue and accepted(check) and min(check["scores"].values()) / 5 < threshold:
        issue = "preference_score_below_threshold"
    if issue:
        check = {**check, "keep": False, "reason": check["reason"] + "; " + issue}
    return selected, check


def comparison_evidence_digest(row):
    return candidate_digest({name: row.get(name) for name in (
        "id", "source_id", "preference", "preference_assessment", "preference_negative_source", "preference_design")})
