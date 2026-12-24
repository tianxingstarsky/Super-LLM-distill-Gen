"""Versioned, score-free decisions for the editor of one learner-visible manuscript."""
import json
import re

from jsonschema import Draft202012Validator

from lib.contexts.workflows.contracts import validate_proposed_memory_items
from .reading_attribution import trace_claims
from .review_dialogue import field_conflicts
from .review_evolution import render_review_memory_item
from .revision_issues import linked_selections

ACTIONS = {"admit": "release", "hold": "hold", "edit_passage": "repair",
           "delegate_revision": "repair", "rollback": "restore"}


def reading_protocol(config, target, row):
    """Only document-reading SFT uses the manuscript editor, even in a mixed run."""
    if target == "sft" and (row.get("qa_contract") or {}).get("learning_goal") == "document_reading":
        return config.get("reading_admission_version")


def editor_access(limit, step):
    """At the revision boundary the editor may finish a local change, then only inspect it."""
    if step < limit:
        return "full"
    return "local" if limit and step == limit else "read_only"


def editor_action_allowed(access, command):
    return (command in ("admit", "hold") or access == "full"
            or access == "local" and command in ("edit_passage", "rollback"))


def _tool(name, description, **fields):
    return {"type": "function", "function": {"name": name, "description": description, "strict": True,
            "parameters": {"type": "object", "properties": fields, "required": list(fields),
                           "additionalProperties": False}}}


def editor_tools(checks, restore, *, independent_reading=False, contiguous=False):
    """The editor selects a capability. There is no generic submit or implicit admission."""
    text = {"type": "string"}
    refs = {"type": "array", "items": text}
    location = dict(anchor={"type": "string", "description": "依据的 U 编号或原文"},
                    defect={"type": "string", "description": "要改的 R/A 编号，或稿中唯一逐字片段"},
                    retain={"type": "string", "description": "保护不动的另一句 R/A 编号或逐字片段"})
    edit = "直接替换稿中一处并查看更新稿。用编号定位时给出整句替换文字。"
    delegate = "请原作者修正相关论证或多处文字。also_repair 指向其他需要一并改的 R/A 编号。"
    if independent_reading:
        edit = "只改一处时直接给出替换文字。用编号时写出完整的替换句。若推导和答复需要一起改，用 delegate_revision。"
        delegate = ("请原作者局部修订。若同一问题影响推导 R 和答复 A，用 defect 选一处，"
                    "在 also_repair 里列出同轮其余要改的 R/A 编号，一次委托。用 retain 保护改动之外的正确原话。"
                    "每栏都要留有原文。改动整组生效或撤回，收到返稿后复核两栏。")
    if contiguous:
        edit = ("直接替换同一栏的一处连续原文。defect 可填单个编号、连续范围（如 R1.2-R1.4，含首尾）"
                "或唯一的逐字片段。替换文字只覆盖选区，保留外侧上下文和 retain。")
    actions = [
        _tool("admit", "确认当前版本可以入库。指定等级，说明依据和已排除的疑点。",
              grade={"type": "string", "enum": ["S", "A", "B"]}, reason=text, checks=checks),
        _tool("edit_passage", edit, **location, replacement=text, reason=text),
        _tool("delegate_revision", delegate, **location, also_repair=refs, reason=text),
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


class InvalidEditorArguments(ValueError):
    def __init__(self, conflicts):
        super().__init__("invalid_editor_arguments")
        self.conflicts = conflicts


def validated_command(name, arguments, turns, lessons, schemas, *, retained_group=False, contiguous=False):
    """Normalize joint citations, never infer a missing source or broaden a write target."""
    fields = arguments
    if name == "admit" and isinstance(arguments, dict) and "checks" in arguments:
        checks, groups = reading_premises(arguments["checks"], turns)
        if groups:
            fields = {**arguments, "checks": checks}
    if conflicts := field_conflicts(schemas[name], fields):
        raise InvalidEditorArguments(conflicts)
    return decision_command(name, fields, turns, lessons, original=arguments,
                            retained_group=retained_group, contiguous=contiguous)


def _retained_group(value, parts, writable):
    """Some chat providers encode several read-only IDs inside the string field."""
    try:
        refs = json.loads(value)
    except ValueError:
        return None
    if not isinstance(refs, list) or not refs:
        return None
    if any(not isinstance(key, str) or not parts.get(key, "").strip() for key in refs):
        raise ValueError("unknown_retain_quote")
    if any(key in writable for key in refs):
        raise ValueError("overlapping_related_sentence")
    return {key: parts[key].strip() for key in refs}


def _direct_passage(turn, value, retain):
    """Resolve exactly one span on this draft, preserving whitespace between fragments."""
    span = re.fullmatch(r"@?([RA]\d+\.\d+)(?:\s*[-–]\s*@?([RA]\d+\.\d+))?", value)
    if span:
        first, last = span.groups()
        parts = turn["reasoning" if first.startswith("R") else "answer"]
        if first not in parts or (last and last not in parts):
            raise ValueError("invalid_edit_range")
        left, right = (int(ref.split(".")[1]) for ref in (first, last or first))
        if last and not left < right <= len(parts):
            raise ValueError("invalid_edit_range")
        refs = [f"{first[0]}{turn['turn']}.{i}" for i in range(left, right + 1)]
        if not all(ref in parts for ref in refs):
            raise ValueError("invalid_edit_range")
        excerpt = "".join(parts[ref] for ref in refs)
        text = excerpt.strip()
        start = sum(len(part) for key, part in parts.items() if int(key.split(".")[1]) < left)
        start += len(excerpt) - len(excerpt.lstrip())
    else:
        claim, = trace_claims(turn, [{"quote": value, "sources": []}], [])
        if not claim["locations"] and not claim.get("ambiguous_sections"):
            raise ValueError("unknown_defect_quote")
        if claim.get("ambiguous_sections") or len(claim["locations"]) != 1:
            raise ValueError("passage_selection_ambiguous")
        location = claim["locations"][0]
        if location["quote"] != value:
            raise ValueError("unknown_defect_quote")
        refs, text, start = location["refs"], value, location["start"]
        parts = turn["reasoning" if refs[0].startswith("R") else "answer"]
    ordered = sorted(parts, key=lambda key: int(key.split(".")[1]))
    body = "".join(parts[key] for key in ordered)
    if not text or not body.startswith(text, start) or (len(refs) > 1 and body.find(text) != body.rfind(text)):
        raise ValueError("passage_selection_ambiguous")
    if body.strip() == text.strip():
        raise ValueError("knowledge_reasoning_editor_full_rewrite_forbidden")
    protected_ref = retain.removeprefix("@")
    if protected_ref in refs:
        raise ValueError("passage_retained_text_changed")
    if protected_ref not in turn["reasoning"] and protected_ref not in turn["answer"]:
        protected = body.find(retain, max(0, start - len(retain) + 1))
        if 0 <= protected < start + len(text):
            raise ValueError("passage_retained_text_changed")
    return refs, text


def decision_command(name, fields, turns, lessons, *, original, retained_group=False, contiguous=False):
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
        edited = []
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
            if contiguous and name == "edit_passage" and key == "defect":
                edited, value = _direct_passage(current, value, fields["retain"])
                selection[key] = edited[0]
            elif ref in parts:
                selection[key] = ref
                value = parts[ref].strip()
            else:
                hits = [k for k, part in parts.items() if value in part]
                if (retained_group and not hits and key == "retain" and name == "delegate_revision"
                        and "defect" in selection and correction["also_repair"] and value.lstrip().startswith("[")):
                    group = _retained_group(value, parts, [selection["defect"], *correction["also_repair"]])
                    if group:
                        # A linked assignment can write only the explicitly named sentences.
                        # Keep the primary protection for older author ports and bind the entire set.
                        correction["protected"] = group
                        selection[key] = next(iter(group))
                        correction[key] = group[selection[key]]
                        continue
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
        affected = edited or [selection.get("defect"), *correction["also_repair"]]
        item["watch"] = [{"impact": "material", "references": [ref], "concern": fields["reason"]}
                         for ref in affected if ref]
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


def pending_review_calls(messages):
    """Only learn may already have receipts beside a pending editor decision."""
    end = len(messages)
    while end and messages[end - 1].get("role") == "tool":
        end -= 1
    if not end:
        return []
    assistant = messages[end - 1]
    calls = assistant.get("tool_calls") or []
    if end == len(messages):
        return calls
    receipts = [message.get("tool_call_id") for message in messages[end:]]
    lessons = [call.get("id") for call in calls if call["function"]["name"] == "learn"]
    if (assistant.get("role") != "assistant" or not all(receipts) or receipts != lessons
            or len({call.get("id") for call in calls}) != len(calls)):
        return []
    return [call for call in calls if call["function"]["name"] != "learn"]


def matches_editor_call(raw, details, turns, checks, restore):
    """Replay the actual final call on this version rather than trusting a derived grade."""
    request = details["leader_request"]
    if request["role"] != "user" or json.loads(request["content"])["candidate"]["turns"] != turns:
        return False
    messages = details["leader_turns"]
    pending = pending_review_calls(messages)
    if len(pending) != 1 or not pending[0].get("id"):
        return False
    call, = pending
    name = call["function"]["name"]
    fields = json.loads(call["function"]["arguments"])
    contiguous = details.get("fragment_version") == 2
    actions, _ = editor_tools(checks, restore, contiguous=contiguous)
    schemas = {tool["function"]["name"]: Draft202012Validator(tool["function"]["parameters"]) for tool in actions}
    return raw == validated_command(name, fields, turns, _proposed_lessons(messages), schemas,
                                    retained_group=details.get("reading_retained_group") == 1,
                                    contiguous=contiguous)
