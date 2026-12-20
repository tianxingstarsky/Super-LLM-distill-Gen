"""Locate exact excerpts in a reader's question and the manuscript under review."""
import re


def locate_reader_quote(user_lines: dict[str, str], quote: str) -> dict:
    """Return a unique, contiguous source slice with half-open Unicode offsets."""
    return _locate(user_lines, quote, "U")


def trace_claims(turn, claims, citations):
    """Link what was actually said to the premises cited, without endorsing an inference."""
    references = {ref: [ref] for ref in turn["user"]}
    for citation in citations:
        refs = [ref for hit in citation["locations"] for ref in hit["reader"].get("refs", ())]
        references[f'S{citation["statement"]}'] = list(dict.fromkeys(refs))
    notes = []
    for i, claim in enumerate(claims, 1):
        spans, ambiguous = [], []
        for section, role in (("reasoning", "R"), ("answer", "A")):
            hit = _locate(turn[section], claim["quote"], role)
            if hit["ok"]:
                spans.append(hit)
            elif hit["issue"] == "ambiguous_quote":
                ambiguous.append(role)
        notes.append({"claim": i, "locations": spans,
                      **({"ambiguous_sections": ambiguous} if ambiguous else {}),
                      "premises": {ref: references.get(ref) for ref in claim["sources"]}})
    return notes


def _locate(lines, quote, role):
    if not isinstance(quote, str) or not quote.strip():
        return {"ok": False, "issue": "empty_quote"}

    # Serialized fragment keys may put U1.10 before U1.2. Never bridge a missing fragment.
    if not lines or any(not re.fullmatch(role + r"[1-9]\d*\.[1-9]\d*", ref) for ref in lines):
        return {"ok": False, "issue": "invalid_user_lines"}
    refs = sorted(lines, key=lambda ref: int(ref.partition(".")[2]))
    turn, _, first = refs[0].partition(".")
    if any(ref != f"{turn}.{i}" for i, ref in enumerate(refs, int(first))):
        return {"ok": False, "issue": "invalid_user_lines"}

    source = "".join(lines[ref] for ref in refs)
    pattern = re.compile(r"\s+".join(map(re.escape, quote.split())))
    match = pattern.search(source)
    if not match:
        return {"ok": False, "issue": "quote_not_found"}
    start, end = match.span()
    if pattern.search(source, start + 1):
        return {"ok": False, "issue": "ambiguous_quote"}
    covered, offset = [], 0
    for ref in refs:
        stop = offset + len(lines[ref])
        if offset < end and stop > start:
            covered.append(ref)
        offset = stop
    return {"ok": True, "refs": covered, "quote": source[start:end], "start": start, "end": end}
