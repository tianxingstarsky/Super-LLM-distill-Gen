"""Decode one complete text review without supplying any decision or evidence."""
import json
import math
import re

from jsonschema import Draft202012Validator
from pydantic_core import from_json

from lib.domain.workflow_quality import canonical


_PROSE = re.compile(r'"(?:test|reason|guidance)"\s*:\s*"(?:[^"\\\r\n]|\\.)*\Z')
_QUOTATION = re.compile(r'"([^"\\\r\n{}\[\]:,]+)"')
_MAX_QUOTE_PAIRS = 8


def decode_review_json(text: str) -> dict:
    """Escape only paired quotation marks at a decoder-confirmed prose error.

    Never complete a truncated object, choose between conflicting keys, or
    consume a field separator as part of a quotation. The ordinary review
    validators still own the resulting object.
    """
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise json.JSONDecodeError("Duplicate review field", text, 0)
        return result

    def finite(token):
        value = float(token)
        if not math.isfinite(value):
            raise json.JSONDecodeError("Non-finite review number", text, 0)
        return value

    # Accept one envelope, never select a decision out of prose or multiple blocks.
    fenced = re.fullmatch(r"```(?:json)?[ \t]*\r?\n(.*?)\r?\n[ \t]*```", text.strip(), re.I | re.S)
    if fenced:
        text = fenced[1]
    decoder = json.JSONDecoder(object_pairs_hook=unique, parse_float=finite, parse_constant=finite)
    for attempt in range(_MAX_QUOTE_PAIRS + 1):
        try:
            value = decoder.decode(text)
        except json.JSONDecodeError as error:
            if attempt == _MAX_QUOTE_PAIRS or error.msg != "Expecting ',' delimiter":
                raise
            start = len(text[:error.pos].rstrip()) - 1
            quote = _QUOTATION.match(text, start)
            if (not quote or not quote[1].strip() or not _PROSE.search(text, 0, start)
                    or text[quote.end():].lstrip().startswith((":", ",", "}", "]"))):
                raise
            text = text[:start] + r'\"' + quote[1] + r'\"' + text[quote.end():]
            continue
        except (ValueError, RecursionError):
            raise json.JSONDecodeError("Invalid review value", text, 0) from None
        if not isinstance(value, dict):
            raise json.JSONDecodeError("Expected a single review object", text, 0)
        return value


def joint_review_body(text):
    """Separate a prose preface without searching among competing JSON votes."""
    preface, separator, body = text.partition("{")
    if (separator and preface.strip() and re.search(r"\n\s*\n\s*\Z", preface)
            and not any(mark in preface for mark in ("}", "```", "<tool_call", '"keep"', '"ok"'))):
        return separator + body
    return text


def flat_guided_scores(submission):
    """Recognize a complete nested scorecard without inferring any absent vote."""
    if not isinstance(submission, dict) or not isinstance(submission.get("scores"), dict):
        return submission
    from .review_evolution import review_evolution_schema

    scores = submission["scores"]
    scorecard = review_evolution_schema()["properties"]["verdict"]["properties"]["scores"]
    if (set(scores) != set(scorecard["required"])
            or any(type(value) is not int for value in scores.values())
            or not Draft202012Validator(scorecard).is_valid(scores)):
        return submission
    # Repeated scores must agree exactly. An empty input-only list carries no claims.
    if any(canonical(submission[k]) != canonical(scores[k]) for k in scores.keys() & submission.keys()):
        raise ValueError("conflicting_review_scores")
    result = {k: v for k, v in submission.items() if k != "scores"}
    if result.get("recheck_answer_refs") == []:
        del result["recheck_answer_refs"]
    return {**result, **scores}


def bind_rejected_turn(submission, turns):
    """Recover a missing address only when a verbatim rejection identifies one turn."""
    if (not isinstance(submission, dict) or submission.get("keep") is not False
            or "turn" in submission or not isinstance(submission.get("defect"), str)):
        return submission
    quote = submission["defect"]
    if not quote.strip():
        return submission
    matches = [i for i, turn in enumerate(turns, 1)
               if any(quote in "".join(turn.get(k, {}).values()) for k in ("answer", "reasoning"))]
    return {**submission, "turn": matches[0]} if len(matches) == 1 else submission


def resubmission_conflict(schema, original, previous_text, replacement):
    """An incomplete response can veto a changed vote, never supply evidence."""
    partial = original is None
    if partial and previous_text:
        if "answer_check" in schema["properties"]:
            previous_text = joint_review_body(previous_text)
        try:
            original = from_json(previous_text, allow_partial=True)
        except ValueError:
            return None
    if not isinstance(original, dict):
        return None
    for name, value in original.items():
        field = schema["properties"].get(name)
        if not field:
            continue
        if (not partial or name == "action" or type(value) in (bool, int)) and Draft202012Validator(field).is_valid(value):
            if name not in replacement or canonical(replacement[name]) != canonical(value):
                return name
        elif name == "answer_check" and isinstance(value, dict):
            # The incomplete first response may already contain a veto. A
            # format-only retry cannot replace or drop that decision.
            other = replacement.get(name)
            if not isinstance(other, dict) or resubmission_conflict(field, value, "", other):
                return name
        elif name == "checks" and isinstance(value, dict) and field.get("type") == "object":
            # A repaired envelope can fill missing sections but cannot move a
            # negative finding to a different claim or change its judgement.
            slots = replacement.get(name)
            if not isinstance(slots, dict):
                return name
            for ref, checks in value.items():
                if ref not in field["properties"] or not isinstance(checks, list):
                    continue
                revised = slots.get(ref)
                if not isinstance(revised, list):
                    return name
                for index, check in enumerate(checks):
                    if isinstance(check, dict) and "finding" in check:
                        if (index >= len(revised) or not isinstance(revised[index], dict)
                                or any(revised[index].get(k) != check[k] for k in ("quote", "finding") if k in check)):
                            return name
        elif name == "checks" and isinstance(value, list):
            # A missing test or quote must not let a failed delivery turn pass.
            for index, check in enumerate(value):
                if not isinstance(check, dict):
                    continue
                decision = "finding" if "finding" in check and "ok" not in check else "ok"
                if ((type(check.get("ok")) is bool or decision == "finding")
                        and (not isinstance(replacement.get("checks"), list)
                             or index >= len(replacement["checks"])
                             or not isinstance(replacement["checks"][index], dict)
                             or replacement["checks"][index].get(decision) != check[decision]
                             or type(replacement["checks"][index].get(decision)) is not type(check[decision]))):
                    return name
    return None
