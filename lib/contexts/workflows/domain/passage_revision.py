"""Limit the author's editing authority to a grounded passage of the current draft."""
from copy import deepcopy
import json

from .dialogue import dialogue_digest
from .knowledge_reasoning_editor import read_edit_tool, replace_local_passage


def passage_tool():
    fields = {"action": {"type": "string", "enum": ["replace", "defer"]},
              "replacement": {"type": "string", "description": "直接嵌入选区的替换文字。暂存时留空。"},
              "reason": {"type": "string", "description": "暂存的原因。已修正时留空。"}}
    return {"type": "function", "function": {"name": "replace_passage", "strict": True,
        "description": "修正已选定的一处原文，或交回本次委托。",
        "parameters": {"type": "object", "properties": fields, "required": list(fields),
                       "additionalProperties": False}}}


def prepare_passage(skill, session, current, hint):
    """All earlier decisions stay with the lead. This author sees only its own turn."""
    quote = hint["passage"]
    channels = [key for key in ("content", "reasoning_content") if quote in current[key]]
    if not quote.strip() or len(channels) != 1:
        raise ValueError("passage_selection_ambiguous")
    channel, = channels
    body = current[channel]
    position = body.index(quote)
    if body.find(quote, position + 1) >= 0 or body.strip() == quote.strip():
        raise ValueError("passage_selection_ambiguous")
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


def apply_passage(current, hint, channel, turn):
    details = turn.get("response_details") or {}
    if details.get("incomplete_response") or details.get("finish_reason") not in (None, "stop", "tool_calls"):
        raise ValueError("passage_submission_incomplete")
    spec = passage_tool()["function"]
    # Some chat providers stream an explanation alongside a tool proposal.
    # Retain that text for inspection only. The proposal cannot authorize release.
    assistant = turn["assistant"]
    if not isinstance(assistant, dict) or not isinstance(assistant.get("content") or "", str):
        raise ValueError("passage_submission_invalid")
    patch = read_edit_tool({**assistant, "content": ""}, spec["name"], spec["parameters"])
    if patch["action"] == "defer":
        return {"issue": "author_deferred", "reason": patch["reason"]}
    updated = deepcopy(current)
    updated[channel], receipt = replace_local_passage(current[channel], hint["passage"], patch["replacement"])
    retain = hint["preserve"]
    if not any(retain in current[k] and retain in updated[k] for k in ("content", "reasoning_content")):
        raise ValueError("passage_retained_text_changed")
    return {"reasoning": updated["reasoning_content"], "answer": updated["content"],
            "passage_edit": {"field": channel, "before": dialogue_digest(current),
                             "after": dialogue_digest(updated), "change": receipt["edits"][0]}}
