"""Resolve, apply and replay document edits against one immutable numbered draft."""
from .channel_edits import replace_channels
from .dialogue import dialogue_digest


def numbered_fragments(body, prefix, turn, version):
    """Keep blank-fragment numbering and outer whitespace in the original coordinate system."""
    from lib.contexts.review.contracts import review_fragments

    offset = 0
    for index, part in enumerate(review_fragments(body, version=version), 1):
        if text := part.strip():
            yield f"{prefix}{turn}.{index}", text, offset + len(part) - len(part.lstrip())
        offset += len(part)


def _layout(current, turn, version):
    return {ref: (text, start)
            for prefix, key in (("R", "reasoning_content"), ("A", "content"))
            for ref, text, start in numbered_fragments(current[key], prefix, turn, version)}


def document_draft(current, turn, version):
    return {ref: text for ref, (text, _) in _layout(current, turn, version).items()}


def _document_positions(layout, version, refs, changes):
    """Resolve quoted copies by exact turn, field and sentence ID in the authenticated draft."""
    spans = []
    for ref, change in zip(refs, changes, strict=True):
        field = "reasoning" if ref.startswith("R") else "answer"
        if ref not in layout or field != change["field"] or layout[ref][0] != change["old_text"]:
            raise ValueError("knowledge_reasoning_editor_stale_edit")
        text, start = layout[ref]
        spans.append({"ref": ref, "start": start, "end": start + len(text)})
    return {"version": 1, "fragment_version": version, "spans": spans}


def _apply_changes(current, hint, edits, draft):
    changes = []
    for item in edits:
        ref = item["ref"]
        if ref not in draft:
            raise ValueError("passage_unknown_reference")
        changes.append({"field": "reasoning" if ref.startswith("R") else "answer",
                        "old_text": draft[ref], "new_text": item["new_text"].strip()})
    try:
        return replace_channels(current, changes), changes, None
    except ValueError as error:
        if str(error) != "knowledge_reasoning_editor_ambiguous_edit":
            raise
    # Preserve old receipts for unique quotes. When a quote repeats, bind
    # every replacement to the original draft, including unambiguous ones.
    version = 1 if hint.get("sections") else 2
    layout = _layout(current, hint["turn"], version)
    positions = _document_positions(layout, version, [item["ref"] for item in edits], changes)
    return replace_channels(current, changes, spans=positions["spans"]), changes, positions


def _copies(text, quote):
    """Include overlapping occurrences when deciding whether a quotation is ambiguous."""
    offsets = []
    start = text.find(quote)
    while start >= 0:
        offsets.append(start)
        start = text.find(quote, start + 1)
    return offsets


def _target_changed(before, after, channel, hint, draft, edits):
    target = hint["passage"]
    if not target or target not in before:
        return False
    copies = _copies(before, target)
    if len(copies) == 1:
        return target not in after
    # Only the reviewer's assigned IDs can disambiguate a repeated target.
    # The author's choice of which copy to edit does not confer authority.
    if channel != "content" or not hint.get("sections"):
        return False
    refs = [r for part in hint["sections"] for r in part["refs"]
            if r.startswith("A") for _ in _copies(draft.get(r, ""), target)]
    return (len(refs) == 1 and len(_copies(after, target)) == len(copies) - 1
            and any(item["ref"] == refs[0] and target not in item["new_text"] for item in edits))


def _retain_intact(current, updated, retain, changes, positions):
    if not retain:
        return True
    for field, key in (("reasoning", "reasoning_content"), ("answer", "content")):
        original = current[key]
        copies = _copies(original, retain)
        if len(copies) > len(_copies(updated[key], retain)):
            return False
        if len(copies) < 2:
            continue
        # Moving a protected copy into a different sentence cannot compensate
        # for removing it here. Also preserve quotes spanning sentence edges.
        for i, change in enumerate(changes):
            if change["field"] != field:
                continue
            old, new = change["old_text"], change["new_text"]
            start = positions["spans"][i]["start"] if positions else original.index(old)
            end = start + len(old)
            if len(_copies(old, retain)) > len(_copies(new, retain)):
                return False
            for left in copies:
                right = left + len(retain)
                if left < start < right and not new.startswith(original[start:right]):
                    return False
                if left < end < right and not new.endswith(original[left:end]):
                    return False
    return True


def apply_document_patch(current, hint, patch, channel, draft):
    """Preview and single-submit protocols share the same two-channel validation."""
    if not patch["edits"]:
        return {"issue": "author_deferred", "reason": patch["notes"]}
    updated, changes, positions = _apply_changes(current, hint, patch["edits"], draft)
    if not _target_changed(current[channel], updated[channel], channel, hint, draft, patch["edits"]):
        raise ValueError("passage_target_unchanged")
    if not _retain_intact(current, updated, hint["preserve"], changes, positions):
        raise ValueError("passage_retained_text_changed")
    field = "reasoning_content" if updated["reasoning_content"] != current["reasoning_content"] else "content"
    receipt = {"field": field, "changes": changes, "before": dialogue_digest(current),
               "after": dialogue_digest(updated)}
    if positions:
        receipt["document_positions"] = positions
    if hint.get("sections") and not verify_document_sections(current, updated, hint["turn"], hint["sections"], receipt):
        raise ValueError("document_edit_scope_mismatch")
    return {"reasoning": updated["reasoning_content"], "answer": updated["content"],
            "author_note": patch["notes"], "passage_edit": receipt}


def verify_document_sections(current, updated, turn, sections, receipt):
    """Rebuild the offsets from the original turn before trusting a stored position."""
    layout = _layout(current, turn, 1)
    changes = receipt["changes"]
    spans = None
    try:
        if "document_positions" in receipt:
            positions = receipt["document_positions"]
            refs = [span["ref"] for span in positions["spans"]]
            expected = _document_positions(layout, 1, refs, changes)
            if dialogue_digest(positions) != dialogue_digest(expected):
                return False
            if "preview" in receipt and (receipt["preview"]["refs"] != refs or receipt["preview"]["version"] != 2):
                return False
            # Identical wording outside the assigned range cannot fulfill a
            # section, or count as a modification of two different sections.
            boundaries = [set(section["refs"]) for section in sections]
            if any(ref not in layout or not ref.startswith("A") for group in boundaries for ref in group):
                return False
            modified = {ref for ref in refs if ref.startswith("A")}
            spans = expected["spans"]
        else:
            boundaries = [{layout[ref][0] for ref in section["refs"]} for section in sections]
            modified = {change["old_text"] for change in changes if change["field"] == "answer"}
        restored = replace_channels(current, changes, spans=spans)
    except (AttributeError, KeyError, TypeError, ValueError):
        return False
    if not boundaries or not modified <= set.union(*boundaries) or not all(modified & part for part in boundaries):
        return False
    return (receipt["before"] == dialogue_digest(current) and receipt["after"] == dialogue_digest(restored)
            and all(restored[k] == updated[k] for k in ("content", "reasoning_content")))
