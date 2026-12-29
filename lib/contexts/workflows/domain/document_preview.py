"""Render checked local edits, preserving the original turn as the only coordinate system."""
from .authored_submission import strict_tool_schema
from .channel_edits import changed_passages
from .dialogue import dialogue_digest
from .knowledge_reasoning_editor import read_edit_tool
from .document_patch import apply_document_patch, document_draft


def confirmation_tool():
    return {"type": "function", "function": {
        "name": "confirm_document", "strict": True,
        "description": "确认最近一次成功预览的推导和答复。只有核对后无需再改时才使用。",
        "parameters": strict_tool_schema({"type": "object", "properties": {
            "notes": {"type": "string", "description": "核对推导、结论及其适用条件的依据。仅记入回执。"}}})}}


def defer_document_tool():
    return {"type": "function", "function": {
        "name": "defer_document", "strict": True,
        "description": "本次修改还不能交付。保留预览并说明具体疑点或未完成的修改。",
        "parameters": strict_tool_schema({"type": "object", "properties": {
            "notes": {"type": "string", "description": "尚未解决的问题和下一步建议。"}}})}}


def document_proposal(reply, tool, draft):
    """A provider may split one proposed change set across parallel tool calls."""
    parts = [read_edit_tool({**reply, "content": "", "tool_calls": [call]},
                            "revise_document", tool["function"]["parameters"])
             for call in reply["tool_calls"]]
    if len(parts) == 1:
        return parts[0]
    if not all(part["edits"] for part in parts):
        raise ValueError("document_preview_mixed_actions")
    refs = [part["reasoning_ref"].strip() for part in parts if part["reasoning_ref"].strip()]
    if any(ref not in draft or not ref.startswith("R") for ref in refs):
        raise ValueError("document_reasoning_reference_invalid")
    return {"edits": [item for part in parts for item in part["edits"]],
            "reasoning_ref": refs[0] if refs else "", "also_read": refs[1:],
            "notes": "\n".join(part["notes"] for part in parts)}


def preview_document(current, hint, patch, channel, draft, related=()):
    ref = patch["reasoning_ref"].strip()
    if ref and (ref not in draft or not ref.startswith("R")):
        raise ValueError("document_reasoning_reference_invalid")
    edit = apply_document_patch(current, hint, patch, channel, draft)
    if edit.get("issue"):
        return edit, None
    receipt = edit["passage_edit"]
    replacements = {item["ref"]: item["new_text"].strip() for item in patch["edits"]}
    sections = [r for part in hint.get("sections", []) for r in part["refs"]]
    selected = dict.fromkeys([*sections, *replacements, *([ref] if ref else [])])
    # Show untouched neighbours as well. A misplaced edit can leave the error
    # one sentence away even when the assigned section passes structural checks.
    rows = [{"ref": key, "before": draft[key], "after": replacements.get(key, draft[key])}
            for key in selected]
    updated = {"content": edit["answer"], "reasoning_content": edit["reasoning"]}
    spans = receipt.get("document_positions", {}).get("spans")
    view = {"status": "preview", "written": False, "comparison": rows,
            "in_context": changed_passages(current, updated, receipt["changes"], spans=spans),
            "reasoning_changed": updated["reasoning_content"] != current["reasoning_content"],
            "answer_changed": updated["content"] != current["content"]}
    if spans:
        # Sentences quoted in a longer inference can have different roles.
        # Show the other occurrences, but never propagate edits into them.
        quoted = {draft[item["ref"]] for item in spans}
        view["other_occurrences"] = [
            key for key, text in draft.items()
            if key not in replacements and any(quote in text for quote in quoted)
        ]
        view["readback"] = ("已按原稿编号独立定位。请对照原文核实推导和答复，区分试探、转述和实际采用的结论。"
                            "相同引文的其他位置没有自动修改。若保留不同说法或版本归属，核对是否确有出处。")
    related = list(dict.fromkeys([*related, *patch.get("also_read", [])]))
    if related:
        view["related_reasoning"] = {key: replacements.get(key, draft[key]) for key in related}
    receipt["preview"] = {"version": 2 if spans else 1, "refs": list(replacements), "reasoning_ref": ref,
                          "related": list(related),
                          "view_sha256": dialogue_digest(view)}
    return edit, view


def preview_valid(before, after, hint, receipt):
    """Recompute the exact preview the author confirmed, including unedited text."""
    proof = receipt["preview"]
    draft = document_draft(before, hint["turn"], 1 if hint.get("sections") else 2)
    refs, changes = proof["refs"], receipt["changes"]
    steps = proof["steps"]
    ids = [key for step in steps for key in [step["tool_call_id"], *step.get("parallel_ids", [])]]
    # The closing decision may inspect the final preview, never make a sixth edit.
    closing = bool(steps and steps[-1].get("decision_only") is True)
    if (not refs or len(refs) != len(changes) or not proof["confirmation"].strip()
            or not 2 <= len(steps) <= (6 if closing else 5)
            or any(s.get("decision_only") for s in steps[:-1])
            or len(set(ids)) != len(ids) or steps[-1].get("parallel_ids")
            or steps[-1]["tool"] != "confirm_document" or steps[-1]["status"] != "confirmed"):
        return False
    index = len(steps) - 2
    while index > 0 and steps[index]["status"] == "confirmation_rejected":
        if steps[index]["tool"] != "confirm_document" or steps[index].get("parallel_ids"):
            return False
        index -= 1
    if (steps[index]["tool"] != "revise_document" or steps[index]["status"] != "preview"
            or any(s["preview_sha256"] != proof["view_sha256"] for s in steps[index:])):
        return False
    patch = {"edits": [{"ref": ref, "new_text": change["new_text"]} for ref, change in zip(refs, changes)],
             "notes": "", "reasoning_ref": proof["reasoning_ref"]}
    channel = proof["channel"]
    if channel not in ("content", "reasoning_content") or hint["passage"] not in before[channel]:
        return False
    try:
        restored, _ = preview_document(before, hint, patch, channel, draft, proof["related"])
    except ValueError:
        return False
    replay = restored["passage_edit"]
    return (all(replay[k] == receipt[k] for k in ("before", "after", "field", "changes"))
            and dialogue_digest(replay.get("document_positions")) == dialogue_digest(receipt.get("document_positions"))
            and all(proof[k] == value for k, value in replay["preview"].items())
            and restored["answer"] == after["content"] and restored["reasoning"] == after["reasoning_content"])


_RECOVERY = {
    "knowledge_reasoning_editor_invalid_schema": "edits 要传对象数组，不要把数组编码成字符串。每项只含 ref 和 new_text。",
    "knowledge_reasoning_editor_unchanged_edit": "未变化的原句不用提交。想恢复原文也直接省略该项。",
    "knowledge_reasoning_editor_ambiguous_edit": "原句在正文里重复出现。请核对唯一定位，不能猜测位置。",
    "knowledge_reasoning_editor_overlapping_edits": "有重复或重叠的落点，每个位置只提交一次。",
    "document_edit_scope_mismatch": "答案只改 assigned 内的编号，每组都要有实质修改；依据不足可以暂存。",
    "passage_target_unchanged": "原有 target 仍在，请对照原句确认真正需要改的是哪一句。",
    "passage_retained_text_changed": "retain 指定的原文需要逐字保留。",
    "document_reasoning_reference_invalid": "reasoning_ref 指向本轮一个原始 R 编号，无关联可留空。",
    "document_preview_mixed_actions": "确认、暂存和修改不能同时提交。只提交需要改动的原句。",
}


def rejected_patch(reason, draft, patch):
    result = {"status": "not_applied", "written": False, "error": reason,
              "feedback": _RECOVERY.get(reason, "请检查字段和落点。") +
              "原稿没有改变。用原编号重交全部有效替换，说明写在 notes。"}
    if patch:
        result["comparison"] = [{"ref": item["ref"], "before": draft.get(item["ref"]),
                                 "after": item["new_text"],
                                 "unchanged": draft.get(item["ref"]) == item["new_text"].strip()}
                                for item in patch["edits"]]
    return result
