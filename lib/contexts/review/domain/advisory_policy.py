"""Authenticate policy-authorized delivery separately from reviewer approval."""
from .candidate_content import candidate_digest


def advisory_release_valid(row, payload, config, *, preference_review_version=None):
    """Bind an advisory delivery to its exact candidate and unchanged opinion.

    This receipt does not certify a passing grade. Existing structure and file
    integrity checks remain the caller's responsibility. A false/unknown model
    verdict is retained as an observation rather than rewritten into approval.
    """
    if not isinstance(row, dict):
        return False
    receipt, observation = row.get("review_repair"), row.get("review_observation")
    if (not isinstance(receipt, dict) or receipt.get("status") != "released_advisory"
            or type(receipt.get("policy_version")) is not int or receipt["policy_version"] != 1
            or not isinstance(observation, dict) or not observation or not isinstance(config, dict)):
        return False
    try:
        if "guided_rounds" in config:
            from lib.domain.workflow_quality import accepted, verdict
            check = verdict(observation["verdict"])
            if (row.get("status") != "eligible" or observation.get("status") != "observed"
                    or not accepted(check) or receipt.get("verdict") != observation["verdict"]
                    or min(check["scores"].values()) / 5 < config["score_threshold"]):
                return False
        if preference_review_version is not None or "preference_review_version" in receipt:
            from .preference_comparison import comparison_evidence_digest, repair_assessment_matches
            from .reviewed_failure import validate_reviewed_failure_pair
            from lib.contexts.workflows.contracts import preference_score_issue
            from lib.domain.workflow_quality import accepted, verdict
            if (type(receipt.get("preference_review_version")) is not int
                    or receipt["preference_review_version"] != 1 or preference_review_version not in (None, 1)
                    or observation.get("status") != "observed" or receipt.get("review_status") != "accepted"
                    or not accepted(verdict(observation["verdict"])) or receipt.get("verdict") != observation["verdict"]
                    or receipt.get("comparison_sha256") != comparison_evidence_digest(row)
                    or preference_score_issue(row)):
                return False
            source = row.get("preference_negative_source")
            if isinstance(source, dict) and source.get("version") in (2, 3):
                validate_reviewed_failure_pair(row)
                if not repair_assessment_matches(row, observation):
                    return False
        return (receipt.get("candidate_sha256") == candidate_digest(payload)
                and receipt.get("config_sha256") == candidate_digest(config)
                and receipt.get("observation_sha256") == candidate_digest(observation))
    except (KeyError, TypeError, ValueError, UnicodeError):
        return False
