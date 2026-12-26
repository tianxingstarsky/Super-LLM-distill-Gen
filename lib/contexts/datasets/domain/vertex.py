"""Project portable SFT records into Google Cloud's Gemini JSONL format.

https://docs.cloud.google.com/gemini/platform/models/capabilities/tuning/supervised-tuning/prepare-data
https://docs.cloud.google.com/gemini/platform/models/capabilities/tuning/function-calling
https://docs.cloud.google.com/gemini-enterprise-agent-platform/reference/models/function-calling
https://docs.cloud.google.com/gemini-enterprise-agent-platform/reference/rest/Shared.Types/FunctionDeclaration
https://docs.cloud.google.com/gemini-enterprise-agent-platform/reference/rest/v1/Schema
"""
from __future__ import annotations

from itertools import islice
import re

from .platform_dialogue import check_record, normalize_sft


_COUNTS = {"minItems", "maxItems", "minLength", "maxLength", "minProperties", "maxProperties"}
_SCHEMA_FIELDS = {
    "type", "title", "description", "format", "default", "enum", "minimum", "maximum",
    "properties", "required", "additionalProperties", "items", *_COUNTS,
}


def _schema(source: dict) -> dict:
    """Translate the supported JSON Schema subset to the Vertex REST Schema."""
    if not isinstance(source, dict) or source.keys() - _SCHEMA_FIELDS:
        raise ValueError("vertex_unsupported_tool_schema")
    kind = source.get("type")
    if kind not in ("object", "array", "string", "integer", "number", "boolean"):
        raise ValueError("vertex_unsupported_tool_schema")
    if (("items" in source) != (kind == "array")
            or (kind != "object" and source.keys() & {"properties", "required", "additionalProperties"})
            or not isinstance(source.get("additionalProperties", True), bool)
            or set(source.get("required", [])) - source.get("properties", {}).keys()
            or any(not isinstance(item, str) for item in source.get("enum", []))):
        raise ValueError("vertex_invalid_tool_parameters")
    result = {**source, "type": kind.upper()}
    for key in _COUNTS & source.keys():
        # REST int64 values are represented by decimal strings.
        result[key] = str(source[key])
    if "properties" in source:
        result["properties"] = {key: _schema(value) for key, value in source["properties"].items()}
    if "items" in source:
        result["items"] = _schema(source["items"])
    return result


def _declarations(tools: list[dict], messages: list[dict]) -> list[dict]:
    from jsonschema import Draft202012Validator, SchemaError

    if len(tools) > 128:
        raise ValueError("vertex_too_many_tools")
    declarations = []
    validators = {}
    for tool in tools:
        function = tool["function"]
        name, parameters = function["name"], function["parameters"]
        # Follow the Gemini model-specific limits, including on platforms
        # whose shared REST FunctionDeclaration accepts longer names.
        if not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_.-]{0,63}", name):
            raise ValueError("vertex_invalid_tool_name")
        if any(not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]{0,63}", key) for key in parameters["properties"]):
            raise ValueError("vertex_invalid_parameter_name")
        try:
            Draft202012Validator.check_schema(parameters)
        except SchemaError as exc:
            raise ValueError("vertex_invalid_tool_parameters") from exc
        if parameters == {"type": "object", "properties": {}, "required": [], "additionalProperties": False}:
            # normalize_sft represents a no-argument declaration as a closed object.
            declarations.append({"name": name, "description": function["description"]})
        else:
            declarations.append({**function, "parameters": _schema(parameters)})
        validators[name] = Draft202012Validator(parameters)
    for message in messages:
        for call in message.get("tool_calls", []):
            function = call["function"]
            if not validators[function["name"]].is_valid(function["arguments"]):
                raise ValueError("vertex_tool_arguments_outside_schema")
    return declarations


def _contents(messages: list[dict]) -> list[dict]:
    contents = []
    turns = iter(messages)
    for turn in turns:
        text = turn.get("content", "")
        parts = [{"text": text}] if text else []
        calls = turn.get("tool_calls", [])
        for call in calls:
            function = call["function"]
            parts.append({"functionCall": {"name": function["name"], "args": function["arguments"]}})
        contents.append({"role": "model" if turn["role"] == "assistant" else "user", "parts": parts})
        if calls:
            # normalize_sft checks IDs and complete batches. Gemini v1 pairs
            # parallel responses by position, even for calls to the same name.
            results = {result["tool_call_id"]: result for result in islice(turns, len(calls))}
            responses = []
            for call in calls:
                result = results[call["id"]]
                responses.append({"functionResponse": {
                    "name": result["name"], "response": {"output": result["content"]},
                }})
            contents.append({"role": "user", "parts": responses})
    return contents


def project_vertex(row: dict, *, reasoning: str = "preserve") -> list[dict]:
    """Return one complete dialogue. Only explicit answer_only may omit reasoning."""
    try:
        if check_record(row, reasoning) != "sft":
            raise ValueError("vertex_unsupported_record_type")
        messages, tools, images = normalize_sft(row)
    except ValueError as exc:
        if str(exc).startswith(("platform_", "trl_")):
            raise ValueError("vertex_" + str(exc).split("_", 1)[1]) from exc
        raise
    if images:
        # Gemini SFT requires fileData.fileUri. A local bundle has no hosted URI.
        raise ValueError("vertex_images_require_remote_uri")
    if reasoning == "preserve" and any(m.get("thinking") for m in messages):
        raise ValueError("vertex_reasoning_unsupported")

    record = {}
    if messages[0]["role"] == "system":
        record["systemInstruction"] = {"role": "system", "parts": [{"text": messages[0]["content"]}]}
        messages = messages[1:]
    record["contents"] = _contents(messages)
    if tools:
        record["tools"] = [{"functionDeclarations": _declarations(tools, messages)}]
    return [{"kind": "tools" if tools else "text", "record": record, "images": []}]
