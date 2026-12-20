"""Compare the author's two reading drafts and restore only selected original fragments."""
import re

from .candidate_content import candidate_digest as digest


_FIELDS = {"reasoning": "reasoning_content", "answer": "content"}


def _restore(message, changes):
    restored = message.copy()
    # Offsets all refer to the same finished manuscript, even for adjacent changes.
    limits = {field: len(message[field]) for field in _FIELDS.values()}
    for key, change in sorted(changes.items(), key=lambda item: item[1]["start"], reverse=True):
        field = _FIELDS[change["field"]]
        prefix = "R" if field == "reasoning_content" else "A"
        start, end = change["start"], change["end"]
        original = change["before"]
        if (not re.fullmatch(prefix + r"[1-9]\d*", key) or not original.strip()
                or type(start) is not int or type(end) is not int or not 0 <= start < end <= limits[field]
                or message[field][start:end] != change["after"] or original == change["after"]):
            raise ValueError("reading_draft_change_mismatch")
        restored[field] = restored[field][:start] + original + restored[field][end:]
        limits[field] = start
    return restored


def reading_draft_changes(record, message):
    """Only offer changes that reproduce the archived working draft in both channels."""
    composition = (record.get("native_generation") or {}).get("reading_composition") or {}
    changes = composition.get("draft_changes")
    if not changes:
        return {}
    try:
        if (composition["source_sha256"] != digest(record["qa_contract"]["visible_context"])
                or composition["content_sha256"] != digest([message[field] for field in _FIELDS.values()])):
            return {}
        draft = _restore(message, changes)
        if any(draft[field] != composition["draft"][label] for label, field in _FIELDS.items()):
            return {}
    except (AttributeError, KeyError, TypeError, ValueError):
        return {}
    return changes


def undo_editor_revision(attempt, message, observation):
    """Restore exactly the version before the most recent authenticated local edit."""
    if (observation["raw_response"].get("command") != "rollback"
            or observation["raw_response"]["restore"] != ["previous"]):
        return None
    change = attempt.get("revision", {}).get("passage_edit") or {}
    original = attempt["payload"]["messages"][-1]
    if change.get("after") != digest(message) or change.get("before") != digest(original):
        return None
    return {"reasoning": original["reasoning_content"], "answer": original["content"],
            "passage_edit": {"field": change["field"], "restore": ["previous"],
                             "before": digest(message), "after": digest(original)}}


def restore_reading_draft(record, message, observation):
    """Replay a lead selection against the same manuscript at execution and export."""
    changes = reading_draft_changes(record, message)
    selected = observation["raw_response"]["restore"]
    if (not changes or observation["response_details"].get("draft_changes_sha256") != digest(changes)
            or not selected or not set(selected).issubset(changes)):
        return None
    restored = _restore(message, {key: changes[key] for key in selected})
    field = "reasoning_content" if restored["reasoning_content"] != message["reasoning_content"] else "content"
    return {"reasoning": restored["reasoning_content"], "answer": restored["content"],
            "passage_edit": {"field": field, "restore": selected,
                             "before": digest(message), "after": digest(restored)}}
