"""Find a concrete reason to question a rejection, without deciding it for the reviewer."""
import re

from jsonschema import Draft202012Validator

from .revision_issues import reading_check_followup, unchecked_reading_issues, unchanged_reading_issues


def project_tool_ids(messages):
    """Namescope only ids reused by separate chat replies. Keep receipts unchanged."""
    seen, pending, projected = set(), {}, []
    for index, message in enumerate(messages):
        if message.get("tool_calls"):
            calls = []
            for call in message["tool_calls"]:
                original = call.get("id")
                if original in seen and original not in pending:
                    alias = f"replay_{index}_{len(calls)}"
                    while alias in seen:
                        alias += "_"
                    call = {**call, "id": alias}
                pending[original] = call.get("id")
                seen.add(pending[original])
                calls.append(call)
            message = {**message, "tool_calls": calls}
        elif message.get("role") == "tool" and message.get("tool_call_id") in pending:
            message = {**message, "tool_call_id": pending.pop(message["tool_call_id"])}
        projected.append(message)
    return projected

_ABSENCE = re.compile(
    r"未(?:提供|交代|提及|给出|出现|说明|包含|确认)|无(?:依据|出处)|没有(?:依据|提供|给出|出现|提到|出处)|"
    r"缺(?:少|乏).{0,12}(?:依据|出处|证据)|不可见|看不到|"
    r"\b(?:missing|unsupported|not (?:provided|stated|given|mentioned|in the)|no (?:evidence|basis|source))\b", re.I)
_QUANTITY = re.compile(r"(?<![\w.])\d+(?:\.\d+)?\s*(?:[%‰℃°]|[a-zA-Z]{1,16}\b|[\u3400-\u9fff])", re.ASCII)
_QUOTE = re.compile(r'["“「‘]([^"”」’\n]{6,160})["”」’]')


def source_dispute(payload, assessment):
    """Look only at already scoped evidence. Matching text alone cannot reverse a verdict."""
    verdict = assessment.get("verdict", {})
    if (verdict.get("keep") is not False or verdict.get("grounded") is not False
            or "production_context" not in payload or payload.get("target") not in {"sft", "multiturn"}):
        return None
    reason = verdict["reason"]
    source = payload.get("source_evidence")
    evidence = source.get("teacher_evidence") if isinstance(source, dict) else None
    if not isinstance(evidence, str) or not evidence or not _ABSENCE.search(reason):
        return None
    disputed = (assessment.get("focus") or {}).get("defect") or reason
    # A single common number or a quote of the question is not a counterexample.
    quantities = {re.sub(r"\s+", "", q) for q in _QUANTITY.findall(disputed)}
    matches = {}
    if len(quantities) >= 2:
        for match in _QUANTITY.finditer(evidence):
            key = re.sub(r"\s+", "", match[0])
            if key in quantities:
                matches.setdefault(key, match.span())
                if len(matches) == 3:
                    break
    spans = list(matches.values()) if len(matches) >= 2 else []
    for quote in _QUOTE.findall(reason):
        if quote in disputed and (start := evidence.find(quote)) >= 0:
            spans.append((start, start + len(quote)))
            break
    if spans:
        return {"field": "source_evidence.teacher_evidence",
                "matches": [{"start": i, "text": evidence[i:j]} for i, j in spans]}


def review_field_conflicts(schema, submission):
    """Report the failing slots, never echo the submitted values or reinterpret their meaning."""
    return field_conflicts(Draft202012Validator(schema), submission)


def field_conflicts(validator, submission):
    """Use the exact schema offered to this turn, including the draft's current IDs."""
    conflicts = []
    for error in validator.iter_errors(submission):
        issue = {"path": error.json_path, "rule": error.validator}
        if error.validator in {"additionalProperties", "required"}:
            issue["fields"] = list(error.schema.get("properties", {}))
        elif error.validator == "type":
            issue["expected"] = error.validator_value
        if issue not in conflicts:
            conflicts.append(issue)
    return conflicts


def reading_submission_feedback(payload, submission, fields):
    """Report missing evidence alongside stray annotations, without repairing a verdict."""
    feedback = {"fields_to_correct": fields}
    if (payload.get("reading_check_carry") != 1 or payload.get("reading_review_version") != 2
            or payload.get("watch_subject") or not isinstance(submission, dict)
            or submission.get("action") != "release"):
        return feedback
    # Only here are the required watch and check fields known to have passed
    # the wire schema. Never copy an unknown annotation into the conversation.
    if any(item["rule"] != "additionalProperties" or not re.fullmatch(
            r"\$\.(watch|checks)\[\d+\]", item["path"]) for item in fields):
        return feedback
    document = payload["candidate"]["turns"]
    previous = unchanged_reading_issues(payload)
    watch = [{k: item[k] for k in ("concern", "references", "impact")} for item in submission.get("watch", [])]
    uncovered = unchecked_reading_issues(document, watch, submission["checks"], previous)
    if uncovered:
        feedback["reading_issues"] = uncovered
    return {**feedback, **reading_check_followup(document, previous, uncovered)}


def missing_review_fields(schema, submission, *, reason_only=False):
    """One field-only completion is possible after a substantive decision. Never infer scores."""
    if not isinstance(submission, dict):
        return None
    missing = set(schema["required"]) - submission.keys()
    allowed = {"reason"} if reason_only else {"correctness", "grounding", "instruction", "safety", "reasoning", "retain", "margins"}
    if not missing or not missing <= allowed:
        return None
    if any(e.validator != "required" or e.path for e in Draft202012Validator(schema).iter_errors(submission)):
        return None
    return {"type": "object", "properties": {k: schema["properties"][k] for k in sorted(missing)},
            "required": sorted(missing), "additionalProperties": False}
