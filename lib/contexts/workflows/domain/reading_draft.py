"""Apply an author's sparse edits to a marked draft before rendering quotations."""
from lib.contexts.review.contracts import review_fragments

from .authored_submission import strict_tool_schema


def draft_edit_tool(text):
    changes = {"type": "array", "items": {"type": "object", "properties": {
        "target": {"type": "string", "description": text["target"]},
        "action": {"type": "string", "enum": ["replace", "append"], "description": text["action"]},
        "text": {"type": "string", "description": text["text"]},
    }}}
    return {"type": "function", "function": {
        "name": "finish_reading", "description": text["description"], "strict": True,
        "parameters": strict_tool_schema({"type": "object", "properties": {
            "reader_check": {"type": "string", "description": text["reader_check"]},
            "edits": changes,
        }})}}


def draft_fragments(marked):
    """Keep quote markers and their full source spans together, including sentence boundaries."""
    parts = {}
    for field, prefix in (("reasoning", "R"), ("answer", "A")):
        pending, index = "", 1
        for piece in review_fragments(marked[field].strip()):
            pending += piece
            if pending.rfind("<q>") > pending.rfind("</q>"):
                continue
            parts[f"{prefix}{index}"] = pending
            pending, index = "", index + 1
        if pending:
            raise ValueError("reading_invalid_reference")
    return parts


def revise_draft(parts, edits):
    """Resolve every selection against the same draft. A rejected proposal changes nothing."""
    changes = {}
    for edit in edits:
        key, text = edit["target"], edit["text"]
        if key not in parts or key in changes:
            raise ValueError("reading_edit_invalid_selection")
        if not text.strip():
            raise ValueError("reading_edit_empty_text")
        original = parts[key]
        body = original.strip()
        start = len(original) - len(original.lstrip())
        end = start + len(body)
        if edit["action"] == "append":
            changes[key] = original[:end] + text + original[end:]
        else:
            changes[key] = original[:start] + text.strip() + original[end:]
    return {field: "".join(changes.get(k, v) for k, v in parts.items() if k.startswith(prefix))
            for field, prefix in (("reasoning", "R"), ("answer", "A"))}
