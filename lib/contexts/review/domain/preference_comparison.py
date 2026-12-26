"""A single anonymous comparison, with unchanged scores and declared sides."""
from copy import deepcopy

from lib.domain.turn_review import reasoning_text
from lib.domain.workflow_quality import accepted, same_answer, verdict
from lib.contexts.workflows.contracts import preference_score_issue, repair_check_fields
from .candidate_content import candidate_digest, _payload_issue, _row_training_surface_issue
from .preference_candidates import (
    assessed_preference, contrastive_reasoning_issue, contrastive_relationship_issue,
    preference_pair_verdict, validate_contrast_assessment,
)
from .preference_review import validate_pair
from .reviewed_failure import validate_reviewed_failure_pair
from .revision_pairs import bind_repair_quotes, checked_passages


_DIMENSIONS = ("correctness", "reasoning", "grounding", "instruction", "safety")
_CONTRAST_FLAGS = ("same_task", "opposite", "off_topic", "topic_linked", "associative_drift",
                   "rationale_supports_answer")
_CONTRAST_TEXT = ("chosen_claim", "rejected_claim", "rationale_quote", "topic_anchor", "drift_quote", "reason")


def checks_revision(row, recipe):
    source = row.get("preference_negative_source") or {}
    return ((recipe.get("revision_preference") or {}).get("version") == 2
            and isinstance(source, dict) and source.get("version") in (2, 3))


def comparison_submission_schema(contrast_required, *, repair=False):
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
    if repair:
        fields.update({"repair_" + key: spec for key, spec in repair_check_fields().items()})
    return {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}


def revision_comparison_schema(*, repair=False):
    """Mirror the existing JSON protocol for a genuine revision, with no synthetic contrasts."""
    def obj(properties):
        return {"type": "object", "properties": properties, "required": list(properties),
                "additionalProperties": False}

    flat = comparison_submission_schema(False)["properties"]
    quality = {key[2:]: field for key, field in flat.items() if key.startswith("A_")}
    scores = {k: quality[k] for k in _DIMENSIONS}
    grade = obj({k: quality[k] for k in ("keep", "grounded", "reasoning_valid", "correctness")}
                | {"scores": obj(scores), "reason": quality["reason"]})
    fields = {"A": grade, "B": grade, "preferred": flat["preferred"],
              "reason": flat["reason"], "contrast": {"type": "null"}}
    if repair:
        fields["repair_check"] = obj(repair_check_fields())
    return obj(fields)


def parse_comparison_submission(raw, *, contrast_required, repair=False):
    schema = comparison_submission_schema(contrast_required, repair=repair)
    if not isinstance(raw, dict) or set(raw) != set(schema["required"]):
        raise ValueError("invalid_preference_submission")
    result = {"preferred": raw["preferred"], "reason": raw["reason"], "contrast": None}
    if repair:
        result["repair_check"] = {k: raw["repair_" + k] for k in repair_check_fields()}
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


def comparison_body(raw):
    """Unpack one successful JSON transport envelope. The signed raw reply stays intact."""
    if (isinstance(raw, dict) and set(raw) == {"status", "output"}
            and raw["status"] == "ok" and isinstance(raw["output"], str)):
        from .review_json import decode_review_json
        try:
            return decode_review_json(raw["output"])
        except ValueError:
            raise ValueError("invalid_preference_comparison") from None
    return raw


def assessed_comparison(row, raw, *, design, threshold, repair=False):
    """Bind the model's grades to the actual bodies, even if its ranking disagrees."""
    raw = comparison_body(raw)
    expected = {"A", "B", "preferred", "reason", "contrast"}
    if repair:
        expected.add("repair_check")
    if (not isinstance(raw, dict) or set(raw) != expected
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
    if repair:
        proof = bind_repair_quotes(row, raw["repair_check"])
        if not isinstance(proof, dict):
            raise ValueError("preference_repair_check_invalid")
        audit["repair_check"] = proof
        if proof.get("dimension") in ("grounding", "reasoning", "instruction"):
            selected["preference"]["dimension"] = proof["dimension"]
        issue = issue or preference_score_issue(selected)
        if not issue:
            failed = checked_passages(row["preference_negative_source"], "rejected", failed_only=True)
            if failed and not any(proof["defect_quote"].strip() in span or span in proof["defect_quote"]
                                  for span in failed):
                issue = "preference_repair_unrelated_to_failure"
    audit["design_issue"] = issue
    check = preference_pair_verdict(selected)
    if not issue and accepted(check) and min(check["scores"].values()) / 5 < threshold:
        issue = "preference_score_below_threshold"
        if repair:
            audit["design_issue"] = issue
    if issue:
        reason = check["reason"] if issue in check["reason"] else check["reason"] + "; " + issue
        check = {**check, "keep": False, "reason": reason}
    return selected, check


def comparison_evidence_digest(row):
    return candidate_digest({name: row.get(name) for name in (
        "id", "source_id", "preference", "preference_assessment", "preference_negative_source", "preference_design")})


def repair_assessment_matches(row, observation):
    """Ensure export still represents the same blind decision and inspected media."""
    audit = row.get("preference_assessment", {})
    if "repair_check" not in audit:
        return row["preference"]["dimension"] == "correctness"
    labels = comparison_labels(row["id"])
    raw = observation["raw_response"]
    if observation.get("submission_contract") == "preference_comparison_flat_v1":
        raw = parse_comparison_submission(raw, contrast_required=False, repair=True)
    else:
        raw = comparison_body(raw)
    return (not audit.get("design_issue") and observation["labels"] == labels
            and raw["preferred"] == labels["chosen"] == audit["preferred"]
            and raw["reason"] == audit["comparison_reason"]
            and all(raw[label] == row["preference"][side] for side, label in labels.items())
            and bind_repair_quotes(row, raw["repair_check"]) == audit["repair_check"]
            and (not row.get("images") or observation["independent_image_read"]["images"] == row["images"]))
