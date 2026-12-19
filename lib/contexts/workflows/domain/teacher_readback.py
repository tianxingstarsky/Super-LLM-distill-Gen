"""Bind the author's post-notebook edits to the two channels of one turn."""
from copy import deepcopy
from difflib import SequenceMatcher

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


def source_edit_tool(version=1):
    edits = edit_schema(answer_required=True)["properties"]["edits"]
    if version == 2:
        return {"type": "function", "function": {
            "name": "edit_source_draft", "strict": True,
            "description": "submit 一次提交全部局部修改送审。edit 先应用，再看实际改动继续编辑。"
                           "reasoning 对应推导，answer 对应答复。old_text 复制当前稿唯一连续原文，"
                           "new_text 直接接回，删除可留空。view 回看全文，undo 撤回上一组，"
                           "accept 原样送审，hold 待核。后四种动作 edits 留空。reason 写依据，不入稿。",
            "parameters": strict_tool_schema({"type": "object", "properties": {
                "action": {"type": "string", "enum": ["submit", "edit", "view", "undo", "accept", "hold"]},
                "reason": {"type": "string"}, "edits": edits}})}}
    return {"type": "function", "function": {
        "name": "edit_source_draft", "strict": True,
        "description": "edit 对当前稿提交一组互不重叠的局部替换。reasoning 是推导，answer 是正式答复。"
                       "old_text 逐字复制一个唯一连续片段，new_text 是接回原处的文字，删除旁白时可留空。"
                       "accept 接受当前稿，hold 暂存待核，两者 edits 为空。reason 说明决定的依据，不写入稿件。",
        "parameters": strict_tool_schema({"type": "object", "properties": {
            "action": {"type": "string", "enum": ["edit", "accept", "hold"]},
            "reason": {"type": "string"}, "edits": edits}})}}


def retry_source_edits_tool():
    return {"type": "function", "function": {
        "name": "retry_source_edits", "strict": True,
        "description": "只重交上次回执列出的每一处冲突，edit 填原序号，old_text 逐字匹配当前稿，"
                       "new_text 完整替换这段原文。其余修改从暂存组恢复，整组重新校验。"
                       "action 选 edit 先应用或 submit 一起提交。",
        "parameters": strict_tool_schema({"type": "object", "properties": {
            "action": {"type": "string", "enum": ["edit", "submit"]},
            "corrections": {"type": "array", "items": {"type": "object", "properties": {
                "edit": {"type": "integer"}, "old_text": {"type": "string"},
                "new_text": {"type": "string"}}}}}})}}


def _retry_proposal(retry, pending):
    corrections = retry["corrections"]
    indices = [item["edit"] for item in corrections]
    if any(type(i) is not int for i in indices) or sorted(indices) != pending["indices"]:
        raise ValueError("source_edit_conflict_indices_mismatch")
    proposal = pending["proposal"]
    edits = list(proposal["edits"])
    for item in corrections:
        index = item["edit"] - 1
        edits[index] = {**edits[index], "old_text": item["old_text"], "new_text": item["new_text"]}
    return {**proposal, "edits": edits, "action": retry["action"], "retried": indices}


def source_edit_submission(current, assistant, tool, *, locate_conflicts=False, confirm_applied=False,
                           pending=None, keep_conflicts=False):
    proposal = read_edit_tool({**assistant, "content": ""}, tool["function"]["name"],
                              tool["function"]["parameters"])
    if pending is not None:
        proposal = _retry_proposal(proposal, pending)
    # A submit after a successful edit can explicitly refer to the current
    # working copy. This never applies a patch or certifies its correctness.
    if (confirm_applied and proposal["action"] == "submit" and not proposal["edits"]
            and proposal["reason"].strip()):
        return current, {**proposal, "action": "accept", "submitted_current": True}
    if (proposal["action"] in {"edit", "submit"}) != bool(proposal["edits"]) or not proposal["reason"].strip():
        raise ValueError("source_edit_inconsistent_decision")
    try:
        return replace_channels(current, proposal["edits"], allow_omissions=True), proposal
    except ValueError as error:
        overlap = keep_conflicts and str(error) == "knowledge_reasoning_editor_overlapping_edits"
        if not locate_conflicts or (not overlap and str(error) not in (
                "knowledge_reasoning_editor_stale_edit", "knowledge_reasoning_editor_ambiguous_edit")):
            raise
        conflicts = _quote_conflicts(current, proposal["edits"], locate_overlap=keep_conflicts)
        step = {"action": "invalid", "reason": str(error), "edits": [], "conflicts": conflicts}
        if keep_conflicts and conflicts:
            step["retry_group"] = {"proposal": proposal, "indices": [item["edit"] for item in conflicts]}
        return current, step


def _quote_conflicts(current, edits, *, locate_overlap=False):
    """Offer read-only context for failed anchors. Never apply or guess a replacement."""
    conflicts = []
    ranges = []
    for index, edit in enumerate(edits, 1):
        text = current["reasoning_content" if edit["field"] == "reasoning" else "content"]
        quote = edit["old_text"]
        start = text.find(quote)
        item = {"edit": index, "field": edit["field"]}
        if start == -1:
            item["issue"] = "missing"
            # Bound the comparison even if a proposal quotes an entire long draft.
            match = SequenceMatcher(None, text, quote[:160]).find_longest_match()
            if match.size >= 8:
                item["nearby"] = text[max(0, match.a - 64):match.a + match.size + 64]
        else:
            other = text.find(quote, start + 1)
            if other == -1:
                if locate_overlap:
                    ranges.append((edit["field"], start, start + len(quote), index))
                continue
            item["issue"] = "ambiguous"
            item["nearby"] = [text[max(0, pos - 64):pos + 96] for pos in (start, other)]
        conflicts.append(item)
    # Mark both sides, including ranges nested in a longer replacement.
    furthest = None
    overlapping = set()
    for field, start, end, index in sorted(ranges):
        if furthest and furthest[0] == field and start < furthest[1]:
            overlapping.update((furthest[2], index))
            if end <= furthest[1]:
                continue
        furthest = field, end, index
    for index in overlapping:
        conflicts.append({"edit": index, "field": edits[index - 1]["field"], "issue": "overlap"})
    return sorted(conflicts, key=lambda item: item["edit"])


def open_source_draft_tool():
    return {"type": "function", "function": {
        "name": "open_source_draft", "strict": True,
        "description": "留下未见稿时对问题的独立判断，打开待核对的推导和答复。"
                       "basis 供主编自己对照，不作为标准答案或训练内容。",
        "parameters": strict_tool_schema({"type": "object", "properties": {"basis": {"type": "string"}}})}}


def source_draft_basis(reply, tool):
    proposal = read_edit_tool({**reply, "content": ""}, tool["function"]["name"],
                              tool["function"]["parameters"])
    if not proposal["basis"].strip():
        raise ValueError("source_editor_missing_basis")
    return proposal["basis"]


def source_lookup_tool():
    return {"type": "function", "function": {
        "name": "lookup_source", "strict": True,
        "description": "在本题同一份已认证材料中查证。query 填原文关键词，空字符串查看所选段落的邻文。"
                       "返回的命中供核对，不能证明未查到的结论。",
        "parameters": strict_tool_schema({"type": "object", "properties": {"query": {"type": "string"}}})}}


def source_lookup_query(reply, tool):
    query = read_edit_tool({**reply, "content": ""}, tool["function"]["name"],
                           tool["function"]["parameters"])["query"].strip()
    if len(query) > 500 or "\x00" in query:
        raise ValueError("invalid_generation_source_query")
    return query


def changed_passages(previous, current, edits, *, radius=96):
    """Show the actual joins, mapping offsets from the pre-edit text to the updated version."""
    result = {}
    for field, key in (("reasoning", "reasoning_content"), ("answer", "content")):
        positions = sorted((previous[key].index(edit["old_text"]), edit) for edit in edits if edit["field"] == field)
        if not positions:
            continue
        windows, shift = [], 0
        for offset, edit in positions:
            start = offset + shift
            end = start + len(edit["new_text"])
            shift += len(edit["new_text"]) - len(edit["old_text"])
            left, right = max(0, start - radius), min(len(current[key]), end + radius)
            if windows and left <= windows[-1][1]:
                windows[-1] = windows[-1][0], max(right, windows[-1][1])
            else:
                windows.append((left, right))
        result[field] = [current[key][a:b] for a, b in windows]
    return result


def replace_channels(current, edits, *, allow_omissions=False):
    """Validate all edits against the original two fields before returning a new turn."""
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
    updated = replace_channels(current, proposal["edits"])
    receipt = {"status": "proposed" if proposal["edits"] else "unchanged",
               "notes": proposal["notes"], "changes": proposal["edits"],
               "before": dialogue_digest(current), "after": dialogue_digest(updated)}
    return updated, receipt
