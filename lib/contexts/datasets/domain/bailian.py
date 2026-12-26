"""Project a portable training record into Alibaba Cloud Model Studio rows.

https://help.aliyun.com/zh/model-studio/text-generation-tuning-data-upload-rules
"""
from __future__ import annotations

from copy import deepcopy
import json

from .platform_dialogue import answer as format_answer, check_record, conversation, normalize_sft

BAILIAN_KINDS = ("text", "vision", "tools", "dpo", "cpt")


def may_include_kind(row, kind):
    """Skip unrelated objectives before validating. Exact routing uses each projected turn."""
    if kind == "cpt":
        return row["type"] == "cpt"
    if kind == "dpo":
        return row["type"] == "preference"
    if row["type"] != "sft":
        return False
    if kind == "vision":
        return bool(row.get("images"))
    return bool(row.get("tools")) == (kind == "tools")


def _preference(row: dict, preserve: bool) -> dict:
    if row.get("tools", []) != []:
        raise ValueError("bailian_dpo_tools_unsupported")
    if row.get("images", []) != []:
        raise ValueError("bailian_dpo_images_unsupported")
    context = row.get("messages")
    if not isinstance(context, list) or not context:
        raise ValueError("bailian_messages_required")
    record = {}
    for field in ("chosen", "rejected"):
        choice = row.get(field)
        if not isinstance(choice, list) or len(choice) != 1:
            raise ValueError("bailian_single_preference_answer_required")
        messages = conversation([*context, choice[0]], [])
        if "messages" not in record:
            if preserve and any(m.get("thinking") for m in messages[:-1]):
                raise ValueError("bailian_dpo_context_reasoning_unsupported")
            if any("<image>" in m["content"] for m in messages):
                raise ValueError("bailian_dpo_images_unsupported")
            record["messages"] = [{"role": m["role"], "content": m["content"]} for m in messages[:-1]]
        record[field] = {"role": "assistant", "content": format_answer(messages[-1], preserve)}
    if record["chosen"]["content"].strip() == record["rejected"]["content"].strip():
        raise ValueError("bailian_preference_answers_must_differ")
    return record


def _parts(content: str, images: list[str]) -> list[dict]:
    if not images:
        return [{"text": content}]
    parts = []
    for index, segment in enumerate(content.split("<image>")):
        if index:
            parts.append({"image": images[index - 1].split("/")[-1]})
        if segment:
            parts.append({"text": segment})
    return parts


def _sft(row: dict, preserve: bool) -> list[dict]:
    messages, tools, images = normalize_sft(row)

    # Keep plain answers in history. Each thinking turn gets one row ending
    # there, and the complete dialogue is always emitted exactly once.
    history, outputs = [], []
    used = 0
    for index, message in enumerate(messages):
        content = message.get("content", "")
        count = content.count("<image>")
        item = {"role": message["role"], "content": content}
        if count and not used and not tools:
            # A later user turn may introduce the first image.
            history = [{**m, "content": [{"text": m["content"]}]} for m in history]
        if used or count or tools:
            item["content"] = _parts(content, images[used:used + count])
        used += count
        if "tool_call_id" in message:
            item["tool_call_id"] = message["tool_call_id"]
        if "tool_calls" in message:
            if preserve and message.get("thinking"):
                # Ending here would leave the calls without their results.
                raise ValueError("bailian_tool_reasoning_unsupported")
            item["tool_calls"] = message["tool_calls"]
            for call in item["tool_calls"]:
                function = call["function"]
                function["arguments"] = json.dumps(function["arguments"], ensure_ascii=False, separators=(",", ":"))
        if index == len(messages) - 1 or (preserve and message.get("thinking")):
            answer = format_answer(message, preserve)
            final = {**item, "content": [{"text": answer}] if used or tools else answer}
            record = {"messages": [*history, final]}
            if tools:
                record["tools"] = tools
            outputs.append({"kind": "vision" if used else "tools" if tools else "text",
                            "record": deepcopy(record), "images": images[:used]})
        history.append(item)
    return outputs


def project_bailian(row: dict, *, reasoning: str = "preserve") -> list[dict]:
    """Return upload rows and their image dependencies without modifying input."""
    try:
        kind = check_record(row, reasoning)
        if kind == "cpt":
            return [{"kind": "cpt", "record": {"text": row["text"]}, "images": []}]
        if kind == "preference":
            return [{"kind": "dpo", "record": _preference(row, reasoning == "preserve"), "images": []}]
        return _sft(row, reasoning == "preserve")
    except ValueError as exc:
        if str(exc).startswith(("trl_", "platform_")):
            raise ValueError("bailian_" + str(exc).partition("_")[2]) from exc
        raise
