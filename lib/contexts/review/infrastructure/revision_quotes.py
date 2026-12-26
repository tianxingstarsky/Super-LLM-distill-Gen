"""Complete missing citations without buying another grade or changing a claim."""
from lib.contexts.models.contracts import (
    BudgetExceeded, ModelJSONError, ModelOutputLimitError, ModelQueueTimeout, ModelRequestError, ModelStreamError,
)
from lib.domain.workflow_quality import canonical
from ..domain.candidate_content import candidate_digest
from ..domain.preference_comparison import assessed_comparison, parse_comparison_submission
from ..domain.revision_pairs import checked_passages


def locate_missing_quotes(runtime, key, role, row, payload, observation):
    raw = observation["raw_response"]
    flat = observation.get("submission_contract") == "preference_comparison_flat_v1"
    try:
        parsed = parse_comparison_submission(raw, contrast_required=False, repair=True) if flat else raw
        proof = parsed.get("repair_check") if isinstance(parsed, dict) else None
        if (not isinstance(proof, dict) or proof.get("status") != "resolved"
                or all(str(proof.get(k, "")).strip() for k in ("defect_quote", "fix_quote"))):
            return observation
        result, _ = assessed_comparison(row, parsed, design=runtime.recipe["preference_design"],
            threshold=runtime.recipe["review_repair"]["score_threshold"], repair=True)
    except ValueError:
        return observation
    if result["preference_assessment"]["design_issue"] != "preference_repair_evidence_missing":
        return observation
    if proof["side"] != parsed["preferred"] or not proof["basis"].strip() or not proof["regression_check"].strip():
        return observation
    preference = result["preference"]
    high, low = (preference[k]["scores"] for k in ("chosen", "rejected"))
    dim = preference["dimension"]
    if high[dim] - low[dim] < preference["minimum_gap"] or any(high[k] < low[k] for k in high):
        return observation
    choices = {}
    for field, side in (("defect_quote", "rejected"), ("fix_quote", "chosen")):
        if not proof[field].strip():
            passages = checked_passages(row["preference_negative_source"], side)
            if not passages:
                return observation
            choices[field] = {str(i): text for i, text in enumerate(passages, 1)}
    if not choices:
        return observation
    schema = {"type": "object", "additionalProperties": False, "required": list(choices),
              "properties": {name: {"type": "string", "enum": ["", *options]}
                             for name, options in choices.items()}}
    note = ("保留刚才的决定、理由与评分，仅为缺少的引文选择已有原句编号。每项独立编号，"
            "原句须能直接支持刚才指出的差异，找不到填空字符串。可选原句：" + canonical(choices))
    patch_key = ["revision_quote_refs_v1", key, candidate_digest([raw, note])]
    try:
        refs = runtime.ask(patch_key, role, "workflow.preference_design_check", payload,
            model_stage="review", prompt_stage="preference", allow_reasoning_fallback=False,
            response_schema=schema, structured_response_attempts=1,
            review_exchange=({"role": "assistant", "content": canonical(raw)}, {"role": "system", "content": note}))
    except (BudgetExceeded, ModelJSONError, ModelOutputLimitError, ModelStreamError, ModelQueueTimeout, ModelRequestError):
        return observation
    if (not isinstance(refs, dict) or refs.keys() != choices.keys()
            or any(not isinstance(v, str) or v not in choices[k] for k, v in refs.items())):
        return observation
    quotes = {field: choices[field][v] for field, v in refs.items()}
    resolved = ({**raw, **{"repair_" + k: v for k, v in quotes.items()}} if flat else
                {**raw, "repair_check": {**proof, **quotes}})
    return {**observation, "raw_response": resolved, "quote_recovery": {
        "key": patch_key, "original_submission": raw, "choices": choices, "references": refs}}
