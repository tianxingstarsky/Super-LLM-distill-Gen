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


def resubmission_conflict(schema, original, previous_text, replacement):
    """An incomplete response can veto a changed vote, never supply evidence."""
    partial = original is None
    if partial and previous_text:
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
        elif name == "checks" and isinstance(value, list):
            # A missing test or quote must not let a failed delivery turn pass.
            for index, check in enumerate(value):
                if (isinstance(check, dict) and type(check.get("ok")) is bool
                        and (index >= len(replacement["checks"])
                             or replacement["checks"][index].get("ok") is not check["ok"])):
                    return name
    return None
