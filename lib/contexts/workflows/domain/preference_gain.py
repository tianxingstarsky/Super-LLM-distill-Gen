"""Evidence required to credit an improvement in a real same-context revision."""
from hashlib import sha256

from lib.domain.workflow_quality import canonical


GAIN_DIMENSIONS = ("correctness", "grounding", "reasoning", "instruction")


def repair_check_fields():
    return {
        "side": {"type": "string", "enum": ["A", "B", "none"]},
        "dimension": {"type": "string", "enum": [*GAIN_DIMENSIONS, "none"]},
        "defect_quote": {"type": "string"}, "fix_quote": {"type": "string"},
        "basis": {"type": "string"}, "regression_check": {"type": "string"},
        "status": {"type": "string", "enum": [
            "resolved", "unresolved", "regression", "unchanged", "uncertain"]},
    }


def _matches(response, quote):
    return any(quote in message.get(field, "") for message in response
               for field in ("content", "reasoning_content") if isinstance(message.get(field, ""), str))


def revision_gain_issue(pair):
    """A score difference alone never authenticates a repair or proves a blind win."""
    source = pair.get("preference_negative_source")
    if (not isinstance(source, dict) or source.get("kind") != "reviewed_failure"
            or (source.get("version"), source.get("origin")) not in (
                (2, "native_sft_review_evolution"), (3, "guided_revision"))):
        return "preference_revision_required"
    audit = pair.get("preference_assessment")
    if not isinstance(audit, dict) or audit.get("policy") != "single_pass_preference":
        return "preference_repair_check_invalid"
    proof = audit.get("repair_check")
    fields = repair_check_fields()
    if (not isinstance(proof, dict) or proof.keys() != fields.keys()
            or any(not isinstance(proof[k], str) or ("enum" in spec and proof[k] not in spec["enum"])
                   for k, spec in fields.items())):
        return "preference_repair_check_invalid"
    if proof["status"] != "resolved":
        return "preference_repair_" + proof["status"]
    evidence = pair["preference"]
    if proof["dimension"] not in GAIN_DIMENSIONS or proof["dimension"] != evidence["dimension"]:
        return "preference_repair_dimension_mismatch"
    if (not proof["basis"].strip() or not proof["regression_check"].strip()
            or not proof["defect_quote"].strip() or not proof["fix_quote"].strip()
            or proof["defect_quote"].strip() == proof["fix_quote"].strip()):
        return "preference_repair_evidence_missing"
    try:
        chosen, rejected = audit["responses"]
        if (proof["side"] not in ("A", "B") or proof["side"] != audit["preferred"]
                or proof["side"] != chosen["label"] or {chosen["label"], rejected["label"]} != {"A", "B"}):
            return "preference_ranking_disagrees"
        for side, assessment, field in (("chosen", chosen, "fix_quote"), ("rejected", rejected, "defect_quote")):
            if (assessment["verdict"] != evidence[side]
                    or assessment["response_sha256"] != sha256(canonical(pair[side]).encode()).hexdigest()
                    or not _matches(pair[side], proof[field].strip())):
                return "preference_repair_evidence_mismatch"
    except (KeyError, ValueError, AttributeError, TypeError):
        return "preference_repair_evidence_mismatch"
    high, low = evidence["chosen"]["scores"], evidence["rejected"]["scores"]
    if any(high[name] < low[name] for name in high):
        return "preference_revision_score_regression"
    return None
