"""Bind recorded notebook observations to the exact solution under review."""
import json
from itertools import pairwise

from .tutor_comparison import numbered_source
from .tutor_material import unpack


def notebook_examples(receipts, question, answer):
    """Extract teacher or reviewer checks from replayed receipts without judging their mathematics."""
    sources = (
        (question, {"A": answer}),
        (numbered_source(question, "Q"), {"A": numbered_source(answer, "D")}),
    )
    examples = []
    for receipt, continuation in pairwise(receipts):
        role = receipt["role"]
        if role not in ("teacher", "reviewer") or continuation["role"] != role:
            continue
        message = receipt["response"]["choices"][0]["message"]
        calls = message.get("tool_calls")
        if not calls:
            continue
        messages = receipt["request"]["messages"]
        if role == "reviewer":
            text, _ = unpack(next(m["content"] for m in reversed(messages) if m["role"] == "user"))
            material = json.loads(text)
            if (material.get("question"), material.get("candidate_answers")) not in sources:
                continue
        else:
            # A computation made for a superseded draft cannot validate its replacement.
            prompt = next(m for m in reversed(messages) if m["role"] == "user" and not m.get("name"))
            delivered = continuation["response"]["choices"][0]
            if (unpack(prompt["content"])[0] != question or delivered.get("finish_reason") != "stop"
                    or delivered["message"].get("content") != answer):
                continue

        # Only the appended observations belong to this response, even if a prior ID recurs.
        prefix = [*messages, message]
        following = continuation["request"]["messages"]
        if following[:len(prefix)] != prefix or len(following) != len(prefix) + len(calls):
            continue
        for call, reply in zip(calls, following[len(prefix):]):
            if reply["role"] != "tool" or reply.get("tool_call_id") != call["id"]:
                continue
            observation = json.loads(reply["content"])
            if "error" in observation or not observation.get("value") or "code" not in observation:
                continue
            function = call["function"]
            code = observation["code"]
            if function["name"] == "check_python" and json.loads(function["arguments"]) == {"code": code}:
                examples.append(dict(call_id=call["id"], role=receipt["role"], code=code, value=observation["value"]))
    return examples
