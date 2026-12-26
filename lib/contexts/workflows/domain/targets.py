"""Training objectives and export contracts, independent of UI and storage."""
from __future__ import annotations

from lib.domain.workflow_quality import accepted, same_answer, text_issue, verdict
from .preference_gain import GAIN_DIMENSIONS, revision_gain_issue

TARGETS = ("cpt", "sft", "dpo", "rlaif", "gsm8k", "cot", "orpo", "agent", "multiturn")
PREFERENCE_TARGETS = frozenset({"dpo", "rlaif", "orpo"})
INPUT_EXTENSIONS = frozenset({".md", ".txt", ".tex", ".latex", ".pdf", ".docx", ".json", ".jsonl", ".png", ".jpg", ".jpeg", ".webp"})
STAGES = {
    "ingest": "解析与来源检查",
    "director": "对话设计与调度",
    "cpt": "CPT 语料整理",
    "sft": "SFT 生成与验证",
    "multiturn": "多轮对话生成与一致性验证",
    "agent": "Agent 轨迹重放与剪枝",
    "preference": "DPO / RLAIF / ORPO 偏好打分",
    "gsm8k": "GSM8K 算术核验",
    "cot": "CoT 推理核对",
    "trim": "推理链修剪与核验",
    "jev": "JEV 评分",
    "review": "评分与修正",
    "package": "质量汇总与打包",
}

TRAINING_FIELDS = {
    "cpt": ("text",),
    "sft": ("messages",),
    "multiturn": ("messages",),
    "agent": ("messages",),
    "dpo": ("prompt", "chosen", "rejected"),
    "orpo": ("prompt", "chosen", "rejected"),
    "gsm8k": ("question", "answer"),
    "cot": ("question", "reasoning", "answer"),
    "rlaif": ("prompt", "responses", "criterion"),
}


def preference_score_issue(pair: dict) -> str | None:
    """DPO/ORPO labels must agree with the scores used to choose a response."""
    manual = pair.get("review_repair", {})
    if manual.get("mode") == "human" and manual.get("status") == "accepted" and manual.get("approved") is True:
        from hashlib import sha256
        from lib.domain.workflow_quality import canonical, conversation_issue
        from math import isfinite
        try:
            payload = {key: pair[key] for key in ("prompt", "chosen", "rejected")}
            if pair.get("tools"):
                payload["tools"] = pair["tools"]
            score, threshold = manual["score"], manual["score_threshold"]
            if (type(score) not in {int, float} or type(threshold) not in {int, float}
                    or not isfinite(score) or not isfinite(threshold) or not 0 <= threshold <= score <= 1
                    or manual.get("candidate_sha256") != sha256(canonical(payload).encode()).hexdigest()
                    or conversation_issue([*pair["prompt"], *pair["chosen"]])
                    or conversation_issue([*pair["prompt"], *pair["rejected"]])
                    or same_answer(pair["chosen"][-1]["content"], pair["rejected"][-1]["content"])):
                return "manual_preference_evidence_invalid"
            return None
        except (KeyError, TypeError, IndexError):
            return "manual_preference_evidence_invalid"
    evidence = pair.get("preference")
    if not isinstance(evidence, dict) or evidence.get("dimension") not in GAIN_DIMENSIONS:
        return "preference_score_evidence_missing"
    checks = (evidence.get("chosen"), evidence.get("rejected"))
    for check in checks:
        try:
            verdict(check)
        except ValueError:
            return "preference_score_evidence_missing"
        if check["correctness"] != check["scores"]["correctness"]:
            return "preference_correctness_score_mismatch"
    if not accepted(checks[0]):
        return "preference_chosen_not_accepted"
    return _preference_gap_issue(pair, evidence, checks)


def _preference_gap_issue(pair, evidence, checks):
    dimension = evidence["dimension"]
    audit = pair.get("preference_assessment")
    if dimension != "correctness" or (isinstance(audit, dict) and "repair_check" in audit):
        if issue := revision_gain_issue(pair):
            return issue
        if audit.get("design_issue"):
            return audit["design_issue"]
    gap = evidence.get("minimum_gap")
    if (type(gap) is not int or gap < 2
            or checks[0]["scores"][dimension] - checks[1]["scores"][dimension] < gap):
        return "preference_gap_mismatch"
    return None


def rlaif_feedback_issue(pair: dict) -> str | None:
    """Check that the AI label and its saved evidence describe one preference."""
    if not isinstance(pair, dict):
        return "rlaif_feedback_evidence_missing"
    preference, feedback = pair.get("preference"), pair.get("rlaif")
    if not isinstance(preference, dict) or not isinstance(feedback, dict):
        return "rlaif_feedback_evidence_missing"
    dimension = preference.get("dimension")
    if dimension not in GAIN_DIMENSIONS or feedback.get("criterion") != dimension:
        return "rlaif_criterion_mismatch"
    if feedback.get("judge") != "jev":
        return "rlaif_feedback_origin_missing"
    checks = (preference.get("chosen"), preference.get("rejected"))
    for name, check in zip(("chosen", "rejected"), checks):
        if not isinstance(check, dict) or not isinstance(check.get("scores"), dict):
            return "rlaif_feedback_evidence_missing"
        try:
            verdict(check)
        except ValueError:
            return "rlaif_feedback_evidence_missing"
        score = check.get("correctness")
        if type(score) is not int or not 1 <= score <= 5 or check["scores"].get("correctness") != score:
            return "rlaif_correctness_score_mismatch"
        reason = check.get("reason")
        if text_issue(reason) or feedback.get(f"{name}_feedback") != reason:
            return "rlaif_feedback_reason_mismatch"
        if feedback.get(f"{name}_dimensions", check["scores"]) != check["scores"]:
            return "rlaif_feedback_dimensions_mismatch"
    if not accepted(checks[0]):
        return "rlaif_chosen_not_accepted"
    if issue := _preference_gap_issue(pair, preference, checks):
        return "rlaif_" + issue
    chosen, rejected = pair.get("chosen"), pair.get("rejected")
    if (not isinstance(chosen, list) or not isinstance(rejected, list) or
            not chosen or not rejected or not isinstance(chosen[-1], dict) or
            not isinstance(rejected[-1], dict) or
            not isinstance(chosen[-1].get("content"), str) or
            not isinstance(rejected[-1].get("content"), str) or
            same_answer(chosen[-1]["content"], rejected[-1]["content"])):
        return "rlaif_distinct_responses_required"
    return None


def rlaif_record(pair: dict) -> dict:
    """Render scored AI feedback; this is not an RL rollout or reward."""
    issue = rlaif_feedback_issue(pair)
    if issue:
        raise ValueError(issue)
    preference = pair["preference"]
    dimension = preference["dimension"]
    return {
        "prompt": pair["prompt"],
        "responses": [
            {"response": pair["chosen"], "preference_rank": 1,
             "score": preference["chosen"]["scores"][dimension],
             "feedback": pair["rlaif"]["chosen_feedback"],
             "dimensions": preference["chosen"]["scores"]},
            {"response": pair["rejected"], "preference_rank": 2,
             "score": preference["rejected"]["scores"][dimension],
             "feedback": pair["rlaif"]["rejected_feedback"],
             "dimensions": preference["rejected"]["scores"]},
        ],
        "criterion": pair["rlaif"]["criterion"],
    }


def rlaif_reward_model_record(pair: dict) -> dict:
    """Project checked AI labels to the explicit preference format used by TRL."""
    issue = rlaif_feedback_issue(pair)
    if issue:
        raise ValueError(issue)
    result = {key: pair[key] for key in ("prompt", "chosen", "rejected")}
    if pair.get("tools"):
        result["tools"] = pair["tools"]
    return result


def training_record(target: str, row: dict) -> dict:
    """Project a quality record into exactly the selected trainer's schema."""
    if target not in TRAINING_FIELDS:
        raise ValueError("unknown_training_target")
    if target == "rlaif":
        payload = rlaif_record(row)
    else:
        payload = {key: row[key] for key in TRAINING_FIELDS[target]}
    if target in {"sft", "multiturn", "dpo"} and row.get("images"):
        payload["images"] = row["images"]
    if row.get("tools"):
        payload["tools"] = row["tools"]
    return payload
