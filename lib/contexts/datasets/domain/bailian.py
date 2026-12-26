"""Project a portable training record into Alibaba Cloud Model Studio rows.

https://help.aliyun.com/zh/model-studio/text-generation-tuning-data-upload-rules
"""
from __future__ import annotations

from copy import deepcopy
import json

from lib.contexts.workflows.contracts import valid_visual_reference

from .trainer_formats import _calls, _convert_messages, _tool_schemas


_RECORD_FIELDS = {
    "sft": {"messages", "images", "tools"},
    "preference": {"messages", "chosen", "rejected", "tools", "images"},
    "cpt": {"text"},
}
_MESSAGE_FIELDS = {
    "system": {"role", "content"},
    "user": {"role", "content"},
    "assistant": {"role", "content", "reasoning_content", "tool_calls", "toolCalls"},
    "tool": {"role", "content", "tool_call_id", "toolCallId", "name", "toolName", "tool_name",
             "is_error", "isError"},
}


def _check_tool_fields(tools: list[dict]) -> None:
    """The shared TRL normalizer accepts more tool fields than Bailian does."""
    for tool in tools:
        function = tool.get("function", tool)
        if "function" in tool and (tool.keys() - {"type", "function"} or "type" in function):
            raise ValueError("bailian_unsupported_tool_field")
        if (function.keys() - {"type", "name", "description", "parameters", "input_schema"}
                or {"parameters", "input_schema"} <= function.keys()):
            raise ValueError("bailian_unsupported_tool_field")


def _check_call_fields(call: dict) -> None:
    ids = {"id", "toolCallId", "tool_call_id"} & call.keys()
    if len(ids) != 1 or not all(call[key] for key in ids):
        raise ValueError("bailian_tool_call_id_required")
    function = call.get("function", call)
    arguments = {"arguments", "input", "args"}
    if (call.get("type", "function") != "function" or not isinstance(function, dict)
            or len(function.keys() & arguments) != 1):
        raise ValueError("bailian_invalid_tool_call")
    allowed = ids | {"type", "toolName"}
    if "function" in call:
        allowed.add("function")
    else:
        allowed |= arguments | {"name"}
    if (call.keys() - allowed or ("function" in call and function.keys() - arguments - {"name"})
            or ("toolName" in call and "name" in function)):
        raise ValueError("bailian_unsupported_tool_call_field")


def _conversation(raw: list[dict], tools: list[dict]) -> list[dict]:
    if not isinstance(raw, list) or not raw:
        raise ValueError("bailian_messages_required")
    for index, message in enumerate(raw):
        role = message.get("role") if isinstance(message, dict) else None
        if not isinstance(role, str) or role not in _MESSAGE_FIELDS:
            raise ValueError("bailian_unsupported_role")
        if role == "system" and index:
            raise ValueError("bailian_invalid_system_position")
        if message.keys() - _MESSAGE_FIELDS[role]:
            raise ValueError("bailian_unsupported_message_field")
        if role == "tool":
            # TRL can infer a missing ID from a unique name. Bailian requires
            # the recorded ID on both sides, even for single-function traces.
            if (not (message.get("tool_call_id") or message.get("toolCallId"))
                    or {"tool_call_id", "toolCallId"} <= message.keys()):
                raise ValueError("bailian_tool_call_id_required")
            if (message.get("is_error", False) is not False or message.get("isError", False) is not False
                    or len(message.keys() & {"name", "toolName", "tool_name"}) > 1):
                raise ValueError("bailian_unsupported_tool_result")
        if role == "assistant":
            for call in _calls(message.get("toolCalls") or message.get("tool_calls")):
                _check_call_fields(call)

    messages = _convert_messages(raw, tools, require_user=True, require_final_assistant=True)
    previous = None
    for message in messages:
        role, content = message["role"], message.get("content", "")
        if ((role == "user" and previous not in (None, "system", "assistant"))
                or (role == "assistant" and previous not in ("user", "tool"))):
            raise ValueError("bailian_invalid_message_order")
        if role != "user" and "<image>" in content:
            raise ValueError("bailian_invalid_image_position")
        if role == "assistant" and any(tag in value for tag in ("<think>", "</think>")
                                       for value in (content, message.get("thinking", ""))):
            raise ValueError("bailian_ambiguous_thinking_tags")
        previous = role
    return messages


def _answer(message: dict, preserve: bool) -> str:
    content = message.get("content", "")
    if preserve and message.get("thinking"):
        return f"<think>\n{message['thinking']}\n</think>\n\n{content}"
    return content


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
        messages = _conversation([*context, choice[0]], [])
        if "messages" not in record:
            if preserve and any(m.get("thinking") for m in messages[:-1]):
                raise ValueError("bailian_dpo_context_reasoning_unsupported")
            if any("<image>" in m["content"] for m in messages):
                raise ValueError("bailian_dpo_images_unsupported")
            record["messages"] = [{"role": m["role"], "content": m["content"]} for m in messages[:-1]]
        record[field] = {"role": "assistant", "content": _answer(messages[-1], preserve)}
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
    images = row.get("images", [])
    if not isinstance(images, list) or not all(valid_visual_reference(path) for path in images):
        raise ValueError("bailian_invalid_image_reference")
    raw_tools = row.get("tools", [])
    if not isinstance(raw_tools, list):
        raise ValueError("bailian_invalid_tools")
    tools = _tool_schemas(raw_tools)
    _check_tool_fields(raw_tools)
    required = {t["function"]["name"]: set(t["function"]["parameters"]["required"]) for t in tools}
    messages = _conversation(row.get("messages"), tools)
    if sum(m.get("content", "").count("<image>") for m in messages) != len(images):
        raise ValueError("bailian_image_placeholder_mismatch")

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
                if required[function["name"]] - function["arguments"].keys():
                    raise ValueError("bailian_missing_tool_arguments")
                function["arguments"] = json.dumps(function["arguments"], ensure_ascii=False, separators=(",", ":"))
        if index == len(messages) - 1 or (preserve and message.get("thinking")):
            answer = _answer(message, preserve)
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
    if reasoning not in ("preserve", "answer_only"):
        raise ValueError("bailian_invalid_reasoning_mode")
    kind = row.get("type") if isinstance(row, dict) else None
    if not isinstance(kind, str) or kind not in _RECORD_FIELDS:
        raise ValueError("bailian_unsupported_record_type")
    if row.keys() - _RECORD_FIELDS[kind] - {"type", "id", "source_target", "metadata"}:
        raise ValueError("bailian_unsupported_record_field")
    if kind == "cpt":
        if not isinstance(row.get("text"), str) or not row["text"].strip():
            raise ValueError("bailian_text_required")
        return [{"kind": "cpt", "record": {"text": row["text"]}, "images": []}]
    try:
        if kind == "preference":
            return [{"kind": "dpo", "record": _preference(row, reasoning == "preserve"), "images": []}]
        return _sft(row, reasoning == "preserve")
    except ValueError as exc:
        if str(exc).startswith("trl_"):
            raise ValueError("bailian_" + str(exc)[4:]) from exc
        raise
