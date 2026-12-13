"""One author patch for cited geometry conflicts. The caller rechecks the candidate."""
import json

from jsonschema import Draft202012Validator

from lib.prompts.workflow_tutor_geometry_review import (
    GEOMETRY_REPAIR_VERSION, PATCH_DESCRIPTION, PATCH_NAME, repair_request,
)
from ..domain.knowledge_reasoning_editor import EDIT_KNOWLEDGE_REASONING, apply_local_edits
from ..domain.tutor_geometry_evidence import corrected_relation, geometry_findings


def geometry_review(svg, anonymous):
    return {label: findings for label, text in anonymous.items()
            if (findings := geometry_findings(svg, text))}


def geometry_patch_tool(targets):
    edit = dict(type="object", additionalProperties=False, required=["id", "new_text"],
                properties={"id": dict(type="string", enum=list(targets)), "new_text": dict(type="string")})
    schema = dict(type="object", additionalProperties=False, required=["edits"],
                  properties={"edits": dict(type="array", items=edit, maxItems=len(targets))})
    return {"type": "function", "function": dict(name=PATCH_NAME, description=PATCH_DESCRIPTION, parameters=schema)}


def _unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate_geometry_field")
    return fields


def _apply(work, choice, targets, schema):
    if not isinstance(choice, dict) or choice.get("finish_reason") not in ("tool_calls", "stop"):
        raise ValueError("incomplete_geometry_patch")
    message = choice.get("message")
    calls = message.get("tool_calls") if isinstance(message, dict) else None
    if (not isinstance(calls, list) or len(calls) != 1 or not isinstance(calls[0], dict)
            or not isinstance(calls[0].get("function"), dict)
            or calls[0]["function"].get("name") != PATCH_NAME):
        raise ValueError("invalid_geometry_patch")

    raw = calls[0]["function"].get("arguments")
    if not isinstance(raw, str):
        raise ValueError("missing_geometry_edits")
    payload = json.loads(raw, object_pairs_hook=_unique_fields)
    if not Draft202012Validator(schema).is_valid(payload):
        raise ValueError("invalid_geometry_edits")
    edits = []
    for edit in payload["edits"]:
        old, new = targets[edit["id"]], edit["new_text"]
        edits.append(dict(old_text=old, new_text=corrected_relation(old, new)))
    # Only the host resolves source spans. Preserve the model's raw tool call in the receipt.
    function = dict(name=EDIT_KNOWLEDGE_REASONING, arguments=json.dumps(dict(status="edited", edits=edits, issues=[])))
    submitted = dict(message, tool_calls=[dict(calls[0], function=function)])
    return apply_local_edits(work, submitted)


def local_repair(port, index, initial, work, feedback, findings):
    """At most one request. Never spend a call on an ambiguous span or a drawing alone."""
    observations = [item for item in findings if item["field"] == "answer"]
    receipt = dict(version=GEOMETRY_REPAIR_VERSION, attempted=False, call=None, status="skipped")
    if not observations:
        return None, dict(receipt, reason="no_answer_conflict")
    quotes = [item["quote"] for item in observations]
    for quote in quotes:
        start = work.find(quote)
        if not quote.strip() or start < 0 or work.find(quote, start + 1) >= 0:
            return None, dict(receipt, reason="unbound_geometry_quote")

    messages = [*initial, {"role": "assistant", "content": work}, repair_request(feedback, observations)]
    targets = {f"g{i}": quote for i, quote in enumerate(quotes, 1)}
    tool = geometry_patch_tool(targets)
    choice = port.submit(index, "teacher", messages, [tool])
    receipt.update(attempted=True, call=index)
    try:
        revised, patch = _apply(work, choice, targets, tool["function"]["parameters"])
    except (ValueError, RecursionError) as exc:
        return None, dict(receipt, status="rejected", reason=str(exc))
    return revised, dict(receipt, status="patched", reason="", patch=patch)
