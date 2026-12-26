"""Continue one disputed review before forwarding a decision to an author or memory."""
from copy import deepcopy

from lib.contexts.models.contracts import (
    BudgetExceeded, ModelJSONError, ModelQueueTimeout, ModelRequestError, ModelStreamError,
)
from lib.domain.workflow_quality import canonical
from ..domain.candidate_content import candidate_digest
from ..domain.reading_commands import InvalidEditorArguments, pending_review_calls
from ..domain.review_dialogue import reading_submission_feedback, review_field_conflicts, source_dispute
from ..domain.revision_issues import (
    reading_check_followup, reading_check_targets, unchecked_reading_issues, unchanged_reading_issues,
)


def decide_in_conversation(key, payload, prepared, submit, parse, question, config, *,
                           reading_question=None, reading_schema=None, investigation=None):
    """Return a conflict to the author of the decision, with the original call and receipt."""
    from ..domain.guided_review import decision_conflict

    turns = []
    receipt = {}

    def capture(messages, assistant, *receipts):
        # The prefix already lives in the goal. Save only this draft's own exchange.
        turns[:] = deepcopy([*messages[len(prepared):], assistant, *receipts])

    def recorded(details):
        return {**details, "leader_request": deepcopy(prepared[-1]), "leader_turns": deepcopy(turns),
                **({"review_dialogue": deepcopy(receipt)} if receipt else {})}

    call_key = key
    while True:
        raw, details, location = None, {}, None
        try:
            raw, details, _ = submit(call_key, turns, capture)
            try:
                assessment = parse(raw)
            except (KeyError, TypeError, ValueError) as error:
                raise ModelJSONError(1) from error
            conflict = decision_conflict(assessment, config, payload)
            reading_release = payload.get("reading_review_version") == 2 and assessment["verdict"]["keep"]
            if reading_release:
                previous = unchanged_reading_issues(payload) + receipt.get("reading_issues", [])
                document = payload["candidate"]["turns"]
                uncovered = unchecked_reading_issues(document, raw.get("watch", []), assessment["checks"], previous)
                if uncovered:
                    conflict = {**(conflict or {}), "reading_issues": uncovered}
            location = source_dispute(payload, assessment)
            if location and (not receipt or (location == receipt.get("location")
                    and assessment["verdict"]["reason"] == receipt.get("reason"))):
                conflict = conflict or location
            # Ask once about all remaining published discrepancies. A scratch
            # calculation or a quoted counterexample need not invalidate the draft.
            if not receipt and not conflict and assessment["verdict"]["keep"]:
                calculator = payload.get("production_context", {}).get("calculator", {})
                differences = [d for d in calculator.get("differences", ())
                               if any(ref.startswith("A") for ref in d["references"])]
                if differences:
                    conflict = {"calculator": differences}
            if not receipt and conflict and reading_release and payload.get("reading_check_targets") == 1:
                single_subject = bool(payload.get("watch_subject"))
                if payload.get("reading_check_carry") == 1:
                    conflict.update(reading_check_followup(document, previous, uncovered, single_subject=single_subject))
                elif uncovered:
                    conflict["reading_check_targets"] = reading_check_targets(
                        document, uncovered, single_subject=single_subject)
            if not conflict or receipt:
                if receipt:
                    receipt["outcome"] = "unresolved" if conflict else "reconsidered"
                return assessment, raw, recorded(details)
        except ModelJSONError as error:
            details = getattr(error, "response_details", None) or details
            if receipt or not turns or details.keys() & {"incomplete_response", "repair_confirmation",
                                                        "passage_confirmation", "evidence_completion", "field_completion"}:
                error.response_details = recorded(details)
                raise
            conflict = {"submission": str(error.__cause__ or "invalid_submission")}
            if (isinstance(error.__cause__, InvalidEditorArguments) and investigation
                    and investigation.reading.get("reference_feedback")):
                conflict["fields_to_correct"] = error.__cause__.conflicts
                if any(item["rule"] == "enum" and item["path"].startswith("$.checks[")
                       for item in error.__cause__.conflicts):
                    conflict["reference"] = investigation.reading["reference_feedback"]
            if reading_schema and raw is not None and (fields := review_field_conflicts(reading_schema, raw)):
                conflict.update(reading_submission_feedback(payload, raw, fields))
        except (ModelRequestError, ModelStreamError, ModelQueueTimeout, BudgetExceeded) as error:
            error.response_details = recorded(getattr(error, "response_details", {}))
            raise

        # A prose-only reply has no tool id. Never invent a call or a user message.
        # Preserve the original calculator guidance only when that is the
        # discrepancy returned to the editor, not merely a feature of the run.
        followup = reading_question if reading_question and not conflict.get("calculator") else question
        # Attach the reader's own counterexamples to an already requested clarification.
        # They are not a conflict by themselves and cannot force another request.
        if investigation and investigation.contrasts:
            conflict = {**conflict, "contrasts": investigation.contrasts}
            followup += "\n" + investigation.probe_followup
        note = canonical({"question": followup, "unresolved": conflict})
        calls = pending_review_calls(turns)
        feedback = [{"role": "tool", "tool_call_id": call["id"], "content": note} for call in calls]
        if not feedback:
            feedback = [{"role": "system", "content": note}]
        turns.extend(feedback)
        call_key = ["review_dialogue", key, candidate_digest(turns)]
        receipt = {"version": 2, "first_key": key, "first_response": raw, "first_details": details,
                   "feedback": feedback, "continuation_key": call_key, "outcome": "incomplete"}
        if isinstance(conflict, dict) and conflict.get("reading_issues"):
            receipt["reading_issues"] = conflict["reading_issues"]
        if location:
            receipt.update(location=location, reason=assessment["verdict"]["reason"])


def review_in_context(key, payload, question, submit, parse, *, recover_format=None):
    """Reuse the exact prior reviewer turn, including its native tool call, if any."""
    def read(call_key, exchange):
        raw, details, assistant = submit(call_key, exchange)
        try:
            return parse(raw), raw, details, assistant
        except (KeyError, TypeError, ValueError) as error:
            invalid = ModelJSONError(1)
            invalid.response_details = details
            if recover_format:
                invalid.submission = raw
            raise invalid from error

    try:
        assessment, raw, details, assistant = read(key, ())
    except ModelJSONError as error:
        if not recover_format:
            raise
        # Only the initial text submission may request a format correction.
        # Its replacement and any later substantive dispute are not retried.
        assessment, raw, details, assistant = recover_format(error, read)
    dispute = source_dispute(payload, assessment) if question else None
    from ..domain.guided_review import visual_approval_conflict
    approval_conflict = visual_approval_conflict(payload, assessment)
    if approval_conflict:
        dispute, question = approval_conflict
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
    if approval_conflict:
        outcome = ("unresolved" if visual_approval_conflict(payload, final) else
                   "maintained" if final["verdict"]["keep"] else "withdrawn")
    elif source_dispute(payload, final) == dispute and final["verdict"]["reason"] == assessment["verdict"]["reason"]:
        outcome = "unresolved"
    return final, reply, {**captured, "review_dialogue": {**deepcopy(receipt), "outcome": outcome}}
