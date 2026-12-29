"""Atomic changes and readback windows for the two fields of a single assistant turn."""
from copy import deepcopy

from .knowledge_reasoning_editor import replace_local_passages, replace_positioned_passages


_CHANNELS = (("reasoning", "reasoning_content"), ("answer", "content"))


def replace_channels(current, edits, *, allow_omissions=False, spans=None):
    """A numbered patch can supply verified offsets. Plain quotations must be unique."""
    updated = deepcopy(current)
    for field, key in _CHANNELS:
        selected = [(i, edit) for i, edit in enumerate(edits) if edit["field"] == field]
        if not selected:
            continue
        if spans is not None:
            positions = [(spans[i]["start"], spans[i]["end"], edit) for i, edit in selected]
            updated[key] = replace_positioned_passages(current[key], positions)
        else:
            changes = [{"old_text": e["old_text"], "new_text": e["new_text"]} for _, e in selected]
            updated[key], _ = replace_local_passages(current[key], changes, allow_omissions=allow_omissions)
    return updated


def changed_passages(previous, current, edits, *, radius=96, spans=None):
    """Show the actual joins, mapping offsets from the pre-edit text to the updated version."""
    result = {}
    for field, key in _CHANNELS:
        positions = sorted((spans[i]["start"] if spans is not None else previous[key].index(edit["old_text"]), edit)
                           for i, edit in enumerate(edits) if edit["field"] == field)
        if not positions:
            continue
        windows, shift = [], 0
        for offset, edit in positions:
            start = offset + shift
            end = start + len(edit["new_text"])
            shift += len(edit["new_text"]) - len(edit["old_text"])
            left, right = max(0, start - radius), min(len(current[key]), end + radius)
            if windows and left <= windows[-1][1]:
                windows[-1] = windows[-1][0], max(right, windows[-1][1])
            else:
                windows.append((left, right))
        result[field] = [current[key][a:b] for a, b in windows]
    return result
