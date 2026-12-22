"""Expose separate reading decisions on the existing, checkpointed lead dialogue."""
from copy import deepcopy
import json

from jsonschema import Draft202012Validator

from lib.contexts.models.contracts import ModelJSONError
from ..application.review_dialogue import decide_in_conversation
from ..domain.guided_review import guided_schema, parse_editor_submission
from ..domain.reading_commands import editor_tools, validated_command
from ..domain.review_dialogue import project_tool_ids


def _text(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _lessons(editor, enabled):
    messages = [{"role": "system", "content": editor["review"] + "\n" + editor["investigation"]["instruction"]}]
    if enabled:
        for question, reply in editor["editor_lesson"]:
            messages.extend([{"role": "user", "content": question}, {"role": "assistant", "content": reply}])
        for index, case in enumerate(editor["practice"]):
            messages.append({"role": "user", "content": case["user"]})
            for i, (name, args, receipt) in enumerate(case["turns"]):
                key = f"editor_lesson_{index}_{i}"
                messages.extend([{"role": "assistant", "content": "", "tool_calls": [
                    {"type": "function", "id": key, "function": {"name": name, "arguments": _text(args)}}]},
                    {"role": "tool", "tool_call_id": key, "content": _text(receipt)}])
    return messages


def request_reading_decision(runtime, key, role, payload, practice, investigation):
    editor = practice["editor_commands"]
    previous = practice.get("leader_attempts", ())
    document = payload["candidate"]["turns"]
    restore = payload.get("draft_changes", {})
    if previous and previous[-1].get("revision", {}).get("passage_edit"):
        restore = ["previous"]
    independent = bool(editor.get("independent_reading"))
    basis = []
    if independent and not previous:
        # Only the source lookup and calculator belong in this menu. In
        # particular the IDs in the revision tools encode the author's draft.
        from .review_evolution_request import _tool_turn

        def read(blind_key, messages, tool, capture, *, consult):
            return _tool_turn(runtime, blind_key, role, messages, tool, True, capture=capture,
                              require_tool=True, investigation=investigation if consult else None)

        basis = investigation.establish_basis(payload, read)
    actions, observations = editor_tools(guided_schema(document)["properties"]["checks"], restore,
                                         independent_reading=independent)
    investigation.enable_editor(observations, payload, allow_parallel_learning=independent)
    schemas = {a["function"]["name"]: Draft202012Validator(a["function"]["parameters"]) for a in actions}
    prefix = _lessons(editor, bool(practice["pairs"]))
    # Keep the full, paired prior calls on the wire. The current manuscript appears once.
    body = {k: v for k, v in payload.items() if k not in {
        "prior_revisions", "watch_subject", "revision_brief", "answer_lines", "draft_changes"}}
    if restore:
        body["available_rollbacks"] = list(restore)
    current = {"role": "user", "content": _text(body)}
    client = runtime.client(role, stage="review")
    lead = getattr(runtime, "production_lead", None)
    history = (lead.review_dialogue(client, role, [*prefix, *basis, current],
        [*actions, *investigation.tools], prior_attempts=previous) if lead else [])
    prepared = [*prefix, *history, *basis, current]
    from lib.bootstrap.review_evolution import review_evolution_tool_transport
    transport = review_evolution_tool_transport(runtime)

    def submit(call_key, exchange, capture):
        def request(messages, tools):
            return transport.prepared_tool_turn(call_key, role, project_tool_ids(messages), tools,
                model_stage="review", strict=True, require_tool=True, capture_details=True,
                checkpoint_incomplete=True)

        messages, response = investigation.consult([*prepared, *exchange], actions, request, capture)
        assistant = response["assistant"]
        capture(messages, assistant, *investigation.lesson_receipts)
        details = deepcopy(response.get("response_details", {}))
        try:
            call = investigation.editor_action(assistant)
            name = call["function"]["name"]
            arguments = json.loads(call["function"]["arguments"])
            if not call.get("id"):
                raise ValueError("invalid_editor_arguments")
            raw = validated_command(name, arguments, document, investigation.lessons, schemas,
                                    retained_group=editor.get("retained_group") == 1)
            if any(c.get("protected") for c in raw["correction"]):
                details["reading_retained_group"] = 1
            if raw.get("selection"):
                details["reading_selection"] = raw["selection"]
        except (KeyError, TypeError, ValueError) as error:
            invalid = ModelJSONError(1)
            invalid.response_details = details
            raise invalid from error
        return raw, details, assistant

    return decide_in_conversation(key, payload, prepared, submit, parse_editor_submission, editor["feedback"],
                                  runtime.recipe["review_repair"], investigation=investigation)
