"""Replay the initial review and its already-paid supplements in wire order."""
import json

from lib.contexts.models.contracts import ModelJSONError

from ..domain.candidate_content import candidate_digest
from ..domain.review_json import decode_review_arguments


def _rejected_submission(reply, call_id):
    if reply.get("role") != "tool" or reply.get("tool_call_id") != call_id:
        return False
    try:
        data = json.loads(reply["content"])
    except (KeyError, TypeError, ValueError):
        return False
    return isinstance(data, dict) and data.get("status") == "submission_rejected"


def split_supplements(investigation):
    """Leave lookups and the original vote for the ordinary strict parser."""
    replay = getattr(investigation, "recorded_submission", None)
    if replay:
        history, details = replay
        for index, message in enumerate(history[:-1]):
            calls = message.get("tool_calls") or []
            if (message.get("role") == "assistant" and len(calls) == 1
                    and calls[0].get("function", {}).get("name") == "submit_guided_review"):
                if (details.get("transport") == "codex_app_server"
                        and _rejected_submission(history[index + 1], calls[0].get("id"))):
                    continue
                investigation.recorded_submission = history[:index + 1], details
                return history[index + 1:]
    return []


def recorded_supplement(turns, name, expected, prior):
    """Authenticate the feedback, exact parent vote and response before revalidating the patch."""
    try:
        feedback, assistant = turns[:2]
        call, = assistant["tool_calls"]
        function = call["function"]
        fields = decode_review_arguments(function["arguments"])
        if (feedback != expected["feedback"] or assistant["role"] != "assistant"
                or (assistant.get("content") or "").strip() or call["type"] != "function"
                or function["name"] != name or not call["id"] or not prior
                or candidate_digest({key: prior[key] for key in expected}) != candidate_digest(expected)
                or candidate_digest(fields) != candidate_digest(prior["fields"])):
            raise ValueError("review_supplement_mismatch")
    except (AttributeError, KeyError, TypeError, ValueError) as error:
        raise ModelJSONError(1) from error
    del turns[:2]
    return fields, prior.get("response_details", {}), assistant
