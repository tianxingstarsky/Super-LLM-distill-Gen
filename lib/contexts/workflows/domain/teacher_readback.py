"""Bind the author's post-notebook edits to the two channels of one turn."""
from copy import deepcopy

from .authored_edits import edit_schema
from .authored_submission import strict_tool_schema
from .dialogue import dialogue_digest
from .knowledge_reasoning_editor import read_edit_tool, replace_local_passages


def teacher_edit_tool():
    edits = edit_schema(answer_required=True)["properties"]["edits"]
    return {"type": "function", "function": {
        "name": "submit_teacher_edits", "strict": True,
        "description": "读完验算回执后提交局部修订。reasoning 是原推导，answer 是原正文。"
                       "old_text 逐字复制字段内唯一的连续原文，new_text 给出可直接接回的文字。"
                       "notes 供审阅者了解核验依据和仍有疑问之处。",
        "parameters": strict_tool_schema({"type": "object", "properties": {
            "edits": edits, "notes": {"type": "string"}}})}}


def source_edit_tool():
    edits = edit_schema(answer_required=True)["properties"]["edits"]
    return {"type": "function", "function": {
        "name": "edit_source_draft", "strict": True,
        "description": "edit 对当前稿提交一组互不重叠的局部替换。reasoning 是推导，answer 是正式答复。"
                       "old_text 逐字复制一个唯一连续片段，new_text 是接回原处的文字，删除旁白时可留空。"
                       "accept 接受当前稿，hold 暂存待核，两者 edits 为空。reason 说明决定的依据，不写入稿件。",
        "parameters": strict_tool_schema({"type": "object", "properties": {
            "action": {"type": "string", "enum": ["edit", "accept", "hold"]},
            "reason": {"type": "string"}, "edits": edits}})}}


def source_edit_submission(current, assistant, tool):
    proposal = read_edit_tool({**assistant, "content": ""}, tool["function"]["name"],
                              tool["function"]["parameters"])
    if (proposal["action"] == "edit") != bool(proposal["edits"]) or not proposal["reason"].strip():
        raise ValueError("source_edit_inconsistent_decision")
    return _replace_channels(current, proposal["edits"], allow_omissions=True), proposal


def _replace_channels(current, edits, *, allow_omissions=False):
    updated = deepcopy(current)
    for field, key in (("reasoning", "reasoning_content"), ("answer", "content")):
        changes = [{"old_text": e["old_text"], "new_text": e["new_text"]}
                   for e in edits if e["field"] == field]
        if changes:
            updated[key], _ = replace_local_passages(current[key], changes, allow_omissions=allow_omissions)
    return updated


def teacher_submission(current, assistant, tool):
    """All replacements succeed together. A non-edit never rewrites a channel."""
    proposal = read_edit_tool({**assistant, "content": ""}, tool["function"]["name"],
                              tool["function"]["parameters"])
    updated = _replace_channels(current, proposal["edits"])
    receipt = {"status": "proposed" if proposal["edits"] else "unchanged",
               "notes": proposal["notes"], "changes": proposal["edits"],
               "before": dialogue_digest(current), "after": dialogue_digest(updated)}
    return updated, receipt
