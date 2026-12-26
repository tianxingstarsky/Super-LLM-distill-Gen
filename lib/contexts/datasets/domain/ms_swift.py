"""Convert portable records to the native ms-swift 4.6.2 dataset format.

https://github.com/modelscope/ms-swift/blob/v4.6.2/docs/source/Customization/Custom-dataset.md
"""
from __future__ import annotations

import json

from .platform_dialogue import answer, check_record, normalize_sft


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _invalid_constant(value: str):
    # Python's JSON decoder accepts non-standard NaN and infinity literals.
    raise ValueError(value)


def _observation(content: str) -> str:
    """Keep existing JSON verbatim, and encode free text as a JSON string."""
    if not content.strip():
        raise ValueError("swift_empty_tool_result")
    try:
        # Check syntax only. A valid number can exceed Python's numeric range.
        json.loads(content, parse_float=str, parse_int=str, parse_constant=_invalid_constant)
    except (ValueError, RecursionError):
        return _json(content)
    return content


def _check_media(text: str, *, user: bool = False) -> None:
    if not user and "<image>" in text:
        raise ValueError("swift_invalid_image_position")
    if "<audio>" in text or "<video>" in text:
        raise ValueError("swift_unsupported_media")


def _record(row: dict, preserve: bool) -> dict:
    messages, tools, images = normalize_sft(row)
    # SWIFT's canonical tool protocol links results by order. The shared
    # normalizer already matched unique IDs and rejected incomplete groups.
    results = {m["tool_call_id"]: m for m in messages if m["role"] == "tool"}
    turns = []
    for message in messages:
        role = message["role"]
        if role == "tool":
            continue
        content = answer(message, preserve)
        if content:
            turns.append({"role": role, "content": content})
        calls = message.get("tool_calls", [])
        for call in calls:
            turns.append({"role": "tool_call", "content": _json(call["function"])})
        for call in calls:
            result = results[call["id"]]
            turns.append({"role": "tool_response", "name": result["name"],
                          "content": _observation(result["content"])})

    for turn in turns:
        _check_media(turn["content"], user=turn["role"] == "user")
    record = {"messages": turns}
    if tools:
        record["tools"] = _json(tools)
        _check_media(record["tools"])
    if images:
        record["images"] = images.copy()
    return record


def _preference(row: dict, preserve: bool) -> dict:
    context = row.get("messages")
    if not isinstance(context, list) or not context:
        raise ValueError("swift_messages_required")
    branches = []
    for key in ("chosen", "rejected"):
        side = row.get(key)
        if not isinstance(side, list) or len(side) != 1:
            raise ValueError("swift_single_preference_answer_required")
        branches.append(_record({**row, "messages": [*context, side[0]]}, preserve))
    chosen, rejected = branches
    negative = rejected["messages"]
    if chosen["messages"][-1]["content"].strip() == negative[-1]["content"].strip():
        raise ValueError("swift_preference_answers_must_differ")
    # rejected_response replaces *everything* after the final user turn.
    # Always emit a list, even for plain text, so mixed rows share one schema.
    last_user = max(i for i, m in enumerate(negative) if m["role"] == "user")
    chosen["rejected_response"] = negative[last_user + 1:]
    return chosen


def project_ms_swift(row: dict, *, reasoning: str = "preserve") -> list[dict]:
    """Return one complete training example and its relative image dependencies."""
    try:
        kind = check_record(row, reasoning)
        preserve = reasoning == "preserve"
        if kind == "cpt":
            _check_media(row["text"])
            record = {"messages": [{"role": "assistant", "content": row["text"]}]}
        elif kind == "preference":
            record = _preference(row, preserve)
            kind = "dpo"
        else:
            record = _record(row, preserve)
            kind = "vision" if "images" in record else "tools" if "tools" in record else "text"
        return [{"kind": kind, "record": record, "images": record.get("images", []).copy()}]
    except ValueError as exc:
        if str(exc).startswith(("trl_", "platform_")):
            raise ValueError("swift_" + str(exc).partition("_")[2]) from exc
        raise
