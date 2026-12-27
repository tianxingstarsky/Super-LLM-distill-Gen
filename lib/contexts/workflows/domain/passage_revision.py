"""Limit the author's editing authority to a grounded passage of the current draft."""
from copy import deepcopy
import json
import re

from .authored_submission import strict_tool_schema
from .dialogue import dialogue_digest
from .knowledge_reasoning_editor import omit_local_quotes, read_edit_tool, replace_local_passage
from .teacher_readback import replace_channels


def _passage_schema(allow_expansion):
    fields = {"action": {"type": "string", "enum": ["replace", "defer"]}}
    if allow_expansion:
        fields["expanded_original"] = {"type": "string", "description":
            "只改 target 时留空。相邻文字也依赖同一错误时，逐字复制包含 target 的连续原文，避开 retain。"}
    fields["replacement"] = {"type": "string", "description": "直接嵌入选区的替换文字。暂存时留空。"}
    fields["reason"] = {"type": "string", "description": "暂存的原因。已修正时留空。"}
    return {"type": "object", "properties": fields, "required": ["action", "replacement", "reason"],
            "additionalProperties": False}


def _replacement_keys(related):
    # Only reviewer-assigned sentence IDs reach this point. Avoid dots in parameter names.
    return {"primary": "primary", **{ref: ref.replace(".", "_") for ref in related}}


def passage_tool(*, allow_expansion=False, related=None, flat=False):
    if related:
        keys = _replacement_keys(related)
        if flat:
            fields = {name: {"type": "string", "description": f"{ref} 的替换正文。"}
                      for ref, name in keys.items()}
        else:
            fields = {"replacements": {"type": "object", "properties": {ref: {"type": "string"} for ref in keys}}}
        schema = {"type": "object", "properties": {
            "action": {"type": "string", "enum": ["replace", "defer"]},
            **fields,
            "reason": {"type": "string"}}}
        return {"type": "function", "function": {"name": "revise_reading", "strict": True,
                "description": "一次提交 primary 和相关原句的替换正文，或说明分歧暂存整组。",
                "parameters": strict_tool_schema(schema)}}
    return {"type": "function", "function": {"name": "replace_passage", "strict": True,
        "description": "修正已选定的一处原文，或交回本次委托。",
        "parameters": strict_tool_schema(_passage_schema(allow_expansion))}}


def _selected_channel(current, hint):
    quote, related = hint["passage"], hint.get("related")
    channels = [key for key in ("content", "reasoning_content")
                if key == hint.get("primary_field", key) and quote in current[key]]
    if related:
        # Identical wording in both fields is unambiguous if the reviewer
        # explicitly selected one copy by ID for the second replacement.
        claimed = {"content" if item["field"] == "answer" else "reasoning_content"
                   for item in related.values() if quote in item["text"] or item["text"] in quote}
        channels = [key for key in channels if key not in claimed]
    if not quote.strip() or len(channels) != 1:
        raise ValueError("passage_selection_ambiguous")
    channel, = channels
    body = current[channel]
    if "selected_span" in hint:
        from lib.contexts.review.contracts import review_fragments

        span = hint["selected_span"]
        if (not hint.get("lead_replacement") or related or span["version"] != hint.get("fragment_version", 1)
                or span["before"] != dialogue_digest(current) or channel != hint["primary_field"]
                or span["ref"] == span["retain"]):
            raise ValueError("passage_selection_ambiguous")
        prefix = "R" if channel == "reasoning_content" else "A"
        position = 0
        for index, part in enumerate(review_fragments(body, version=span["version"]), 1):
            if span["ref"] == f"{prefix}{hint['turn']}.{index}" and part.strip() == quote:
                return channel, position + len(part) - len(part.lstrip())
            position += len(part)
        raise ValueError("passage_selection_ambiguous")
    position = body.index(quote)
    if body.find(quote, position + 1) >= 0 or body.strip() == quote.strip():
        raise ValueError("passage_selection_ambiguous")
    return channel, position


def prepare_passage(skill, session, current, hint, *, linked_instruction=None):
    """All earlier decisions stay with the lead. This author sees only its own turn."""
    quote = hint["passage"]
    channel, position = _selected_channel(current, hint)
    body = current[channel]
    selection = {"field": channel, "target": quote, "retain": hint["preserve"],
                 "source": hint["origin"], "anchor": hint["anchor"],
                 "left": body[max(0, position-120):position], "right": body[position+len(quote):][:120]}
    if hint.get("guidance"):
        selection["suggestion"] = hint["guidance"]
    messages = [*deepcopy(session["messages"]), deepcopy(current)]
    if hint.get("related"):
        if not linked_instruction:
            raise ValueError("linked_reading_not_enabled")
        selection["related"] = hint["related"]
        if hint.get("protected"):
            selection["protected"] = hint["protected"]
        messages.append({"role": "system", "content": linked_instruction + "\n" +
                         json.dumps(selection, ensure_ascii=False)})
        return channel, messages
    if skill["version"] == "preserve-correct-work/2":
        messages.append({"role": "system", "content": skill["body"]})
        for example, reply in skill["pairs"]:
            messages.extend([{"role": "user", "content": example},
                             {"role": "assistant", "content": reply, "reasoning_content": ""}])
    messages.append({"role": "system", "content": skill["author"] + "\n" + json.dumps(selection, ensure_ascii=False)})
    return channel, messages


def _document_draft(current, turn, version):
    from lib.contexts.review.contracts import review_fragments

    draft = {}
    for prefix, key in (("R", "reasoning_content"), ("A", "content")):
        for index, part in enumerate(review_fragments(current[key], version=version), 1):
            if part.strip():
                draft[f"{prefix}{turn}.{index}"] = part.strip()
    return draft


def prepare_document_edit(instruction, session, current, hint, *, preview=False):
    """The model edits by reference. The program owns quotes, turn boundaries and whitespace."""
    if hint.get("sections"):
        channel = "content"
        data = {"assigned": hint["sections"], "target": hint["passage"], "retain": hint["preserve"],
                "retain_meaning": hint.get("retain_meaning", ""), "suggestion": hint.get("guidance", [])}
        messages = [*deepcopy(session["messages"]), {}, {"role": "system", "content": instruction +
            "\n每组 assigned 只修正有误的句子。答案只能改组内编号，关联推导可以一并修正。"
            "retain_meaning 是保留原意的提醒。\n" + json.dumps(data, ensure_ascii=False)}]
    else:
        channel, messages = prepare_passage({"version": 1, "author": instruction}, session, current, hint)
    draft = _document_draft(current, hint["turn"], 1 if hint.get("sections") else 2)
    # Present the two editable fields together even if the provider hides prior reasoning.
    messages[-2] = {"role": "assistant", "content": "\n".join(f"{k} {v}" for k, v in draft.items())}
    schema = {"type": "object", "properties": {
        "edits": {"type": "array", "items": {"type": "object", "properties": {
            "ref": {"type": "string"}, "new_text": {"type": "string"}}}},
        "notes": {"type": "string"}}}
    if preview:
        schema["properties"]["reasoning_ref"] = {"type": "string", "description":
            "对照的原推导句号，如 R1.2。没有对应句时留空。"}
    tool = {"type": "function", "function": {"name": "revise_document", "strict": True,
            "description": ("预览基于最初原稿的全部局部替换。edits 为空表示暂存待核。" if preview else
                            "提交本轮指定问题和关联推导的原位替换。notes 仅供核对。"),
            "parameters": strict_tool_schema(schema)}}
    return channel, draft, messages, tool


def apply_document_edit(current, hint, turn, tool, channel, draft):
    """Apply linked author edits atomically. An unrelated change cannot resolve a refusal."""
    details = turn.get("response_details") or {}
    if details.get("incomplete_response") or details.get("finish_reason") not in (None, "stop", "tool_calls"):
        raise ValueError("passage_submission_incomplete")
    patch = read_edit_tool({**turn["assistant"], "content": ""}, "revise_document", tool["function"]["parameters"])
    return apply_document_patch(current, hint, patch, channel, draft)


def apply_document_patch(current, hint, patch, channel, draft):
    """Preview and single-submit protocols share the same two-channel validation."""
    if not patch["edits"]:
        return {"issue": "author_deferred", "reason": patch["notes"]}
    changes = []
    for item in patch["edits"]:
        ref = item["ref"]
        if ref not in draft:
            raise ValueError("passage_unknown_reference")
        changes.append({"field": "reasoning" if ref.startswith("R") else "answer",
                        "old_text": draft[ref], "new_text": item["new_text"].strip()})
    updated = replace_channels(current, changes)
    if hint["passage"] in updated[channel]:
        raise ValueError("passage_target_unchanged")
    retain = hint["preserve"]
    if retain and any(retain in current[k] and retain not in updated[k] for k in ("content", "reasoning_content")):
        raise ValueError("passage_retained_text_changed")
    field = "reasoning_content" if updated["reasoning_content"] != current["reasoning_content"] else "content"
    receipt = {"field": field, "changes": changes, "before": dialogue_digest(current),
               "after": dialogue_digest(updated)}
    if hint.get("sections") and not verify_document_sections(current, updated, hint["turn"], hint["sections"], receipt):
        raise ValueError("document_edit_scope_mismatch")
    return {"reasoning": updated["reasoning_content"], "answer": updated["content"],
            "author_note": patch["notes"], "passage_edit": receipt}


def verify_document_sections(current, updated, turn, sections, receipt):
    draft = _document_draft(current, turn, 1)
    boundaries = [{draft[ref] for ref in section["refs"]} for section in sections]
    modified = {change["old_text"] for change in receipt["changes"] if change["field"] == "answer"}
    if not boundaries or not modified <= set.union(*boundaries) or not all(modified & part for part in boundaries):
        return False
    restored = replace_channels(current, receipt["changes"])
    return (receipt["before"] == dialogue_digest(current) and receipt["after"] == dialogue_digest(restored)
            and all(restored[k] == updated[k] for k in ("content", "reasoning_content")))


def apply_selected_passage(current, hint, channel, original, replacement, *, omit_duplicate=False):
    """Replay one exact edit, including any author-proposed adjoining text."""
    target, retain = hint["passage"], hint["preserve"]
    if "primary_field" in hint and channel != hint["primary_field"]:
        raise ValueError("passage_selection_ambiguous")
    body = current[channel]
    selected_start = None
    if "selected_span" in hint:
        selected, selected_start = _selected_channel(current, hint)
        if (selected != channel or original != target or omit_duplicate
                or replacement != hint["lead_replacement"]):
            raise ValueError("passage_selection_ambiguous")
    if original != target:
        selected, _ = _selected_channel(current, hint)
        start = body.find(original)
        if selected != channel or start < 0 or target not in original:
            raise ValueError("passage_expansion_unbound")
        # A partial overlap also consumes the protected span, even if another copy survives.
        protected = body.find(retain, max(0, start - len(retain) + 1))
        if not retain.strip() or 0 <= protected < start + len(original):
            raise ValueError("passage_retained_text_changed")
    updated = deepcopy(current)
    if omit_duplicate:
        # An empty replacement may remove a second copy and its delimiter, never
        # an expanded passage, the only instance of the text or the whole field.
        if (replacement != "" or original != target or not retain.strip()
                or _selected_channel(current, hint)[0] != channel):
            raise ValueError("passage_omission_unbound")
        before, _, after = body.partition(original)
        text = original.strip()
        copy = retain.strip()
        if text.endswith(copy) and before.rstrip().endswith(copy):
            separator = text.removesuffix(copy)
        elif text.startswith(copy) and after.lstrip().startswith(copy):
            separator = text.removeprefix(copy)
        else:
            raise ValueError("passage_omission_not_duplicate")
        if not re.fullmatch(r"(?:\s*</?[a-zA-Z][\w-]*(?:=[\w-]+)?>)*\s*", separator):
            raise ValueError("passage_omission_not_duplicate")
        updated[channel], receipt = omit_local_quotes(body, [original], final_answer=current["content"])
    else:
        updated[channel], receipt = replace_local_passage(body, original, replacement, selected_start=selected_start)
    if not any(retain in current[k] and retain in updated[k] for k in ("content", "reasoning_content")):
        raise ValueError("passage_retained_text_changed")
    change = receipt["edits"][0]
    if selected_start is not None:
        change.update(start=selected_start, end=selected_start + len(original))
    return updated, change


class LinkedPassageScopeConflict(ValueError):
    """An unapplied group whose assigned sentences need reconsideration."""

    def __init__(self, conflicts):
        self.conflicts = conflicts
        reasons = {"unchanged": "替换与原句相同", "duplicate_retain": "替换会重复紧邻的保留句"}
        super().__init__("整组未写入。" + "".join(f"{c['ref']} 的{reasons[c['code']]}。" for c in conflicts))


def _check_linked_scope(current, hint, selections, replacements, *, require_unchanged=False):
    # The review contract also imports the replay functions in this module.
    from lib.contexts.review.contracts import review_fragments

    retained = hint["preserve"]
    if not retained.strip() or not any(retained in current[key] for key in ("content", "reasoning_content")):
        return
    fields = {"answer": ("A", current["content"]), "reasoning": ("R", current["reasoning_content"])}
    version = hint.get("fragment_version", 1)
    sentences = {key: [part.strip() for part in review_fragments(body, version=version)] for key, (_, body) in fields.items()}
    conflicts = []
    for slot, selection in selections.items():
        prefix, body = fields[selection["field"]]
        old, new = selection["text"], replacements[slot]
        parts = sentences[selection["field"]]
        # Attribute only a unique whole sentence. A repeated substring, a stale
        # reference or a selection crossing a sentence boundary cannot authorize a retry.
        if not new.strip() or old not in parts or body.find(old) != body.rfind(old):
            return
        index = parts.index(old)
        ref = f"{prefix}{hint['turn']}.{index + 1}"
        if slot not in ("primary", ref):
            return
        if new == old:
            conflicts.append({"ref": ref, "code": "unchanged"})
            continue
        replacement = review_fragments(new.strip(), version=version)
        if ((index and parts[index - 1] == retained == replacement[0].strip())
                or (index + 1 < len(parts) and parts[index + 1] == retained == replacement[-1].strip())):
            conflicts.append({"ref": ref, "code": "duplicate_retain"})
    if conflicts and (not require_unchanged or any(item["code"] == "unchanged" for item in conflicts)):
        raise LinkedPassageScopeConflict(conflicts)


def _answer_block(current, hint, selections, replacements):
    """Only a contiguous group of complete, explicitly delegated answer fragments can disappear."""
    from lib.contexts.review.contracts import review_fragments

    body = current["content"]
    parts = review_fragments(body, version=hint.get("fragment_version", 1))
    positions = []
    if not hint.get("related") or not hint["preserve"].strip() or hint["preserve"] not in body:
        raise ValueError("passage_omission_unbound")
    for ref, selected in selections.items():
        text = selected["text"]
        if (replacements[ref] != "" or selected["field"] != "answer" or not text.strip()
                or body.find(text) != body.rfind(text)):
            raise ValueError("passage_omission_unbound")
        index = next((i for i, part in enumerate(parts) if part.strip() == text), None)
        if index is None or ref not in ("primary", f"A{hint['turn']}.{index + 1}"):
            raise ValueError("passage_omission_unbound")
        positions.append(index)
    start, stop = min(positions), max(positions) + 1
    if sorted(positions) != list(range(start, stop)):
        raise ValueError("passage_omission_unbound")
    return {"field": "answer", "old_text": "".join(parts[start:stop]), "new_text": ""}


def apply_linked_passages(current, hint, replacements, *, linked_scope_return=False, omit_answer_block=False):
    """Bind each replacement to its original field. No partial commit or global rewrite."""
    primary, _ = _selected_channel(current, hint)
    selections = {"primary": {"field": "answer" if primary == "content" else "reasoning",
                              "text": hint["passage"]}, **hint["related"]}
    if set(replacements) != set(selections):
        raise ValueError("linked_passage_incomplete")
    changes = [{"field": selection["field"], "old_text": selection["text"], "new_text": replacements[ref]}
               for ref, selection in selections.items()]
    if omit_answer_block:
        changes = [_answer_block(current, hint, selections, replacements)]
    retain = hint["preserve"]
    protected_quotes = hint.get("protected", {})
    for change in changes:
        body = current["content" if change["field"] == "answer" else "reasoning_content"]
        start = body.find(change["old_text"])
        for quote in (retain, *protected_quotes.values()):
            protected = body.find(quote, max(0, start - len(quote) + 1))
            if 0 <= protected < start + len(change["old_text"]):
                raise ValueError("passage_retained_text_changed")
    try:
        updated = replace_channels(current, changes, allow_omissions=omit_answer_block)
    except ValueError as error:
        if linked_scope_return and str(error) == "knowledge_reasoning_editor_unchanged_edit":
            _check_linked_scope(current, hint, selections, replacements, require_unchanged=True)
        raise
    if not retain.strip() or not any(retain in current[k] and retain in updated[k]
                                     for k in ("content", "reasoning_content")):
        raise ValueError("passage_retained_text_changed")
    if linked_scope_return:
        _check_linked_scope(current, hint, selections, replacements)
    field = "reasoning_content" if updated["reasoning_content"] != current["reasoning_content"] else "content"
    return updated, {"field": field, "before": dialogue_digest(current), "after": dialogue_digest(updated),
                     "replacements": replacements, **({"omit_answer_block": True} if omit_answer_block else {})}


def apply_passage(current, hint, channel, turn, *, allow_expansion=False, render=None, flat=False,
                  report_observation=False, linked_scope_return=False, allow_answer_omission=False):
    details = turn.get("response_details") or {}
    if details.get("incomplete_response") or details.get("finish_reason") not in (None, "stop", "tool_calls"):
        raise ValueError("passage_submission_incomplete")
    # Some chat providers stream an explanation alongside a tool proposal.
    # Retain that text for inspection only. The proposal cannot authorize release.
    assistant = turn["assistant"]
    if not isinstance(assistant, dict) or not isinstance(assistant.get("content") or "", str):
        raise ValueError("passage_submission_invalid")

    def applied(updated, receipt, reason):
        result = {"reasoning": updated["reasoning_content"], "answer": updated["content"], "passage_edit": receipt}
        if report_observation and reason.strip():
            result["author_observation"] = {"source": "author", "status": "unverified", "note": reason}
        return result

    if related := hint.get("related"):
        fn = passage_tool(related=related, flat=flat)["function"]
        patch = read_edit_tool({**assistant, "content": ""}, fn["name"], fn["parameters"])
        if patch["action"] == "defer":
            return {"issue": "author_deferred", "reason": patch["reason"]}
        replacements = ({ref: patch[name] for ref, name in _replacement_keys(related).items()}
                        if flat else patch["replacements"])
        omission = (allow_answer_omission and report_observation and bool(patch["reason"].strip())
                    and all(text == "" for text in replacements.values()))
        if render:
            replacements = {ref: render(text) for ref, text in replacements.items()}
        updated, receipt = apply_linked_passages(current, hint, replacements, linked_scope_return=linked_scope_return,
                                                 omit_answer_block=omission)
        return applied(updated, receipt, patch["reason"])
    schema = _passage_schema(allow_expansion)
    # Keep the advertised tool closed. A local engine can append blank form
    # fields on receipt. They carry no edit and cannot supply a missing field.
    schema["additionalProperties"] = {"const": ""}
    patch = read_edit_tool({**assistant, "content": ""}, "replace_passage", schema)
    if patch["action"] == "defer":
        return {"issue": "author_deferred", "reason": patch["reason"]}
    original = patch.get("expanded_original") or hint["passage"]
    if render:
        patch["replacement"] = render(patch["replacement"])
    omission = allow_expansion and patch["replacement"] == ""
    updated, change = apply_selected_passage(current, hint, channel, original, patch["replacement"],
                                              omit_duplicate=omission)
    receipt = {"field": channel, "before": dialogue_digest(current),
               "after": dialogue_digest(updated), "change": change,
               **({"omit_duplicate": True} if omission else {}),
               **({"expanded_from": hint["passage"]} if original != hint["passage"] else {})}
    return applied(updated, receipt, patch["reason"])
