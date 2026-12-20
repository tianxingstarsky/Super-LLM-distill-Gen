"""Versioned, score-free decisions for the editor of one learner-visible manuscript."""
import json
import re

from jsonschema import Draft202012Validator

from lib.contexts.workflows.contracts import validate_proposed_memory_items
from .review_evolution import render_review_memory_item
from .revision_issues import linked_selections

ACTIONS = {"admit": "release", "hold": "hold", "edit_passage": "repair",
           "delegate_revision": "repair", "rollback": "restore"}


def _tool(name, description, **fields):
    return {"type": "function", "function": {"name": name, "description": description, "strict": True,
            "parameters": {"type": "object", "properties": fields, "required": list(fields),
                           "additionalProperties": False}}}


def editor_tools(checks, restore):
    """The editor selects a capability. There is no generic submit or implicit admission."""
    text = {"type": "string"}
    refs = {"type": "array", "items": text}
    location = dict(anchor={"type": "string", "description": "依据的 U 编号或原文"},
                    defect={"type": "string", "description": "要改的 R/A 编号，或稿中唯一逐字片段"},
                    retain={"type": "string", "description": "保护不动的另一句 R/A 编号或逐字片段"})
    actions = [
        _tool("admit", "确认当前版本可以入库。指定等级，说明依据和已排除的疑点。",
              grade={"type": "string", "enum": ["S", "A", "B"]}, reason=text, checks=checks),
        _tool("edit_passage", "直接替换稿中一处并查看更新稿。用编号定位时给出整句替换文字。",
              **location, replacement=text, reason=text),
        _tool("delegate_revision", "请原作者修正相关论证或多处文字。also_repair 指向其他需要一并改的 R/A 编号。",
              **location, also_repair=refs, reason=text),
        _tool("hold", "暂存当前稿，指出未决问题。", reason=text),
    ]
    if restore:
        actions.append(_tool("rollback", "恢复选中的草稿片段，或用 previous 撤回最近一次编辑。恢复后再看稿。",
                             restore={"type": "array", "items": {"type": "string", "enum": list(restore)}},
                             reason=text))
    observations = [_tool("compare_revision", "对照稿件前后发生变化的内容。"),
                    _tool("learn", "登记一条可跨题复用的经验候选，不改变本题决定。", lesson=text)]
    return actions, observations


def _refs(value):
    return re.split(r"(?:\s*[,、，]\s*|\s+)", value.strip())


def reading_premises(checks, document):
    """Project a joint citation into the single-ID contract, preserving every premise and the joint test."""
    if len(document) != 1 or not isinstance(checks, list):
        return checks, []
    user = document[0]["user"]
    expanded, groups = [], []
    for index, check in enumerate(checks):
        if (not isinstance(check, dict) or not isinstance(check.get("premise"), str)
                or not isinstance(check.get("claim"), str) or check["claim"] not in document[0]["answer"]
                or not isinstance(check.get("inference"), str) or check["inference"] not in document[0]["reasoning"]):
            # Completion refers to the original check indices. Keep all indices stable on a partial submission.
            return checks, []
        premise = check["premise"]
        if premise not in user:
            refs = _refs(premise)
            if (1 < len(refs) <= len(user) and len(set(refs)) == len(refs)
                    and all(user.get(ref, "").strip() for ref in refs)):
                groups.append({"index": index, "premises": refs})
                expanded.extend({**check, "premise": ref} for ref in refs)
                continue
            return checks, []
        expanded.append(check)
    return expanded, groups


def validated_command(name, arguments, turns, lessons, schemas):
    """Normalize joint citations, never infer a missing source or broaden a write target."""
    fields = arguments
    if name == "admit" and isinstance(arguments, dict) and "checks" in arguments:
        checks, groups = reading_premises(arguments["checks"], turns)
        if groups:
            fields = {**arguments, "checks": checks}
    if not schemas[name].is_valid(fields):
        raise ValueError("invalid_editor_arguments")
    return decision_command(name, fields, turns, lessons, original=arguments)


def decision_command(name, fields, turns, lessons, *, original):
    """Preserve the call alongside the exact selections used by the existing revision branch."""
    action = ACTIONS[name]
    if any(isinstance(s, str) and (not s.strip() or "\x00" in s) for s in fields.values()):
        raise ValueError("blank_editor_argument")
    item = {"command": name, "arguments": original, "action": action, "reason": fields["reason"],
            "correction": [], "checks": [], "watch": [], "lessons": lessons}
    if action == "release":
        item["checks"] = fields["checks"]
        # Each cited check in an admission is an explicit resolution of that pair of claims.
        item["watch"] = [{"impact": "resolved", "references": [c["inference"], c["claim"]],
                          "concern": c["test"]} for c in fields["checks"]]
    elif action == "restore":
        keys = fields["restore"]
        if not keys or len(set(keys)) != len(keys):
            raise ValueError("invalid_draft_restore")
        item["restore"] = keys
    elif action == "repair":
        current = turns[-1]
        selection = {}
        correction = {"turn": current["turn"], "guidance": fields["reason"],
                      "also_repair": fields.get("also_repair", []), "replacement": fields.get("replacement", "")}
        for key in ("anchor", "defect", "retain"):
            parts = current["user"] if key == "anchor" else {**current["reasoning"], **current["answer"]}
            value = fields[key]
            ref = value.removeprefix("@")
            if key == "anchor" and ref not in parts:
                refs = _refs(ref)
                if len(refs) > 1 and all(parts.get(k, "").strip() for k in refs):
                    ref = refs[0]
                    correction["guidance"] += "\n" + "\n".join(parts[k] for k in refs[1:])
            if ref in parts:
                selection[key] = ref
                value = parts[ref].strip()
            else:
                hits = [k for k, part in parts.items() if value in part]
                if not hits:
                    raise ValueError(f"unknown_{key}_quote")
                if key == "defect" and len(hits) == 1:
                    selection[key] = hits[0]
            correction[key] = value
        # A primary sentence repeated in the additional list is still one write.
        correction["also_repair"] = list(dict.fromkeys(
            ref for ref in correction["also_repair"] if ref != selection.get("defect")))
        linked_selections(turns, correction)
        item.update(correction=[correction], selection=selection)
        item["watch"] = [{"impact": "material", "references": [ref], "concern": fields["reason"]}
                         for ref in [selection.get("defect"), *correction["also_repair"]] if ref]
    return item


def editor_assessment(raw, checks):
    """Translate an explicit action to existing lifecycle signals, without manufacturing ratings."""
    name = raw["command"]
    if ACTIONS[name] != raw["action"]:
        raise ValueError("editor_command_mismatch")
    accepted = name == "admit"
    grade = raw["arguments"].get("grade")
    focus = {"turn": 0, "anchor": "", "retain": "", "defect": ""}
    if raw["correction"]:
        correction, = raw["correction"]
        focus = {key: correction[key] for key in focus}
    items = [render_review_memory_item(
        {"title": "阅读稿核对", "description": "主编在审稿时提出的可迁移经验", "content": lesson,
         "context_types": ["common"]}, i) for i, lesson in enumerate(raw["lessons"], 1)]
    return {"action": raw["action"], "verdict": {"keep": accepted, "editor_command": name,
            "grade": grade, "reason": raw["reason"]}, "focus": focus, "checks": checks,
            "task_notes": [entry["guidance"] for entry in raw["correction"]],
            "memory_proposal": {"status": "proposed" if items else "no_update",
                                "memory_items": validate_proposed_memory_items(items)}}


def _proposed_lessons(messages):
    """Only successful learn receipts from this exchange can produce experience."""
    proposed = []
    pending = {}
    for message in messages:
        for call in message.get("tool_calls", ()):
            if call["function"]["name"] == "learn":
                pending[call["id"]] = call["function"]["arguments"]
        if message["role"] == "tool" and message["tool_call_id"] in pending:
            arguments = pending.pop(message["tool_call_id"])
            if json.loads(message["content"]) == {"status": "proposed", "adopted": False}:
                lesson = json.loads(arguments)["lesson"].strip()
                if lesson not in proposed:
                    proposed.append(lesson)
    return proposed


def matches_editor_call(raw, details, turns, checks, restore):
    """Replay the actual final call on this version rather than trusting a derived grade."""
    request = details["leader_request"]
    if request["role"] != "user" or json.loads(request["content"])["candidate"]["turns"] != turns:
        return False
    messages = details["leader_turns"]
    call, = messages[-1]["tool_calls"]
    name = call["function"]["name"]
    fields = json.loads(call["function"]["arguments"])
    actions, _ = editor_tools(checks, restore)
    schemas = {tool["function"]["name"]: Draft202012Validator(tool["function"]["parameters"]) for tool in actions}
    return raw == validated_command(name, fields, turns, _proposed_lessons(messages), schemas)
