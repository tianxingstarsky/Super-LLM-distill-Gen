"""Resolve author-selected quotations against the learner's actual passage."""
import re

from .authored_submission import strict_tool_schema
from .knowledge_reasoning_editor import read_edit_tool


def reading_tool(*, drafting):
    text = {"type": "string"}
    fields = {"reasoning": text, "answer": text}
    if drafting:
        fields["quotes"] = {"type": "array", "items": {"type": "object",
                            "properties": {"start": text, "end": text}}}
    return {"type": "function", "function": {
        "name": "draft_reading" if drafting else "finish_reading",
        "description": ("提交推导和回答草稿。quotes 中的开头和结尾须能逐字定位。推导用 [[1]] 等引入原句。"
                        if drafting else "提交展开后的推导和答复。推导用 [[1]] 等引用已核实的原句。"),
        "strict": True, "parameters": strict_tool_schema({"type": "object", "properties": fields})}}


def _locate(passage, anchor):
    start, end = anchor["start"], anchor["end"]
    if not start.strip() or end and not end.strip():
        raise ValueError("reading_empty_anchor")
    left = passage.find(start)
    if left < 0:
        raise ValueError("reading_missing_anchor")
    if passage.find(start, left + 1) >= 0:
        raise ValueError("reading_ambiguous_anchor")
    right = left + len(start)
    if end and not start.endswith(end):
        close = passage.find(end, right)
        if close < 0:
            raise ValueError("reading_missing_end")
        right = close + len(end)
        boundary = re.search(r"\r?\n[ \t]*\r?\n", passage[right:])
        if passage.find(end, close + 1, right + boundary.start() if boundary else len(passage)) >= 0:
            raise ValueError("reading_ambiguous_end")
    original = passage[left:right]
    if re.search(r"\r?\n[ \t]*\r?\n", original):
        raise ValueError("reading_split_quote")
    return {"start": left, "end": right, "text": original}


def compose_passages(reply, tool, passage, quotes=None):
    """Substitute only registered references, once, without reparsing the original words."""
    fn = tool["function"]
    submission = read_edit_tool(reply, fn["name"], fn["parameters"])
    if quotes is None:
        quotes = [_locate(passage, anchor) for anchor in submission["quotes"]]
    mentions = {"reasoning": [], "answer": []}

    def insert(match):
        index = int(match[1])
        if not 1 <= index <= len(quotes):
            raise ValueError("reading_unknown_quote")
        mentions[field].append(index)
        return quotes[index - 1]["text"]

    composed = {}
    for field in mentions:
        body = submission[field].strip()
        if not body:
            raise ValueError("reading_missing_channel")
        composed[field] = re.sub(r"\[\[([0-9]+)\]\]", insert, body)
    if not mentions["reasoning"]:
        raise ValueError("reading_unreferenced_reasoning")
    return composed, quotes, mentions
