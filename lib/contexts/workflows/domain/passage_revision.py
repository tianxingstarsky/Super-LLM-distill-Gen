"""Limit the author's editing authority to a grounded passage of the current draft."""
from copy import deepcopy
import json
import re

from .authored_submission import strict_tool_schema
from .dialogue import dialogue_digest
from .knowledge_reasoning_editor import omit_local_quotes, read_edit_tool, replace_local_passage


def _passage_schema(allow_expansion):
    fields = {"action": {"type": "string", "enum": ["replace", "defer"]}}
    if allow_expansion:
        fields["expanded_original"] = {"type": "string", "description":
            "只改 target 时留空。相邻文字也依赖同一错误时，逐字复制包含 target 的连续原文，避开 retain。"}
    fields["replacement"] = {"type": "string", "description": "直接嵌入选区的替换文字。暂存时留空。"}
    fields["reason"] = {"type": "string", "description": "暂存的原因。已修正时留空。"}
    return {"type": "object", "properties": fields, "required": ["action", "replacement", "reason"],
            "additionalProperties": False}


def passage_tool(*, allow_expansion=False):
    return {"type": "function", "function": {"name": "replace_passage", "strict": True,
        "description": "修正已选定的一处原文，或交回本次委托。",
        "parameters": strict_tool_schema(_passage_schema(allow_expansion))}}


def _selected_channel(current, quote):
    channels = [key for key in ("content", "reasoning_content") if quote in current[key]]
    if not quote.strip() or len(channels) != 1:
        raise ValueError("passage_selection_ambiguous")
    channel, = channels
    body = current[channel]
    position = body.index(quote)
    if body.find(quote, position + 1) >= 0 or body.strip() == quote.strip():
        raise ValueError("passage_selection_ambiguous")
    return channel, position


def prepare_passage(skill, session, current, hint):
    """All earlier decisions stay with the lead. This author sees only its own turn."""
    quote = hint["passage"]
    channel, position = _selected_channel(current, quote)
    body = current[channel]
    selection = {"field": channel, "target": quote, "retain": hint["preserve"],
                 "source": hint["origin"], "anchor": hint["anchor"],
                 "left": body[max(0, position-120):position], "right": body[position+len(quote):][:120]}
    if hint.get("guidance"):
        selection["suggestion"] = hint["guidance"]
    messages = [*deepcopy(session["messages"]), deepcopy(current)]
    if skill["version"] == "preserve-correct-work/2":
        messages.append({"role": "system", "content": skill["body"]})
        for example, reply in skill["pairs"]:
            messages.extend([{"role": "user", "content": example},
                             {"role": "assistant", "content": reply, "reasoning_content": ""}])
    messages.append({"role": "system", "content": skill["author"] + "\n" + json.dumps(selection, ensure_ascii=False)})
    return channel, messages


def apply_selected_passage(current, hint, channel, original, replacement, *, omit_duplicate=False):
    """Replay one exact edit, including any author-proposed adjoining text."""
    target, retain = hint["passage"], hint["preserve"]
    body = current[channel]
    if original != target:
        selected, _ = _selected_channel(current, target)
        start = body.find(original)
        if selected != channel or start < 0 or target not in original:
            raise ValueError("passage_expansion_unbound")
        # A partial overlap also consumes the protected span, even if another copy survives.
        protected = body.find(retain, max(0, start - len(retain) + 1))
        if not retain.strip() or 0 <= protected < start + len(original):
            raise ValueError("passage_retained_text_changed")
    updated = deepcopy(current)
    if omit_duplicate:
        # An empty replacement may remove a second copy and its delimiter, never
        # an expanded passage, the only instance of the text or the whole field.
        if (replacement != "" or original != target or not retain.strip()
                or _selected_channel(current, original)[0] != channel):
            raise ValueError("passage_omission_unbound")
        before, _, after = body.partition(original)
        text = original.strip()
        copy = retain.strip()
        if text.endswith(copy) and before.rstrip().endswith(copy):
            separator = text.removesuffix(copy)
        elif text.startswith(copy) and after.lstrip().startswith(copy):
            separator = text.removeprefix(copy)
        else:
            raise ValueError("passage_omission_not_duplicate")
        if not re.fullmatch(r"(?:\s*</?[a-zA-Z][\w-]*(?:=[\w-]+)?>)*\s*", separator):
            raise ValueError("passage_omission_not_duplicate")
        updated[channel], receipt = omit_local_quotes(body, [original], final_answer=current["content"])
    else:
        updated[channel], receipt = replace_local_passage(body, original, replacement)
    if not any(retain in current[k] and retain in updated[k] for k in ("content", "reasoning_content")):
        raise ValueError("passage_retained_text_changed")
    return updated, receipt["edits"][0]


def apply_passage(current, hint, channel, turn, *, allow_expansion=False):
    details = turn.get("response_details") or {}
    if details.get("incomplete_response") or details.get("finish_reason") not in (None, "stop", "tool_calls"):
        raise ValueError("passage_submission_incomplete")
    # Some chat providers stream an explanation alongside a tool proposal.
    # Retain that text for inspection only. The proposal cannot authorize release.
    assistant = turn["assistant"]
    if not isinstance(assistant, dict) or not isinstance(assistant.get("content") or "", str):
        raise ValueError("passage_submission_invalid")
    schema = _passage_schema(allow_expansion)
    # Keep the advertised tool closed. A local engine can append blank form
    # fields on receipt. They carry no edit and cannot supply a missing field.
    schema["additionalProperties"] = {"const": ""}
    patch = read_edit_tool({**assistant, "content": ""}, "replace_passage", schema)
    if patch["action"] == "defer":
        return {"issue": "author_deferred", "reason": patch["reason"]}
    original = patch.get("expanded_original") or hint["passage"]
    omission = allow_expansion and patch["replacement"] == ""
    updated, change = apply_selected_passage(current, hint, channel, original, patch["replacement"],
                                              omit_duplicate=omission)
    return {"reasoning": updated["reasoning_content"], "answer": updated["content"],
            "passage_edit": {"field": channel, "before": dialogue_digest(current),
                             "after": dialogue_digest(updated), "change": change,
                             **({"omit_duplicate": True} if omission else {}),
                             **({"expanded_from": hint["passage"]} if original != hint["passage"] else {})}}
