"""Shared validation of dialogue order, tool pairs and image bindings for training adapters."""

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


def check_tool_fields(tools: list[dict]) -> None:
    """Validate fields before a platform adapter normalizes tool schemas."""
    for tool in tools:
        if not isinstance(tool, dict) or not isinstance(tool.get("function", tool), dict):
            raise ValueError("platform_unsupported_tool_field")
        function = tool.get("function", tool)
        if "function" in tool and (tool.keys() - {"type", "function"} or "type" in function):
            raise ValueError("platform_unsupported_tool_field")
        if (function.keys() - {"type", "name", "description", "parameters", "input_schema"}
                or {"parameters", "input_schema"} <= function.keys()):
            raise ValueError("platform_unsupported_tool_field")


def _check_call_fields(call: dict) -> None:
    ids = {"id", "toolCallId", "tool_call_id"} & call.keys()
    if len(ids) != 1 or not all(call[key] for key in ids):
        raise ValueError("platform_tool_call_id_required")
    function = call.get("function", call)
    arguments = {"arguments", "input", "args"}
    if (call.get("type", "function") != "function" or not isinstance(function, dict)
            or len(function.keys() & arguments) != 1):
        raise ValueError("platform_invalid_tool_call")
    allowed = ids | {"type", "toolName"}
    if "function" in call:
        allowed.add("function")
    else:
        allowed |= arguments | {"name"}
    if (call.keys() - allowed or ("function" in call and function.keys() - arguments - {"name"})
            or ("toolName" in call and "name" in function)):
        raise ValueError("platform_unsupported_tool_call_field")


def conversation(raw: list[dict], tools: list[dict]) -> list[dict]:
    if not isinstance(raw, list) or not raw:
        raise ValueError("platform_messages_required")
    for index, message in enumerate(raw):
        role = message.get("role") if isinstance(message, dict) else None
        if not isinstance(role, str) or role not in _MESSAGE_FIELDS:
            raise ValueError("platform_unsupported_role")
        if role == "system" and index:
            raise ValueError("platform_invalid_system_position")
        if message.keys() - _MESSAGE_FIELDS[role]:
            raise ValueError("platform_unsupported_message_field")
        if role == "tool":
            # TRL can infer a missing ID from a unique name. Strict projections require
            # the recorded ID on both sides, even for single-function traces.
            if (not (message.get("tool_call_id") or message.get("toolCallId"))
                    or {"tool_call_id", "toolCallId"} <= message.keys()):
                raise ValueError("platform_tool_call_id_required")
            if (message.get("is_error", False) is not False or message.get("isError", False) is not False
                    or len(message.keys() & {"name", "toolName", "tool_name"}) > 1):
                raise ValueError("platform_unsupported_tool_result")
        if role == "assistant":
            for call in _calls(message.get("toolCalls") or message.get("tool_calls")):
                _check_call_fields(call)

    messages = _convert_messages(raw, tools, require_user=True, require_final_assistant=True)
    previous = None
    for message in messages:
        role, content = message["role"], message.get("content", "")
        if ((role == "user" and previous not in (None, "system", "assistant"))
                or (role == "assistant" and previous not in ("user", "tool"))):
            raise ValueError("platform_invalid_message_order")
        if role != "user" and "<image>" in content:
            raise ValueError("platform_invalid_image_position")
        if role == "assistant" and any(tag in value for tag in ("<think>", "</think>")
                                       for value in (content, message.get("thinking", ""))):
            raise ValueError("platform_ambiguous_thinking_tags")
        previous = role
    return messages


def answer(message: dict, preserve: bool) -> str:
    content = message.get("content", "")
    if preserve and message.get("thinking"):
        return f"<think>\n{message['thinking']}\n</think>\n\n{content}"
    return content


def check_record(row, reasoning):
    if reasoning not in ("preserve", "answer_only"):
        raise ValueError("platform_invalid_reasoning_mode")
    kind = row.get("type") if isinstance(row, dict) else None
    if not isinstance(kind, str) or kind not in _RECORD_FIELDS:
        raise ValueError("platform_unsupported_record_type")
    if row.keys() - _RECORD_FIELDS[kind] - {"type", "id", "source_target", "metadata"}:
        raise ValueError("platform_unsupported_record_field")
    if kind == "cpt" and (not isinstance(row.get("text"), str) or not row["text"].strip()):
        raise ValueError("platform_text_required")
    return kind


def normalize_sft(row: dict) -> tuple[list[dict], list[dict], list[str]]:
    images = row.get("images", [])
    if not isinstance(images, list) or not all(valid_visual_reference(path) for path in images):
        raise ValueError("platform_invalid_image_reference")
    raw_tools = row.get("tools", [])
    if not isinstance(raw_tools, list):
        raise ValueError("platform_invalid_tools")
    tools = _tool_schemas(raw_tools)
    check_tool_fields(raw_tools)
    required = {t["function"]["name"]: set(t["function"]["parameters"]["required"]) for t in tools}
    messages = conversation(row.get("messages"), tools)
    if sum(m.get("content", "").count("<image>") for m in messages) != len(images):
        raise ValueError("platform_image_placeholder_mismatch")

    for message in messages:
        for call in message.get("tool_calls", []):
            function = call["function"]
            if required[function["name"]] - function["arguments"].keys():
                raise ValueError("platform_missing_tool_arguments")
    return messages, tools, images
