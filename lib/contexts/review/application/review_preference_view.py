"""One canonical pair review, projected into each requested training format."""
from copy import deepcopy
from lib.domain.workflow_quality import accepted
from ..domain.candidate_content import candidate_digest
from ..domain.preference_candidates import rlaif_view, unscored_preference
from ..domain.preference_comparison import (
    assessed_comparison, comparison_evidence_digest, comparison_input_issue, comparison_labels,
    parse_comparison_submission, checks_revision,
)
from lib.contexts.workflows.contracts import PREFERENCE_TARGETS, rlaif_feedback_issue


def review_preference_once(port, recipe, config, original, instruction):
    """Collect one observation. Only positively confirmed pairs can be released."""
    row = unscored_preference(original)
    for name in ("judge", "review_repair", "review_observation", "experience_observation"):
        row.pop(name, None)
    issue = comparison_input_issue(row, recipe)
    evidence = None if issue else port.evidence(row)
    if evidence is None:
        issue = issue or "review_repair_source_evidence_unavailable"
    observation = ({"status": "not_called", "reason": issue, "model_called": False}
                   if issue else port.review_once("dpo", row, evidence, instruction))
    observation.update(origin="single_pass_preference", labels=comparison_labels(row["id"]))
    check = None
    if observation["status"] == "received":
        try:
            raw = observation["raw_response"]
            repair = checks_revision(row, recipe)
            if observation.get("submission_contract") == "preference_comparison_flat_v1":
                raw = parse_comparison_submission(raw, contrast_required=not row.get("preference_negative_source"),
                                                  repair=repair)
            row, check = assessed_comparison(row, raw,
                design=recipe["preference_design"], threshold=config["score_threshold"], repair=repair)
        except ValueError as error:
            observation.update(status="invalid", error=str(error))
        else:
            observation.update(status="observed", verdict=deepcopy(check))
            row["judge"] = deepcopy(check)
    keep = bool(check and accepted(check))
    review_status = ("accepted" if keep else "rejected") if check else observation["status"]
    reason = issue or (check["reason"] if check else observation.get("error", "preference_review_unavailable"))
    candidate_hash = candidate_digest(port.payload("dpo", row)) if all(
        side in row for side in ("prompt", "chosen", "rejected")) else None
    row["review_observation"] = observation
    row["review_repair"] = {
        "mode": "auto", "node": "review", "policy_version": 1, "preference_review_version": 1,
        "status": "released_advisory" if keep else "rejected", "review_status": review_status,
        "attempts": 0, "history": [], "candidate_sha256": candidate_hash,
        "config_sha256": candidate_digest(config), "observation_sha256": candidate_digest(observation),
        "comparison_sha256": comparison_evidence_digest(row), "reason": reason,
        "score": min(check["scores"].values()) / 5 if check else None,
        **({"verdict": deepcopy(check)} if check else {})}
    if keep:
        row.pop("reason", None)
    else:
        row.update(status="quarantined", reason=issue or
                   (row.get("preference_assessment") or {}).get("design_issue")
                   or "preference_review_" + review_status)
    row["experience_observation"] = port.record_advisory_observation("dpo", row)
    row["_review_target"] = "dpo"
    return [row]


def preference_view(row, target, recipe):
    projected = {**row, "_review_target": target}
    if target == "rlaif" and row.get("preference"):
        projected = rlaif_view(projected, judge_role=("jev" if recipe.get("package_review", {}).get("enabled")
                                                      else "generation"))
        if recipe.get("preference_review_version") == 1 and projected.get("status") == "eligible":
            if issue := rlaif_feedback_issue(projected):
                projected.update(status="quarantined", reason=issue)
    return projected


class ReviewPreferenceView:
    def __init__(self, reviewer, recipe):
        self._reviewer, self._recipe = reviewer, recipe

    def execute(self, item):
        target = item["target"]
        if (target not in PREFERENCE_TARGETS or self._recipe.get("preference_design_version") not in {1, 2, 3}
                or self._recipe["review_repair"]["mode"] != "auto"):
            return self._reviewer.execute(item)
        neutral = {**deepcopy(item), "target": "dpo"}
        rows = self._reviewer.execute(neutral)
        return [preference_view(row, target, self._recipe) for row in rows]
