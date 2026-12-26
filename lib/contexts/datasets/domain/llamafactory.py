"""Portable rows for LLaMA-Factory's ShareGPT and Alpaca dataset converters.

https://github.com/hiyouga/LlamaFactory/blob/v0.9.5/data/README.md
https://github.com/hiyouga/LlamaFactory/blob/v0.9.5/src/llamafactory/data/formatter.py
"""
from __future__ import annotations

import json

from .platform_dialogue import answer, check_record, normalize_sft


_COLUMNS = {
    "text": (),
    "tools": ("tools",),
    "vision": ("images", "tools"),
    "dpo": ("chosen", "rejected", "images", "tools"),
}
_ROLES = {"user": "human", "assistant": "gpt", "tool": "observation"}


def dataset_info(files: dict[str, str]) -> dict:
    """Register only the JSONL files present in this dataset directory."""
    info = {}
    for kind, filename in files.items():
        if kind == "cpt":
            entry = {"file_name": filename, "formatting": "alpaca", "columns": {"prompt": "text"}}
        elif kind in _COLUMNS:
            columns = {"messages": "conversations", "system": "system"}
            columns.update({key: key for key in _COLUMNS[kind]})
            entry = {"file_name": filename, "formatting": "sharegpt", "columns": columns}
            if kind == "dpo":
                entry["ranking"] = True
        else:
            raise ValueError("llamafactory_unsupported_dataset_kind")
        info[f"shujian_{kind}"] = entry
    return info


def _turn(message: dict, preserve: bool) -> dict:
    role = _ROLES[message["role"]]
    value = answer(message, preserve)
    if "<video>" in value or "<audio>" in value:
        raise ValueError("llamafactory_unsupported_media_placeholder")
    if role != "human" and "<image>" in value:
        raise ValueError("llamafactory_invalid_image_position")
    if calls := message.get("tool_calls"):
        # ShareGPT uses position to pair a call with a single observation.
        # Separate observations for concurrent calls break role alternation.
        if len(calls) != 1:
            raise ValueError("llamafactory_parallel_tool_calls_unsupported")
        if "<tool_call>" in value or "</tool_call>" in value:
            raise ValueError("llamafactory_ambiguous_tool_call_tags")
        # FunctionFormatter consumes raw JSON, or a tagged JSON block when
        # a turn contains prose or reasoning. Escape markers inside arguments.
        payload = json.dumps(calls[0]["function"], ensure_ascii=False).replace("<", "\\u003c")
        value = f"{value}<tool_call>{payload}</tool_call>" if value else payload
        role = "function_call"
    return {"from": role, "value": value}


def _preference(row: dict, preserve: bool) -> tuple[list[dict], list[dict], list[str], dict]:
    context = row.get("messages")
    if not isinstance(context, list) or not context:
        raise ValueError("llamafactory_messages_required")
    choices = {}
    for field in ("chosen", "rejected"):
        side = row.get(field)
        if not isinstance(side, list) or len(side) != 1:
            raise ValueError("llamafactory_single_preference_answer_required")
        messages, tools, images = normalize_sft({**row, "messages": [*context, side[0]]})
        choices[field] = _turn(messages.pop(), preserve)
    if choices["chosen"]["value"].strip() == choices["rejected"]["value"].strip():
        raise ValueError("llamafactory_preference_answers_must_differ")
    return messages, tools, images, choices


def project_llamafactory(row: dict, *, reasoning: str = "preserve") -> list[dict]:
    """Return one training row, preserving conversation order and image references."""
    preserve = reasoning == "preserve"
    try:
        source = check_record(row, reasoning)
        if source == "cpt":
            return [{"kind": "cpt", "record": {"text": row["text"]}, "images": []}]
        if source == "preference":
            kind = "dpo"
            messages, tools, images, record = _preference(row, preserve)
        else:
            messages, tools, images = normalize_sft(row)
            kind = "vision" if images else "tools" if tools else "text"
            record = {}
    except ValueError as exc:
        if str(exc).startswith(("trl_", "platform_")):
            raise ValueError("llamafactory_" + str(exc).partition("_")[2]) from exc
        raise

    # Every registered column has to exist even when some rows in the same
    # file have no system prompt, tool definitions or images.
    record["system"] = messages.pop(0)["content"] if messages[0]["role"] == "system" else ""
    record["conversations"] = [_turn(message, preserve) for message in messages]
    if "tools" in _COLUMNS[kind]:
        record["tools"] = json.dumps([tool["function"] for tool in tools], ensure_ascii=False) if tools else ""
    if "images" in _COLUMNS[kind]:
        record["images"] = images.copy()
    return [{"kind": kind, "record": record, "images": images.copy()}]
