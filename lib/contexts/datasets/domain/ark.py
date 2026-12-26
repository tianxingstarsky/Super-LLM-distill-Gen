"""Volcengine Ark text and multimodal tuning. Only final replies can carry reasoning.

https://docs.volcengine.com/docs/ark/multimodal-fine-tuning-data-format?lang=zh
"""
from __future__ import annotations

import json

from .platform_dialogue import check_record, conversation, normalize_sft


def _input(message, refs):
    blocks = []
    for index, text in enumerate(message["content"].split("<image>")):
        if index:
            # The file writer resolves this validated reference to a data URI.
            blocks.append({"type": "image_url", "image_url": {"url": next(refs)}})
        if text:
            blocks.append({"type": "text", "text": text})
    return {"role": message["role"], "content": blocks}


def _preference(row, preserve):
    if row.get("images") or row.get("tools"):
        raise ValueError("ark_preference_context_unsupported")
    prompt = row.get("messages")
    if not isinstance(prompt, list) or not prompt:
        raise ValueError("ark_messages_required")
    choices = []
    for key, score in (("chosen", 1), ("rejected", 0)):
        answer = row.get(key)
        if not isinstance(answer, list) or len(answer) != 1:
            raise ValueError("ark_single_preference_answer_required")
        messages = conversation([*prompt, answer[0]], [])
        if any("<image>" in m["content"] for m in messages):
            raise ValueError("ark_image_placeholder_mismatch")
        if preserve and any(m.get("thinking") for m in messages[:-1]):
            raise ValueError("ark_dpo_context_reasoning_unsupported")
        item = {"content": messages[-1]["content"], "score": score, "lm_loss_mask": score}
        if preserve and messages[-1].get("thinking"):
            item["reasoning_content"] = messages[-1]["thinking"]
        choices.append(item)
    if choices[0]["content"].strip() == choices[1]["content"].strip():
        raise ValueError("ark_preference_answers_must_differ")
    if ("reasoning_content" in choices[0]) != ("reasoning_content" in choices[1]):
        raise ValueError("ark_mixed_preference_reasoning")
    context = [_input(m, iter(())) if m["role"] != "assistant" else
               {"role": "assistant", "content": m["content"], "loss_weight": 0}
               for m in messages[:-1]]
    return {"messages": [*context, {"role": "assistant", "choices": choices}],
            "thinking": {"type": "enabled" if "reasoning_content" in choices[0] else "disabled"}}


def _dialogue(row, preserve):
    messages, tools, images = normalize_sft(row)
    split = preserve and any(m.get("thinking") for m in messages)
    history, outputs = [], []
    refs = iter(images)
    used = 0
    pending = []
    for message in messages:
        role = message["role"]
        if role in ("system", "user"):
            history.append(_input(message, refs))
            used += message["content"].count("<image>")
            continue
        if role == "tool":
            # Ark pairs tools by position. Never attach a parallel result to a different call.
            if not pending or message["tool_call_id"] != pending.pop(0):
                raise ValueError("ark_tool_result_order")
            history.append({"role": "tool", "content": message["content"]})
            continue
        item = {"role": "assistant", "content": message.get("content", "")}
        if "tool_calls" in message:
            if split and message.get("thinking"):
                raise ValueError("ark_tool_reasoning_unsupported")
            item["tool_calls"] = []
            for call in message["tool_calls"]:
                pending.append(call["id"])
                function = call["function"]
                arguments = json.dumps(function["arguments"], ensure_ascii=False, separators=(",", ":"))
                item["tool_calls"].append({"type": "function", "function": {
                    "name": function["name"], "arguments": arguments}})
            history.append(item)
            continue
        if split or message is messages[-1]:
            final = {**item, "loss_weight": 1}
            if split and message.get("thinking"):
                final["reasoning_content"] = message["thinking"]
            record = {"messages": [*history, final],
                      "thinking": {"type": "enabled" if "reasoning_content" in final else "disabled"}}
            if tools:
                record["tools"] = tools
            outputs.append({"kind": "vision" if used else "tools" if tools else "text",
                            "record": record, "images": images[:used]})
            # Do not train the same answer again as a non-thinking prefix.
            history = [{**m, "loss_weight": 0} if m["role"] == "assistant" else m for m in history]
            item["loss_weight"] = 0
        history.append(item)
    return outputs


def project_ark(row: dict, *, reasoning="preserve") -> list[dict]:
    """Target Ark models supporting the per-example thinking switch."""
    try:
        kind = check_record(row, reasoning)
        if kind == "cpt":
            return [{"kind": "cpt", "record": {"text": row["text"]}, "images": []}]
        if kind == "preference":
            return [{"kind": "dpo", "record": _preference(row, reasoning == "preserve"), "images": []}]
        return _dialogue(row, reasoning == "preserve")
    except ValueError as exc:
        if str(exc).startswith(("trl_", "platform_")):
            raise ValueError("ark_" + str(exc).partition("_")[2]) from exc
        raise
