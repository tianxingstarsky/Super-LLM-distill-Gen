"""Reconstruct recorded OpenCode edits on isolated, LF-joined visible lines.

A match proves only text equivalence on the observed files. The transcript
cannot establish the original bytes, trailing newline, or program behavior.
Tool arguments, paths and source text are inert throughout.
"""
from __future__ import annotations

import json
import re
from difflib import SequenceMatcher

from .agent_trajectory_optimization import recorded_action_pairs, recorded_agent_issue
from .dialogue import dialogue_digest


class _Unresolved(Exception):
    def __init__(self, reason, pair, *, status="unverified"):
        self.reason, self.pair, self.status = reason, pair, status


def _read_window(pair, arguments, content):
    """Bind each visible line to the file and range requested by this call."""
    path = arguments["filePath"]
    rows = (content or "").split("\n")
    if (len(rows) < 7 or rows[:3] != [f"<path>{path}</path>", "<type>file</type>", "<content>"]
            or rows[-3] or rows[-1] != "</content>"):
        raise _Unresolved("unrecognized_read", pair)
    offset, limit = arguments.get("offset", 1), arguments.get("limit", len(rows))
    if type(offset) is not int or offset < 1 or type(limit) is not int or limit < len(rows) - 6:
        raise _Unresolved("invalid_read_range", pair)
    lines = []
    for number, row in enumerate(rows[3:-3], offset):
        prefix = f"{number}: "
        if not row.startswith(prefix):
            raise _Unresolved("noncontiguous_read", pair)
        lines.append(row[len(prefix):])
    last = offset + len(lines) - 1
    if rows[-2] == f"(End of file - total {last} lines)":
        return offset, last, lines
    page = re.fullmatch(
        rf"\(Showing lines {offset}-{last} of (\d{{1,10}})\. Use offset={last + 1} to continue\.\)", rows[-2])
    if not page or int(page[1]) <= last:
        raise _Unresolved("unverified_read_extent", pair)
    return offset, int(page[1]), lines


def _unique_offset(text, old):
    start = text.find(old)
    return start if start >= 0 and text.find(old, start + 1) == -1 else None


def _compact_edits(path, before, after):
    """Only extend a changed hunk into adjacent unchanged lines for unique targeting."""
    left, right = before.split("\n"), after.split("\n")
    blocks = SequenceMatcher(None, left, right, autojunk=False).get_opcodes()
    state, patches = before, []
    for index, (kind, a, b, c, d) in enumerate(blocks):
        if kind == "equal":
            continue
        leading = a - blocks[index - 1][1] if index else 0
        trailing = blocks[index + 1][2] - b if index + 1 < len(blocks) else 0
        for radius in range(max(leading, trailing) + 1):
            pre, post = min(leading, radius), min(trailing, radius)
            old = "\n".join(left[a - pre:b + post])
            new = "\n".join(right[c - pre:d + post])
            if not old.strip() or (not radius and kind == "delete") or _unique_offset(state, old) is None:
                continue
            patches.append({"filePath": path, "oldString": old, "newString": new})
            state = state.replace(old, new, 1)
            break
        else:
            return []
    return patches if state == after else []


def _apply_recorded_edit(pair, arguments, content, text, spans):
    """Record which earlier inserted regions were actually touched by a later edit."""
    old, new = arguments.get("oldString"), arguments.get("newString")
    if content != "Edit applied successfully.":
        raise _Unresolved("edit_receipt_not_confirmed", pair)
    if (not isinstance(old, str) or not old.strip() or not isinstance(new, str)
            or old == new or arguments.get("replaceAll", False) is not False):
        raise _Unresolved("unsupported_edit", pair)
    start = _unique_offset(text, old)
    if start is None:
        raise _Unresolved("missing_or_ambiguous_target", pair)
    end, delta = start + len(old), len(new) - len(old)
    revised, surviving = [], []
    for lo, hi, identifier in spans:
        if lo < end and hi > start and identifier not in revised:
            revised.append(identifier)
        if lo < start:
            surviving.append((lo, min(start, hi), identifier))
        if hi > end:
            surviving.append((max(lo, end) + delta, hi + delta, identifier))
    if new:
        surviving.append((start, start + len(new), pair["tool_call_id"]))
    spans[:] = surviving
    change = {**pair, "oldString": old, "newString": new, "revises": revised}
    return text[:start] + new + text[end:], change


def _reconstruct_file(path, events, history):
    before = last_read = first_read = None
    edits, reads, spans = [], [], []
    state = ""
    for index, (pair, arguments) in enumerate(events):
        content = history[pair["observation"]].get("content")
        if pair["name"] == "edit":
            if first_read is None:
                raise _Unresolved("missing_full_preimage", pair)
            if any(neighbor["action"] == pair["action"] for neighbor, _ in events[index - 1:index + 2]
                   if neighbor != pair):
                raise _Unresolved("concurrent_same_file_edit", pair)
            state, change = _apply_recorded_edit(pair, arguments, content, state, spans)
            edits.append(change)
            last_read = None
        elif pair["name"] == "read":
            offset, total, lines = _read_window(pair, arguments, content)
            full = len(lines) == total
            if first_read is None:
                if not full:
                    raise _Unresolved("missing_full_preimage", pair)
                first_read, before = pair, "\n".join(lines)
                state = before
            expected = state.split("\n")
            if len(expected) != total or expected[offset - 1:offset - 1 + len(lines)] != lines:
                raise _Unresolved("readback_mismatch", pair, status="mismatch")
            reads.append({**pair, "lines": [offset, offset + len(lines) - 1]})
            if full and edits:
                last_read = pair
        else:
            raise _Unresolved("unsupported_same_file_action", pair)
    if last_read is None:
        raise _Unresolved("missing_full_readback", edits[-1])
    if before == state:
        raise _Unresolved("no_net_change", last_read)
    compact = _compact_edits(path, before, state)
    if not compact:
        raise _Unresolved("no_unique_compact_edit", last_read)
    return {"path": path, "before": before, "after": state, "first_read": first_read,
            "last_read": last_read, "reads": reads, "edits": edits}, compact


def _lesson(file):
    """A changed draft is evidence of revision, not proof the draft was wrong."""
    edits = file["edits"]
    if any(edit["revises"] for edit in edits):
        kind = "revision"
        risk = "早期写入的片段后来被改动，照搬首稿会保留已被取代的内容。"
        remedy = "追踪被覆盖的位置，从原文件直接落到最终读回内容，同时保留前稿中未被替换的部分。"
    elif len(edits) > 1:
        kind = "multiple_regions"
        risk = "只采用最后一次修改会遗漏另一个位置的改动。"
        remedy = "把各处改动对齐到同一份原文件，分别修改独立目标，保留其间未改动的行，再逐行比对。"
    else:
        kind = "single_region"
        risk = "工具报告修改成功，仍不能证明功能正确。"
        remedy = "先确认目标唯一且读回一致，再依据任务要求独立核验行为。"
    return {"kind": kind, "path": file["path"], "risk": risk, "remedy": remedy,
            "edit_ids": [edit["tool_call_id"] for edit in edits],
            "readback_id": file["last_read"]["tool_call_id"]}


def replay_agent_edits(unit):
    """Propose text-only patches atomically. Never invoke any recorded tool."""
    report = {"version": 1, "status": "unverified", "reason": "", "files": [],
              "original_edit_count": 0, "compact_edits": [], "lessons": [],
              "tool_execution": "recorded_not_replayed", "semantic_status": "not_assessed"}
    if unit.get("kind", "conversation") != "conversation":
        return {**report, "reason": "recorded_tool_trajectory_required"}
    if issue := recorded_agent_issue(unit):
        return {**report, "reason": issue}
    history = unit["messages"]
    report["source_digest"] = dialogue_digest({"messages": history, "tools": unit.get("tools", [])})
    arguments = {call["id"]: json.loads(call["function"]["arguments"]) for message in history
                 for call in message.get("tool_calls", message.get("toolCalls", []))}
    pairs = recorded_action_pairs(history)
    edits = [pair for pair in pairs if pair["name"] == "edit"]
    report["original_edit_count"] = len(edits)
    if not edits:
        return {**report, "reason": "no_recorded_edit"}
    grouped = {}
    for pair in edits:
        path = arguments[pair["tool_call_id"]].get("filePath")
        if not isinstance(path, str) or not path.strip() or any(c in path for c in "\n\r\0"):
            return {**report, "reason": "invalid_edit_path", "issue_at": pair}
        grouped.setdefault(path, [])
    report["outside_scope"] = []
    for pair in pairs:
        args = arguments[pair["tool_call_id"]]
        path = args.get("filePath")
        if isinstance(path, str) and path in grouped:
            grouped[path].append((pair, args))
        else:
            report["outside_scope"].append(pair)
    files, patches = [], []
    for path, events in grouped.items():
        try:
            file, changes = _reconstruct_file(path, events, history)
        except _Unresolved as issue:
            return {**report, "status": issue.status, "reason": issue.reason,
                    "issue_at": issue.pair, "issue_path": path}
        files.append(file)
        patches.extend(changes)
    return {**report, "status": "matched", "files": files, "compact_edits": patches,
            "lessons": [_lesson(file) for file in files]}
