"""Conversational TRL records, before the user's model-specific chat template.

https://huggingface.co/docs/trl/en/dataset_formats
"""
from __future__ import annotations

from .platform_dialogue import check_record, check_tool_fields, normalize_sft
from .trainer_formats import to_trl_preference


def _visual_blocks(content):
    blocks = []
    for index, text in enumerate(content.split("<image>")):
        if index:
            blocks.append({"type": "image"})
        if text:
            blocks.append({"type": "text", "text": text})
    return blocks


def _visual_preference(row):
    if row.get("tools"):
        raise ValueError("trl_visual_tools_unsupported")
    prompt = row.get("messages")
    if not isinstance(prompt, list) or not prompt:
        raise ValueError("trl_messages_required")
    record = {}
    for side in ("chosen", "rejected"):
        answer = row.get(side)
        if not isinstance(answer, list) or len(answer) != 1:
            raise ValueError("trl_single_preference_answer_required")
        messages, _, images = normalize_sft({**row, "messages": [*prompt, answer[0]]})
        record[side] = [messages.pop()]
    if record["chosen"][0]["content"].strip() == record["rejected"][0]["content"].strip():
        raise ValueError("trl_preference_answers_must_differ")
    record.update(prompt=messages, images=images.copy())
    for group in ("prompt", "chosen", "rejected"):
        for message in record[group]:
            message["content"] = _visual_blocks(message["content"])
    return record


def project_trl(row: dict, *, reasoning="preserve") -> list[dict]:
    """Preserve thinking separately. A compatible chat template is required."""
    kind = check_record(row, reasoning)
    images = []
    if kind == "cpt":
        record = {"text": row["text"]}
    elif kind == "preference" and row.get("images"):
        # Keep array-valued content separate from text DPO's string column.
        record = _visual_preference(row)
        images = record["images"]
        kind = "vision_dpo"
    elif kind == "preference":
        if not isinstance(row.get("tools", []), list):
            raise ValueError("trl_invalid_tools")
        check_tool_fields(row.get("tools", []))
        record = to_trl_preference({"prompt": row.get("messages"), "chosen": row.get("chosen"),
                                    "rejected": row.get("rejected"), "tools": row.get("tools")})
        if not isinstance(record["prompt"], list):
            raise ValueError("trl_messages_required")
        if any("<image>" in m.get("content", "") for key in ("prompt", "chosen", "rejected") for m in record[key]):
            raise ValueError("trl_image_placeholder_mismatch")
        kind = "dpo"
    else:
        messages, tools, images = normalize_sft(row)
        record = {"messages": messages}
        if images and tools:
            raise ValueError("trl_visual_tools_unsupported")
        if tools:
            record["tools"] = tools
        if images:
            record["images"] = images
            for message in messages:
                message["content"] = _visual_blocks(message["content"])
        kind = "vision" if images else "tools" if tools else "text"
    if reasoning == "answer_only":
        for group in ("messages", "prompt", "chosen", "rejected"):
            for message in record.get(group, []):
                message.pop("thinking", None)
    return [{"kind": kind, "record": record, "images": images}]
