"""Map a lead's task decision to the original scored, evidence-bound review."""

from jsonschema import Draft202012Validator

from .review_evolution import review_evolution_schema, render_review_memory_item


def partition_repair_memory(raw, *, all_actions=False, isolate_proposals=False):
    """Keep unusable experience separate from the decision and its evidence."""
    if (not isinstance(raw, dict) or (not all_actions and raw.get("action") != "repair")
            or not isinstance(raw.get("memory_items"), list)):
        return raw, []
    kept, withheld = [], []
    for item in raw["memory_items"]:
        try:
            render_review_memory_item(item)
        except ValueError as error:
            if isolate_proposals or str(error) == "reasoning_bank_invalid_dialogue_context_assignment":
                withheld.append(item)
                continue
            # Earlier recipes validated other proposal errors together with the decision.
        kept.append(item)
    return ({**raw, "memory_items": kept} if withheld else raw), withheld


def goal_schema(checks, *, track_issues=False, reading_impact=False, linked_repair=False, restore=False,
                direct_edit=False):
    quality = review_evolution_schema()["properties"]
    verdict = quality["verdict"]["properties"]
    correction = {
        "turn": {"type": "integer", "minimum": 1},
        "anchor": {"type": "string", "description": "逐字引用用户原话或已知依据。"},
        "defect": {"type": "string", "description": "逐字引用本轮出错的答案或推断。"},
        "retain": {"type": "string", "description": "逐字引用正确片段，无则留空。"},
        "guidance": {"type": "string", "description": "用依据或反例引导作者修正。"},
    }
    if linked_repair:
        if direct_edit:
            correction["replacement"] = {"type": "string",
                "description": "单处修正可直接给 defect 的替换正文。交给作者或涉及多处时填空字符串。"}
        correction["also_repair"] = {"type": "array", "items": {"type": "string"},
            "description": "除 defect 以外，应由作者同时修正的完整原句编号（R 或 A）。没有则空数组。"}
    fields = {
        "action": {"type": "string", "enum": ["release", "check", "repair", "hold"]},
        "reason": verdict["reason"],
        "grounded": verdict["grounded"],
        "reasoning_valid": verdict["reasoning_valid"],
        "scores": verdict["scores"],
        "checks": checks,
        "correction": {"type": "array", "items": {"type": "object", "properties": correction,
                       "required": list(correction), "additionalProperties": False}},
        "memory_items": quality["memory_proposal"]["properties"]["memory_items"],
    }
    if restore:
        fields["action"]["enum"].append("restore")
        fields["restore"] = {"type": "array", "items": {"type": "string"},
                             "description": "只在 restore 时选择 draft_changes 中要恢复原文的片段键。其余填 []。"}
    if track_issues:
        fields["watch"] = {"type": "array", "description": "本稿发现的疑点，无则留空数组。", "items": {
            "type": "object", "additionalProperties": False, "required": ["concern", "references"],
            "properties": {"concern": {"type": "string"},
                           "references": {"type": "array", "items": {"type": "string"},
                                          "description": "相关原句编号，如 R1.3、A1.5。"}}}}
        if reading_impact:
            watch = fields["watch"]["items"]
            watch["properties"]["impact"] = {"type": "string", "enum": ["style", "resolved", "material"],
                "description": "style 仅表达偏好，resolved 已用原文排除疑点，material 会改变读者结论或实际做法。"}
            watch["required"].append("impact")
    return {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}


def goal_example(example, *, track_issues=False):
    """Keep the frozen practice dialogue in the active tool's vocabulary."""
    patch = []
    if example["turn"]:
        patch.append({**{k: example[k] for k in ("turn", "anchor", "defect", "retain")},
                      "guidance": " ".join(example["task_notes"])})
    watch = [{"concern": example["reason"], "references": []}] if patch else []
    return {"action": "repair" if patch else ("release" if example["keep"] else "hold"),
            "scores": {k: example[k] for k in ("correctness", "reasoning", "grounding", "instruction", "safety")},
            **{k: example[k] for k in ("reason", "grounded", "reasoning_valid", "checks", "memory_items")},
            "correction": patch, **({"watch": watch} if track_issues else {})}


def expand_goal_decision(raw, checks):
    """Only structural fields are derived. Never guess a score, action, or factual judgment."""
    # Some compatible servers use "reasoning" for the tool's rationale.
    # Keep the signed submission intact. Dual keys fail the closed schema.
    if isinstance(raw, dict) and "reasoning" in raw and "reason" not in raw:
        raw = raw.copy()
        raw["reason"] = raw.pop("reasoning")
    # A provider may emit an empty reasoning placeholder on nested tool
    # records too. A non-empty second rationale still needs disambiguation.
    if isinstance(raw, dict) and isinstance(raw.get("correction"), list) and len(raw["correction"]) == 1:
        correction = raw["correction"][0]
        if isinstance(correction, dict):
            placeholders = {k for k in ("reasoning", "defect_note") if correction.get(k) == ""}
            # Some local engines encode this blank annotation as JSON null.
            if "defect_note" in correction and correction["defect_note"] is None:
                placeholders.add("defect_note")
            if placeholders:
                correction = {k: v for k, v in correction.items() if k not in placeholders}
                raw = {**raw, "correction": [correction]}
            # For a correction the original explanation can serve both uses.
            # Never infer approval, create a new explanation or waive grounding.
            if raw.get("action") == "repair" and "reason" not in raw:
                raw = {**raw, "reason": correction.get("guidance")}
    tracked = isinstance(raw, dict) and "watch" in raw
    impact = tracked and isinstance(raw["watch"], list) and any(
        isinstance(item, dict) and "impact" in item for item in raw["watch"])
    linked = tracked and isinstance(raw.get("correction"), list) and any(
        isinstance(item, dict) and "also_repair" in item for item in raw["correction"])
    restore = tracked and "restore" in raw
    direct_edit = linked and any(isinstance(item, dict) and "replacement" in item for item in raw["correction"])
    if not Draft202012Validator(goal_schema(checks, track_issues=tracked, reading_impact=impact,
                                            linked_repair=linked, restore=restore, direct_edit=direct_edit)).is_valid(raw):
        raise ValueError("invalid_goal_decision")
    if restore and ((raw["action"] == "restore") != bool(raw["restore"])
                    or len(set(raw["restore"])) != len(raw["restore"])):
        raise ValueError("invalid_draft_restore")
    repair = raw["action"] == "repair"
    if len(raw["correction"]) != int(repair):
        raise ValueError("invalid_goal_correction")
    focus = {"turn": 0, "anchor": "", "defect": "", "retain": ""}
    notes = []
    if repair:
        patch, = raw["correction"]
        focus = {k: patch[k] for k in focus}
        notes = [patch["guidance"]]
    return {"keep": raw["action"] in {"release", "check"}, **raw["scores"], **focus,
            **{k: raw[k] for k in ("reason", "grounded", "reasoning_valid", "checks", "memory_items")},
            "task_notes": notes, "memory_status": "proposed" if raw["memory_items"] else "no_update"}
