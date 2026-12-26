"""Lossless training fields from native workflow JSONL, independent of a trainer."""
from __future__ import annotations

from copy import deepcopy
import json
import re

from lib.contexts.workflows.contracts import PREFERENCE_TARGETS, TRAINING_FIELDS
from lib.domain.reasoning_depth import is_reasoning_depth_control_message
from lib.domain.reasoning_fields import REASONING_FIELDS, sft_training_messages
from lib.domain.workflow_quality import conversation_issue, same_answer

from .training_control import validate_training_control
from .training_images import training_image_references


_CONTROLS = ("control_text_config", "control_text_node")
_METADATA = ("id", "source_id", "training_control", *_CONTROLS)
_MESSAGE_FIELDS = {"role", "content", "name", "toolCalls", "tool_calls", "toolName", "tool_name",
                   "toolCallId", "tool_call_id", "is_error", "isError", *REASONING_FIELDS, *_CONTROLS}
_CONTEXT_TYPES = ("direct", "narrative", "exploratory", "iterative", "emotional")
_REVIEW_HEADER = "要注意 / Things to consider:\n"
_REVIEW_FOOTER = (
    "\n\n结合用户当前的问题和实际可见的信息判断这些注意事项。"
    "尚未确定的条件仍须核实，不把建议当成已发生的事实。"
    " / Consider these notes together with the user's actual request and available evidence;"
    " a suggested condition is not an established fact."
)


def _text(value, error):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(error)
    return value


def _messages(value, group, metadata):
    """Keep control settings indexed separately from learner-visible messages."""
    if not isinstance(value, list) or not value or any(not isinstance(m, dict) for m in value):
        raise ValueError("portable_invalid_messages")
    messages = sft_training_messages(value)
    for index, message in enumerate(messages):
        role = message.get("role")
        if role not in ("user", "assistant", "system", "developer", "tool"):
            raise ValueError("portable_invalid_role")
        if message.keys() - _MESSAGE_FIELDS:
            raise ValueError("portable_unsupported_message_fields")
        if role != "assistant" and any(key in message for key in REASONING_FIELDS):
            raise ValueError("portable_reasoning_requires_assistant")
        if message.get("tool_calls") and message.get("toolCalls"):
            raise ValueError("portable_ambiguous_tool_calls")
        if role == "assistant" and (message.get("toolCalls") or message.get("tool_calls")):
            if message.get("content") is None:
                message["content"] = ""
            if not isinstance(message["content"], str):
                raise ValueError("portable_invalid_content")
        else:
            _text(message.get("content"), "portable_invalid_content")
        controls = {key: message.pop(key) for key in _CONTROLS if key in message}
        if controls:
            metadata.setdefault("message_controls", {}).setdefault(group, {})[str(index)] = controls
    return messages


def _question(record, metadata, *, cot):
    question = record.get("question")
    prompt = [{"role": "user", "content": question}] if isinstance(question, str) else question
    if not isinstance(prompt, list) or not prompt:
        raise ValueError("portable_invalid_question")
    assistant = {"role": "assistant", "content": record.get("answer")}
    if cot:
        parts = record.get("reasoning")
        if isinstance(parts, str):
            assistant["reasoning_content"] = _text(parts, "portable_invalid_cot_reasoning")
        elif isinstance(parts, list) and parts:
            # Same separator as the TRL writer. Lengths preserve original boundaries
            # even when a single reasoning part contains its own blank lines.
            assistant["reasoning_content"] = "\n\n".join(
                _text(part, "portable_invalid_cot_reasoning") for part in parts)
            metadata["reasoning_part_lengths"] = [len(part) for part in parts]
        else:
            raise ValueError("portable_invalid_cot_reasoning")
    return [*prompt, assistant]


def _ranked_pair(record, metadata):
    responses = record.get("responses")
    if not isinstance(responses, list) or len(responses) != 2:
        raise ValueError("portable_invalid_rlaif_pair")
    metadata["criterion"] = _text(record.get("criterion"), "portable_invalid_rlaif_criterion")
    metadata["responses"] = []
    ranked = {}
    for item in responses:
        if not isinstance(item, dict) or item.keys() - {"preference_rank", "response", "score", "feedback", "dimensions"}:
            raise ValueError("portable_invalid_rlaif_response")
        rank = item.get("preference_rank")
        if type(rank) is not int or rank not in (1, 2) or rank in ranked:
            raise ValueError("portable_invalid_rlaif_rank")
        ranked[rank] = item
        metadata["responses"].append({k: deepcopy(v) for k, v in item.items() if k != "response"})
    if any("score" in item for item in responses):
        if (any(type(item.get("score")) is not int or not 1 <= item["score"] <= 5 for item in responses)
                or ranked[1]["score"] <= ranked[2]["score"]):
            raise ValueError("portable_inconsistent_rlaif_scores")
    return {"chosen": ranked[1].get("response"), "rejected": ranked[2].get("response")}


def _preference(target, record, result, metadata):
    prompt = record.get("prompt")
    if isinstance(prompt, str):
        prompt = [{"role": "user", "content": prompt}]
    result["messages"] = _messages(prompt, "messages", metadata)
    pair = _ranked_pair(record, metadata) if target == "rlaif" else record
    for side in ("chosen", "rejected"):
        value = pair.get(side)
        if isinstance(value, str):
            value = [{"role": "assistant", "content": value}]
        result[side] = _messages(value, side, metadata)
        if any(m["role"] != "assistant" or m.get("tool_calls") or m.get("toolCalls") for m in result[side]):
            raise ValueError("portable_invalid_completion")
    if same_answer(result["chosen"][-1]["content"], result["rejected"][-1]["content"]):
        raise ValueError("portable_identical_answers")


def _validate_dialogue(messages, *, final):
    if not any(m["role"] == "user" for m in messages):
        raise ValueError("portable_missing_user")
    if final and messages[-1]["role"] != "assistant":
        raise ValueError("portable_missing_final_answer")
    if any(m["role"] == "tool" or m.get("tool_calls") or m.get("toolCalls") for m in messages):
        try:
            issue = conversation_issue(messages, final=final)
        except (TypeError, AttributeError) as exc:
            raise ValueError("portable_invalid_tool_history") from exc
        if issue:
            raise ValueError(issue)


def to_portable(target: str, record: dict, *, record_id: str) -> dict:
    """Project only native training rows. Reject audit histories and mixed schemas."""
    if not isinstance(target, str) or target not in TRAINING_FIELDS:
        raise ValueError("portable_unknown_target")
    _text(record_id, "portable_invalid_id")
    allowed = {*TRAINING_FIELDS[target], *_METADATA}
    if target != "cpt":
        allowed.add("tools")
    if target in ("sft", "multiturn", "dpo"):
        allowed.add("images")
    if not isinstance(record, dict) or record.keys() - allowed:
        raise ValueError("portable_unsupported_record")
    metadata = {key: deepcopy(record[key]) for key in _METADATA if key in record}
    result = {"id": record_id, "source_target": target}
    if target == "cpt":
        result.update(type="cpt", text=_text(record.get("text"), "portable_invalid_text"))
    elif target in PREFERENCE_TARGETS:
        result["type"] = "preference"
        _preference(target, record, result, metadata)
    else:
        messages = (_question(record, metadata, cot=target == "cot")
                    if target in ("cot", "gsm8k") else record.get("messages"))
        result.update(type="sft", messages=_messages(messages, "messages", metadata))
    if "messages" in result:
        messages = result["messages"]
        _validate_dialogue(messages, final=result["type"] == "sft")
        internal = [i for i, message in enumerate(messages) if _internal_system(message)]
        if internal:
            metadata["internal_system_indices"] = internal
        if "tools" in record:
            tools = record["tools"]
            if not isinstance(tools, list) or any(not isinstance(tool, dict) for tool in tools):
                raise ValueError("portable_invalid_tools")
            result["tools"] = deepcopy(tools)
        if target in ("sft", "multiturn", "dpo") and (images := training_image_references(record, record)):
            result["images"] = images.copy()
        if "training_control" in metadata:
            control = validate_training_control(metadata["training_control"])
            indices = {str(i) for i, m in enumerate(messages) if m["role"] == "assistant"}
            if control.get("by_message", {}).keys() - indices:
                raise ValueError("portable_invalid_control_index")
    if metadata:
        result["metadata"] = metadata
    return result


def project_jsonl(row: dict, *, reasoning="preserve") -> list[dict]:
    """Keep all objectives in one typed stream, with no per-turn expansion."""
    record = row
    if reasoning == "answer_only":
        record = dict(row)
        for field in ("messages", "chosen", "rejected"):
            if field in row:
                record[field] = sft_training_messages(row[field], drop=True)
        if "metadata" in record:
            record["metadata"] = {k: v for k, v in row["metadata"].items() if k != "reasoning_part_lengths"}
    return [{"kind": "records", "record": record, "images": row.get("images", [])}]


def _wrapped(text, tag):
    start, end = f"<{tag}>", f"</{tag}>"
    if (text.startswith(start + "\n") and text.endswith("\n" + end)
            and text.count(start) == text.count(end) == 1):
        return text[len(start) + 1:-len(end) - 1]
    return ""


def _internal_system(message):
    """Recognize complete workflow envelopes only. Never search quoted prose."""
    if message.get("role") != "system" or set(message) != {"role", "content"}:
        return False
    if is_reasoning_depth_control_message(message):
        return True
    text = message["content"]
    if _wrapped(text, "working_principles").strip():
        return True
    if text.startswith(_REVIEW_HEADER) and text.endswith(_REVIEW_FOOTER):
        return bool(text[len(_REVIEW_HEADER):-len(_REVIEW_FOOTER)].strip())
    header, _, body = _wrapped(text, "dialogue_style_context").partition("\n")
    if not body.strip():
        return False
    try:
        info = json.loads(header)
    except (ValueError, RecursionError):
        return False
    return (isinstance(info, dict) and set(info) == {"version", "catalog_sha256", "context_types"}
            and type(info["version"]) is int and info["version"] == 1
            and isinstance(info["catalog_sha256"], str) and bool(re.fullmatch("[a-f0-9]{64}", info["catalog_sha256"]))
            and isinstance(info["context_types"], list)
            and info["context_types"] == [t for t in _CONTEXT_TYPES if t in info["context_types"]]
            and header == json.dumps(info, sort_keys=True, separators=(",", ":")))


def for_training(row: dict, *, system_policy: str = "exclude_internal") -> dict:
    """Return a separate training view, keeping control indices aligned with turns."""
    if system_policy not in ("preserve", "exclude_internal"):
        raise ValueError("portable_invalid_system_policy")
    if not isinstance(row, dict) or row.get("type") not in ("sft", "preference", "cpt"):
        raise ValueError("portable_invalid_row")
    result = deepcopy(row)
    if result["type"] == "cpt" or system_policy == "preserve":
        return result
    messages = result.get("messages")
    if not isinstance(messages, list) or not messages or any(
            not isinstance(m, dict) or not isinstance(m.get("content"), str) for m in messages):
        raise ValueError("portable_invalid_messages")
    kept = [i for i, m in enumerate(messages) if not _internal_system(m)]
    if len(kept) != len(messages):
        result["messages"] = [messages[i] for i in kept]
        metadata = result.get("metadata", {})
        if not isinstance(metadata, dict):
            raise ValueError("portable_invalid_metadata")
        metadata.pop("internal_system_indices", None)
        for controls, key in ((metadata.get("training_control", {}), "by_message"),
                              (metadata.get("message_controls", {}), "messages")):
            if not isinstance(controls, dict) or not isinstance(controls.get(key, {}), dict):
                raise ValueError("portable_invalid_metadata")
            if key in controls:
                old = controls[key]
                controls[key] = {str(i): old[str(j)] for i, j in enumerate(kept) if str(j) in old}
    return result
