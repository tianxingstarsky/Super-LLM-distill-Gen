"""Tokenize oversized text tool histories on the same local Strata engine."""
from __future__ import annotations

from lib.model_protocols import _calls


def _count_message(message):
    """Project the chat turn to Strata's Messages counter, never the inference wire."""
    content = message.get("content", "")
    if content is None and message.get("tool_calls"):
        content = ""
    if not isinstance(content, str) or message.get("provider_state") is not None:
        # Image costs and opaque provider state cannot be represented here.
        raise ValueError("unsupported_token_count_message")
    role = message["role"]
    if role == "assistant":
        blocks = []
        if thought := message.get("reasoning_content"):
            blocks.append({"type": "thinking", "thinking": thought})
        if content:
            blocks.append({"type": "text", "text": content})
        for identity, name, _, args in _calls(message):
            blocks.append({"type": "tool_use", "id": identity, "name": name, "input": args})
        return {"role": role, "content": blocks or ""}
    if role == "tool":
        return {"role": "user", "content": [{"type": "tool_result",
                "tool_use_id": message["tool_call_id"], "content": content}]}
    return {"role": role, "content": content}


def fits_tool_turn(client, messages, tools, *, output, limit):
    """A failed count retains the original byte-bound refusal, never a larger window."""
    import httpx

    status = client._strata_status
    context = status.get("context")
    capacity = context.get("max_positions") if isinstance(context, dict) else None
    if type(capacity) is not int or capacity <= 0 or status.get("loaded") is not True:
        return False
    try:
        functions = [t["function"] for t in tools]
        payload = {"model": client.model, "messages": [_count_message(m) for m in messages],
                   "tools": [{"name": f["name"], "description": f.get("description", ""),
                              "input_schema": f["parameters"]} for f in functions],
                   "thinking": {"type": "enabled"}}
        response = httpx.post(client.base_url.rstrip("/") + "/messages/count_tokens",
                              json=payload, trust_env=False, follow_redirects=False, timeout=5.0)
        body = response.json() if response.status_code == 200 else None
    except (KeyError, ValueError, TypeError, httpx.HTTPError):
        return False
    count = body.get("input_tokens") if isinstance(body, dict) else None
    # The counter and Chat Completions use different envelopes. Reserve room
    # for role markers, tool framing and the entire requested completion.
    margin = 1024 + 32 * (len(messages) + len(tools))
    return type(count) is int and count > 0 and count + margin + output <= min(capacity, limit)
