"""Resolve explicit sentence references and typography against a numbered document."""

import re

from .guided_review import _unique_draft_quote


_BOLD = re.compile(r"(?<!\*)\*\*([^\s*](?:[^\n*]*?[^\s*])?)\*\*(?!\*)")
_ANSWER_REF = re.compile(r"^(A[1-9]\d*\.[1-9]\d*)\s*「([^「」\n]+)」")
_USER_REF = re.compile(r"(U[1-9]\d*\.[1-9]\d*)\s+([^：:；;\n]+)[：:]([^：:；;\n]+)")


def _unformatted_quote(quote, text):
    """Return one original slice when a reviewer copied rendered bold text."""
    # Only paired markup and the separating space after a bold phrase may be
    # absent. Keep all remaining punctuation, numbers, order and paragraph breaks.
    hidden = set()
    for match in _BOLD.finditer(text):
        hidden.update((match.start(), match.start() + 1, match.end() - 2, match.end() - 1))
        if text[match.end():match.end() + 1] == " ":
            hidden.add(match.end())
    if not hidden:
        return None
    offsets = [i for i in range(len(text)) if i not in hidden]
    plain = "".join(text[i] for i in offsets)
    start = plain.find(quote)
    if start < 0 or plain.find(quote, start + 1) >= 0:
        return None
    first, last = offsets[start], offsets[start + len(quote) - 1] + 1
    if first >= 2 and text[first - 2:first] == "**":
        first -= 2
    if text[last:last + 2] == "**":
        last += 2
    return text[first:last]


def _script_variants(excerpt):
    """Offer same-length, reversible Chinese script variants for lookup only."""
    if not re.search(r"[\u3400-\u9fff]", excerpt):
        return
    try:
        from opencc import OpenCC
        simple, traditional = OpenCC("t2s"), OpenCC("s2t")
    except (ImportError, OSError):
        return
    for convert, restore in ((simple, traditional), (traditional, simple)):
        quote = convert.convert(excerpt)
        if quote != excerpt and len(quote) == len(excerpt) and restore.convert(quote) == excerpt:
            yield quote, convert, restore


def _script_quote(defect, answer):
    """A reversible change of Chinese script can identify a whole numbered line."""
    if any(defect in part for part in answer.values()):
        return None
    lines = [part.strip() for part in answer.values()]
    candidates = [quote for quote, convert, _ in _script_variants(defect)
                  if quote in lines and sum(convert.convert(line) == quote for line in lines) == 1]
    if len(candidates) == 1:
        return candidates[0]


def script_evidence_quote(anchor, text):
    """Return only an original evidence line, unique even when script variants collapse."""
    if not text or anchor in text:
        return None
    lines = text.splitlines()
    candidates = []
    for quote, convert, restore in _script_variants(anchor):
        original = next((line for line in lines if line == quote), None)
        if original is None:
            continue
        # Check overlapping occurrences too. Never take offsets from converted text.
        for source, needle in ((text, quote), (convert.convert(text), quote), (restore.convert(text), anchor)):
            start = source.find(needle)
            if start < 0 or source.find(needle, start + 1) >= 0:
                return None
        candidates.append(original)
    if len(candidates) == 1:
        return candidates[0]


def assigned_quote(defect, answer, sections):
    """Bind an erratum to a single original answer span inside its assigned sections."""
    body = "".join(answer.values())
    if match := _ANSWER_REF.match(defect):
        ref, excerpt = match.groups()
        if not any(ref in p["refs"] for p in sections):
            return None
        # A numbered excerpt may flatten nested quotation marks. Validate its
        # words on that exact line before selecting the original numbered text.
        quote = answer[ref].strip()
        plain = quote.replace("「", "").replace("」", "")
        if not any(c.isalnum() for c in excerpt) or plain.count(excerpt) != 1:
            return None
    elif defect and defect in body and body.find(defect, body.index(defect) + 1) >= 0:
        quote = defect
    else:
        quote = (_unique_draft_quote(defect, [body]) or _unformatted_quote(defect, body)
                 or _script_quote(defect, answer))
    if not quote:
        return None
    if body.find(quote, body.index(quote) + 1) >= 0:
        # Only an exact quote on one assigned line can disambiguate copies.
        # The author cannot choose which of several assigned copies to change.
        lines = [answer[ref] for part in sections for ref in part["refs"]]
        if _unique_draft_quote(quote, lines) != quote:
            return None
    return quote if any(quote in part["text"] for part in sections) else None


def numbered_user_quotes(anchor, turns):
    """Verify each labelled value against its own user sentence and return that sentence verbatim."""
    users = {ref: text.strip() for turn in turns for ref, text in turn["user"].items()}
    quotes = {}
    # A slash can enumerate distinct complete sentences in relevance order.
    # Each one must independently identify a single visible user fragment.
    parts = re.split(r"(?<=[。！？])\s*[/／]\s*", anchor)
    if len(parts) > 1:
        for part in parts:
            refs = [ref for ref, text in users.items() if text == part]
            if len(refs) != 1 or refs[0] in quotes or not any(c.isalnum() for c in part):
                return {}
            quotes[refs[0]] = part
        return quotes
    for entry in re.split(r"[；;]", anchor):
        match = _USER_REF.fullmatch(entry.strip())
        if not match:
            return {}
        ref, label, value = (part.strip() for part in match.groups())
        text = users.get(ref, "")
        if (ref in quotes or not label or not value or text.count(label) != 1 or text.count(value) != 1
                or text.index(value) < text.index(label) + len(label)):
            return {}
        quotes[ref] = text
    return quotes
