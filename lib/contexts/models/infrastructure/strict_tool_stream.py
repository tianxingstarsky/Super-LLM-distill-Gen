"""Native Chat tool streams assembled by the OpenAI SDK."""
from copy import deepcopy
from urllib.parse import urlsplit

from openai.lib.streaming.chat import ChatCompletionStreamState


def request_strict_tool_stream(client, kwargs, *, on_stream=None, check_cancel=None):
    # Scope the official beta route to this request; never mutate a shared
    # client, loosen strict mode, or forward credentials to another host.
    sdk = client.client
    endpoint = urlsplit(client.base_url)
    if endpoint.hostname == "api.deepseek.com":
        if endpoint.scheme != "https" or endpoint.path.rstrip("/") not in ("", "/v1", "/beta"):
            raise ValueError("model_strict_tools_endpoint_unsupported")
        sdk = sdk.with_options(base_url="https://api.deepseek.com/beta")
    wire = {**deepcopy(kwargs), "stream": True, "stream_options": {"include_usage": True}}
    # No response_format or prose JSON parsing. The provider constrains the
    # tool arguments. SDK accumulation retains unknown reasoning_content too.
    stream = sdk.chat.completions.create(**wire)
    return consume_chat_tool_stream(stream, on_stream=on_stream, check_cancel=check_cancel or client.cancel_check)


def consume_chat_tool_stream(stream, *, on_stream, check_cancel):
    """Share accumulation and live deltas without sharing strict endpoint rules."""
    state = ChatCompletionStreamState()
    seen = False
    incomplete = False
    finished = False
    usage = None
    try:
        iterator = iter(stream)
        while True:
            if check_cancel:
                check_cancel()
            try:
                chunk = next(iterator)
            except StopIteration:
                break
            except Exception:
                if not seen:
                    raise
                incomplete = True
                break
            if chunk.usage is not None:
                usage = chunk.usage.model_dump()
            # Only the usage-only tail can follow a terminal choice. Reject
            # malformed indices before the SDK can merge distinct decisions.
            if (incomplete or len(chunk.choices) > 1
                    or chunk.choices and (finished or chunk.choices[0].index != 0)):
                incomplete = True
                continue
            try:
                state.handle_chunk(chunk)
            except (AttributeError, IndexError, KeyError, TypeError, ValueError):
                incomplete = True
                continue
            seen = True
            if chunk.choices and chunk.choices[0].finish_reason:
                finished = True
            if on_stream:
                for choice in chunk.choices:
                    delta = choice.delta
                    for channel, text in (("reasoning", getattr(delta, "reasoning_content", None)),
                                          ("text", delta.content)):
                        if text:
                            on_stream({"type": "delta", "channel": channel, "text": text, "delivery": "stream"})
                    for call in delta.tool_calls or []:
                        if call.function and call.function.arguments:
                            on_stream({"type": "delta", "channel": "text", "text": call.function.arguments,
                                       "tool_index": call.index, "delivery": "stream", "tool_arguments": True})
    finally:
        stream.close()
    response = state.current_completion_snapshot.model_dump() if seen else {"choices": [], "usage": {}}
    if usage is not None:
        response["usage"] = usage
    if incomplete or not seen or not response.get("choices") or any(not c.get("finish_reason") for c in response["choices"]):
        response["stream_incomplete"] = True
    return response
