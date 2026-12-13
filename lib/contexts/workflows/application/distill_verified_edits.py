"""Derive a separate snapshot exercise, never an amended execution history."""
from copy import deepcopy
import json

from ..domain.agent_edit_replay import replay_agent_edits
from ..domain.agent_trajectory_optimization import recorded_agent_issue
from ..domain.dialogue import dialogue_digest


def _edit_tool():
    return {"type": "function", "function": {
        "name": "edit_snapshot",
        "description": "Replace one unique literal in the supplied in-memory file. Return the changed text.",
        "parameters": {"type": "object", "additionalProperties": False,
                       "properties": {k: {"type": "string"} for k in ("filePath", "oldString", "newString")},
                       "required": ["filePath", "oldString", "newString"]}}}


def _snapshot_dialogue(plan, lesson):
    """Run only the reduced literals from a fresh copy. No original tool is available."""
    state = {f["path"]: f["before"] for f in plan["files"]}
    messages = [
        {"role": "system", "content": "Only the supplied file snapshots are editable. No shell or repository is available."},
        {"role": "user", "content": lesson["task"] + "\n\n" + json.dumps(state, ensure_ascii=False)},
    ]
    for step, patch in enumerate(plan["compact_edits"], 1):
        path, old, new = (patch[key] for key in ("filePath", "oldString", "newString"))
        previous = state[path]
        start = previous.find(old)
        if not old.strip() or start < 0 or previous.find(old, start + 1) >= 0:
            raise ValueError("agent_replay_target_not_unique")
        identifier = f"snapshot_{step}"
        action = {"role": "assistant", "content": "", "tool_calls": [
            {"id": identifier, "type": "function", "function": {
                "name": "edit_snapshot", "arguments": json.dumps(patch, ensure_ascii=False)}}]}
        if step == 1:
            action["reasoning_content"] = lesson["prevention"]
        state[path] = previous[:start] + new + previous[start + len(old):]
        observed = state[path][start:start + len(new)]
        messages.extend([action, {"role": "tool", "tool_call_id": identifier,
                                  "content": json.dumps({"filePath": path, "offset": start,
                                                         "replacement": observed}, ensure_ascii=False)}])
    if any(state[f["path"]] != f["after"] for f in plan["files"]):
        raise ValueError("agent_replay_final_state_mismatch")
    messages.append({"role": "assistant", "content": lesson["answer"]})
    sample = {"messages": messages, "tools": [_edit_tool()]}
    if issue := recorded_agent_issue(sample):
        raise ValueError(issue)
    return sample


def distill_verified_edits(unit, *, lesson=None):
    """A trusted host supplies independently checked behavior and scoped teaching text.

    Imported observations alone cannot authorize a positive example. The input
    transcript, proposed edits and rejected evidence stay outside the example.
    """
    plan = replay_agent_edits(unit)
    record = {"version": 1, "status": "needs_attention", "plan": plan, "sample": None,
              "scope": "isolated_file_edits", "reason": plan["reason"] or "behavior_evidence_required"}
    if unit.get("status") not in (None, "ready"):
        return {**record, "reason": "agent_source_not_ready"}
    if plan["status"] != "matched":
        return record
    target = {f["path"]: f["after"] for f in plan["files"]}
    binding = dialogue_digest([plan["source_digest"], target, plan["compact_edits"]])
    record["binding"] = binding
    if lesson is None:
        return record
    if not isinstance(lesson, dict) or lesson.get("binding") != binding:
        return {**record, "reason": "agent_edit_evidence_mismatch"}
    record["lesson"] = deepcopy(lesson)
    checks = lesson.get("checks")
    if (lesson.get("scope") != record["scope"] or lesson.get("verdict") != "verified"
            or not isinstance(checks, list) or not checks):
        return record
    for check in checks:
        if (not isinstance(check, dict) or not isinstance(check.get("case"), str) or not check["case"].strip()
                or check.get("expected") is None or check.get("observed") is None
                or dialogue_digest(check["expected"]) != dialogue_digest(check["observed"])):
            return {**record, "reason": "agent_edit_check_failed"}
    if not all(isinstance(lesson.get(k), str) and lesson[k].strip() for k in ("task", "prevention", "answer")):
        return {**record, "reason": "agent_edit_lesson_incomplete"}
    sample = _snapshot_dialogue(plan, lesson)
    return {**record, "status": "verified_edit_example", "reason": "", "sample": sample,
            "reasoning_origin": "derived_prevention", "sample_sha256": dialogue_digest(sample)}
