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


def teacher_submission(current, assistant, tool):
    """All replacements succeed together. A non-edit never rewrites a channel."""
    proposal = read_edit_tool({**assistant, "content": ""}, tool["function"]["name"],
                              tool["function"]["parameters"])
    updated = deepcopy(current)
    for field, key in (("reasoning", "reasoning_content"), ("answer", "content")):
        changes = [{"old_text": e["old_text"], "new_text": e["new_text"]}
                   for e in proposal["edits"] if e["field"] == field]
        if changes:
            updated[key], _ = replace_local_passages(current[key], changes)
    receipt = {"status": "proposed" if proposal["edits"] else "unchanged",
               "notes": proposal["notes"], "changes": proposal["edits"],
               "before": dialogue_digest(current), "after": dialogue_digest(updated)}
    return updated, receipt
