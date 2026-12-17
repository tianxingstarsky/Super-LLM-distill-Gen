"""Continue one disputed review before forwarding a decision to an author or memory."""
from copy import deepcopy

from lib.contexts.models.contracts import (
    BudgetExceeded, ModelJSONError, ModelQueueTimeout, ModelRequestError, ModelStreamError,
)
from lib.domain.workflow_quality import canonical
from ..domain.candidate_content import candidate_digest
from ..domain.review_dialogue import source_dispute


def review_in_context(key, payload, question, submit, parse):
    """Reuse the exact prior reviewer turn, including its native tool call, if any."""
    def read(call_key, exchange):
        raw, details, assistant = submit(call_key, exchange)
        try:
            return parse(raw), raw, details, assistant
        except (KeyError, TypeError, ValueError) as error:
            invalid = ModelJSONError(1)
            invalid.response_details = details
            raise invalid from error

    assessment, raw, details, assistant = read(key, ())
    dispute = source_dispute(payload, assessment) if question else None
    if not dispute:
        return assessment, raw, details

    note = {"origin": "production_lead", "question": question, "location": dispute,
            "required_fields": sorted(raw)}
    calls = assistant.get("tool_calls")
    if calls:
        feedback = {"role": "tool", "tool_call_id": calls[0]["id"], "content": canonical(note)}
    else:
        feedback = {"role": "system", "content": canonical(note)}
    exchange = (assistant, feedback)
    follow_key = ["review_dialogue", key, candidate_digest(exchange)]
    receipt = {"version": 1, "first_key": key, "first_response": raw,
               "first_details": details, "feedback": feedback, "continuation_key": follow_key}
    try:
        final, reply, captured, _ = read(follow_key, exchange)
    except (ModelJSONError, ModelRequestError, ModelStreamError, ModelQueueTimeout, BudgetExceeded) as error:
        error.response_details = {**getattr(error, "response_details", {}),
                                  "review_dialogue": {**receipt, "outcome": "incomplete"}}
        raise
    outcome = "withdrawn" if final["verdict"]["keep"] else "maintained"
    if source_dispute(payload, final) == dispute and final["verdict"]["reason"] == assessment["verdict"]["reason"]:
        outcome = "unresolved"
    return final, reply, {**captured, "review_dialogue": {**deepcopy(receipt), "outcome": outcome}}
