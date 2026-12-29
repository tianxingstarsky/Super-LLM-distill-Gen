"""Lossless wire recovery for the single document review, before ordinary validation."""
import json
import re

from lib.domain.workflow_quality import text_issue
from .review_dialogue import missing_review_fields
from .review_json import decode_review_receipt, document_margin_sections


_INFERENCE = re.compile(
    r"R([1-9][0-9]*)\.([1-9][0-9]*)(?:-R\1\.([1-9][0-9]*))?(?:[ \t]+([^\W\d_].*))?")
_CLAIM_RANGE = re.compile(r"A([1-9][0-9]*)\.([1-9][0-9]*)-A\1\.([1-9][0-9]*)")
# Two short ranges can otherwise multiply into an arbitrarily large receipt.
_MAX_RANGE_PAIRS = 4096
_DOCUMENT_NOTES = {"search_source", "read_source", "mark_evidence"}
_NOTE_NAME = re.compile(r"\s*<function=([^<>]+)>")


def misplaced_document_lookup(response):
    """Recognize a lost lookup/annotation for resubmission, never for execution."""
    if response.get("assistant") != {}:
        return False
    try:
        incomplete = response["response_details"]["incomplete_response"]
        details = incomplete["details"]
        choice, = details["strict_tool_response"]["choices"]
        message = choice["message"]
        text = details["reasoning_content"]
        if (incomplete["status"] != "incomplete" or details["api_format"] != "chat"
                or choice["finish_reason"] != "stop" or message["role"] != "assistant"
                or message.get("content") or message.get("refusal") or message.get("function_call")
                or not isinstance(text, str) or not text.strip() or message["reasoning_content"] != text):
            return False
        calls = message.get("tool_calls")
        if calls:
            # Strata can stop halfway through serializing a batch. No call in
            # a rejected envelope has been executed, even if one was complete.
            return isinstance(calls, list) and all(
                c["type"] == "function" and c["function"]["name"] in _DOCUMENT_NOTES for c in calls)
    except (AttributeError, KeyError, TypeError, ValueError):
        return False
    _, *blocks = text.split("<tool_call>")
    return bool(blocks) and all((match := _NOTE_NAME.match(block)) and match[1] in _DOCUMENT_NOTES
                                for block in blocks)


def _citation_refs(match, request, turns, channel):
    """Return every cited fragment only for a contiguous, nonempty span in the request turn."""
    turn, first, last = match.group(1, 2, 3)
    if not isinstance(request, str) or not request.startswith(f"U{turn}."):
        return []
    lines = turns.get(turn, {}).get(channel, {})
    prefix = match[0][0] + turn + "."
    # Check endpoints before converting or enumerating a model-supplied range.
    if prefix + first not in lines or prefix + (last or first) not in lines:
        return []
    start, stop = int(first), int(last or first)
    if not 0 <= stop - start < len(lines):
        return []
    refs = [f"{prefix}{i}" for i in range(start, stop + 1)]
    return refs if all(lines.get(ref, "").strip() for ref in refs) else []


def _checks(value, turns):
    if isinstance(value, str):
        try:
            envelope, _ = decode_review_receipt('{"checks":' + value + '}', nested_checks=True)
        except json.JSONDecodeError:
            return value
        if set(envelope) != {"checks"} or not isinstance(envelope["checks"], list):
            return value
        value = envelope["checks"]
    if not isinstance(value, list):
        return value
    by_turn = {str(t["turn"]): t for t in turns}
    result = []
    for check in value:
        if not isinstance(check, dict) or text_issue(check.get("inference")) or text_issue(check.get("claim")):
            result.append(check)
            continue
        request = check.get("request", check.get("premise"))
        inference = _INFERENCE.fullmatch(check["inference"])
        claim = _CLAIM_RANGE.fullmatch(check["claim"])
        # A numeric suffix may name further lines, including abbreviated endpoints.
        if not inference or re.search(r"\d", inference[4] or "") or not (inference[3] or inference[4] or claim):
            result.append(check)
            continue
        steps = _citation_refs(inference, request, by_turn, "reasoning")
        claims = _citation_refs(claim, request, by_turn, "answer") if claim else [check["claim"]]
        if not steps or not claims or (claim and len(result) + len(steps) * len(claims) > _MAX_RANGE_PAIRS):
            result.append(check)
            continue
        # The wire format requires scalar IDs. Keep the same test and premise
        # for every reference in both spans, even when their lengths differ.
        result.extend({**check, "inference": step, "claim": ref} for step in steps for ref in claims)
    return result


def _split_blank_ranges(notes, sections):
    """A blank spanning whole adjacent paragraphs means no edits on either.

    A written finding cannot be assigned this way. Keep partial, overlapping
    and cross-turn ranges unchanged so the ordinary validator rejects them.
    """
    groups = list(sections)
    starts = {refs[0]: i for i, refs in enumerate(sections.values())}
    ends = {refs[-1]: i for i, refs in enumerate(sections.values())}
    result = dict(notes)
    for key, value in notes.items():
        if value != "" or key in sections or not isinstance(key, str):
            continue
        first, _, last = key.partition("-")
        if first not in starts or last not in ends or first.partition(".")[0] != last.partition(".")[0]:
            continue
        covered = groups[starts[first]:ends[last] + 1]
        if len(covered) < 2 or any(group in result for group in covered):
            continue
        refs = [ref for group in covered for ref in sections[group]]
        if any(ref in result for ref in refs):
            continue
        if any(int(b.split(".")[1]) != int(a.split(".")[1]) + 1 for a, b in zip(refs, refs[1:])):
            continue
        del result[key]
        result.update(dict.fromkeys(covered, value))
    return result


def _margins(notes, turns):
    """Collapse complete sets only. Keep partial sentence IDs locked for completion."""
    if not isinstance(notes, dict) or any(not isinstance(note, str) for note in notes.values()):
        return notes, []
    sections = document_margin_sections(turns)
    remaining = _split_blank_ranges(notes, sections)
    grouped, missing = {}, []
    for section, lines in sections.items():
        if section in remaining:
            grouped[section] = remaining.pop(section)
        elif all(ref in remaining for ref in lines):
            entries = [(ref, remaining.pop(ref)) for ref in lines]
            grouped[section] = "\n".join(f"{ref} {note}" for ref, note in entries if note.strip())
        elif any(ref in remaining for ref in lines):
            for ref in lines:
                if ref in remaining:
                    grouped[ref] = remaining.pop(ref)
                else:
                    missing.append(ref)
        else:
            missing.append(section)
    # Unknown IDs and overlapping paragraph/sentence votes must still fail validation.
    return (notes, []) if remaining else (grouped, missing)


def recover_document_submission(raw, turns):
    """Replay one decoded tool receipt without changing the archived arguments."""
    if not isinstance(raw, dict):
        return raw
    result = dict(raw)
    if "checks" in raw:
        result["checks"] = _checks(raw["checks"], turns)
    if isinstance(raw.get("margins"), dict):
        result["margins"], _ = _margins(raw["margins"], turns)
        # Compare the wire values before grouping. An extra note or a changed
        # vote must remain visible to the ordinary submission validator.
        if raw.get("margin") is None or raw["margin"] == raw["margins"]:
            result.pop("margin", None)
    return result


def missing_document_margins(schema, submission, turns):
    """Request only unexamined sections or the uncovered lines of a partial section."""
    if not isinstance(submission, dict) or "margins" not in submission:
        return None
    _, missing = _margins(submission["margins"], turns)
    if not missing:
        return None
    rest = {k: v for k, v in submission.items() if k != "margins"}
    patch = missing_review_fields(schema, rest)
    if not patch or "margins" not in patch["required"]:
        return None
    patch["properties"]["margins"] = {"type": "object", "required": missing,
        "properties": {ref: {"type": "string"} for ref in missing}, "additionalProperties": False}
    return patch


def project_document_margin_completion(submission, patch, turns):
    """Extract missing slots from a complete sentence ballot, leaving both receipts intact.

    A repeated nonempty note may be worded differently. It stays in the original
    patch for audit and can never replace the locked note or cancel an edit.
    """
    if not isinstance(submission, dict) or not isinstance(patch, dict) or set(patch) != {"margins"}:
        return None
    locked, lines = submission.get("margins"), patch["margins"]
    if not isinstance(locked, dict) or not isinstance(lines, dict):
        return None
    assigned = {ref for section in document_margin_sections(turns).values() for ref in section}
    if (lines.keys() != assigned or not locked.keys() < assigned
            or any(not isinstance(note, str) for note in lines.values())
            or any(not isinstance(note, str) or bool(note.strip()) != bool(lines[ref].strip())
                   for ref, note in locked.items())):
        return None
    _, missing = _margins(locked, turns)
    grouped, _ = _margins(lines, turns)
    # A partially examined paragraph needs individual lines. A wholly missing
    # paragraph retains all of its new sentence notes under the assigned range.
    return {"margins": {ref: lines[ref] if ref in lines else grouped[ref] for ref in missing}}
