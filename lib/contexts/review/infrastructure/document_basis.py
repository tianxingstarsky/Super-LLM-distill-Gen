"""One memo per set of user questions and allowed source passages, independent of the candidate."""
from lib.contexts.models.contracts import ModelJSONError
from lib.infrastructure.workflow_store import digest

from ..domain.document_basis import reading_schema, valid_readings


def independent_document_read(runtime, role, packet, policy):
    count = len(packet["questions"])
    schema = reading_schema(count)
    key = ["document_basis_v1", digest([role, policy["read"], packet, schema])]
    cached = runtime.checkpoint_has(["call", key])
    notes = runtime.ask(key, role, "workflow.review_reference", packet, model_stage="review",
                        prompt_stage="review", instruction=policy["read"], response_schema=schema,
                        structured_response_attempts=1, allow_reasoning_fallback=False)
    if not valid_readings(notes, count):
        # ask() persists decoded JSON before checking its turn coverage. Let
        # recovery retry this memo only, never a valid assessment or draft.
        runtime.invalidate_checkpoint(["call", key])
        error = ModelJSONError(1)
        error.response_details = {"invalid_document_basis": notes, "checkpoint_sha256": digest(["call", key])}
        raise error
    runtime.event("document_basis", cached=cached, turns=count, input_sha256=digest(packet),
                  checkpoint_sha256=digest(["call", key]))
    return {"version": 1, "input_sha256": digest(packet), "checkpoint_sha256": digest(["call", key]),
            "readings": notes["readings"]}
