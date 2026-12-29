"""Repair a complete but unpublishable native draft before its ordinary semantic review."""
from __future__ import annotations

import json
import re

from ..domain.authored_submission import strict_tool_schema
from ..domain.dialogue import dialogue_digest as digest
from ..domain.knowledge_edit_scope import knowledge_edit_scope, preserves_quoted_text
from ..domain.knowledge_reasoning_editor import read_edit_tool, replace_local_passages
from ..domain.native_text_checks import learner_view
from lib.domain.workflow_quality import text_issue
from lib.prompts.workflow_knowledge_reasoning import NATIVE_SURFACE_REPAIR_V1, NATIVE_SURFACE_FOLLOWUP_V1

_LOCAL_FINDINGS = {"knowledge_source_attribution", "native_reasoning_invalid_encoding"}


def _passages(text):
    # Numbers belong to this response only. Neither whitespace nor unrelated
    # reasoning is reconstructed from model output.
    cursor = 0
    for part in re.split(r"[\r\n]+|(?<=[。！？!?；;])|(?<=\.)\s+", text):
        if value := part.strip():
            start = text.index(value, cursor)
            cursor = start + len(value)
            yield start, cursor, value


def _targets(original, checks, session, prompt, contract, public_positions, field):
    """Make only the detected sentences addressable. The editor cannot replace neighbours."""
    text = original[field]
    reported = [f["quote"] for f in checks.leakage if f.get("issue") in _LOCAL_FINDINGS
                and f["field"] == "reasoning" and field == "reasoning_content" and text.count(f["quote"]) == 1]
    if reported:
        # The author's own additional observations address just a label.
        # An adjacent citation may have internal sentence punctuation.
        return dict(enumerate(dict.fromkeys(reported), 1))
    quotes, positions = set(), []
    for f in (checks.surface_finding, *checks.leakage):
        if not f or f.get("field") != ("reasoning" if field == "reasoning_content" else "answer"):
            continue
        # The quote supplied by scope checks includes neighbouring sentences for
        # diagnosis. Only the actual matched reference is open to an edit.
        start, end = f.get("reference_start"), f.get("reference_end")
        if start is not None and end is not None:
            if text[start:end] == f.get("reference"):
                positions.append((start, end))
        elif f.get("quote"):
            quotes.add(f["quote"])
    if field == "reasoning_content" and contract.get("learning_goal") == "knowledge_application":
        _, spans = knowledge_edit_scope(text, prompt, contract, public_positions)
        positions.extend(spans)
        view = learner_view(prompt, session, original, "")
        quotes.update(match["quote"] for match in view.get("draft_quotes_in_private_instructions", [])
                      if match["field"] == "reasoning" and match["quote"] in (contract.get("guidance") or ""))
    for quote in quotes:
        if quote and text.count(quote) == 1:
            start = text.index(quote)
            positions.append((start, start + len(quote)))
    targets = {}
    for n, (start, end, part) in enumerate(_passages(text), 1):
        if any(start < b and a < end for a, b in positions) and text.count(part) == 1:
            targets[n] = part
    return targets


def repair_native_surface(port, session, sample_id, stage, reasoning, answer, checks, inspect, *,
                          prompt, contract, public_positions, followup=False, preserve_quotes=False,
                          retry_quotes=False):
    """A patch is provisional. Failed or incomplete repairs leave the raw draft quarantined."""
    finding = next((f for f in checks.leakage if f.get("issue") in _LOCAL_FINDINGS),
                   checks.surface_finding or next(iter(checks.leakage), None))
    if not finding or not finding.get("quote"):
        return reasoning, answer, None
    field = {"reasoning": "reasoning_content", "answer": "content"}.get(finding.get("field"))
    original = {"role": "assistant", "reasoning_content": reasoning, "content": answer}
    if not field or finding["quote"] not in original[field]:
        return reasoning, answer, None
    receipt = dict(version=1, finding=finding, status="unresolved", before_sha256=digest(original))
    if not session or session.get("stage") != stage or not session.get("messages"):
        return reasoning, answer, {**receipt, "reason": "native_feedback_original_session_missing"}
    targets = _targets(original, checks, session, prompt, contract, public_positions, field)
    if not targets:
        return reasoning, answer, {**receipt, "reason": "no_unique_passage"}
    receipt["targets"] = list(targets)
    schema = {"type": "object", "additionalProperties": False, "required": ["edits"], "properties": {
        "edits": {"type": "array", "items": {"type": "object", "additionalProperties": False,
            "required": ["number", "replacement"], "properties": {
                "number": {"type": "integer", "enum": list(targets)},
                "replacement": {"type": "string", "minLength": 1}}}}}}
    tool = {"type": "function", "function": {"name": "repair_draft_surface", "strict": True,
            "description": "Submit local sentence replacements for this draft. Use an empty list if unsafe.",
            "parameters": strict_tool_schema(schema)}}
    material = {"field": field, "flagged": finding["quote"], "editable": targets}
    instruction = NATIVE_SURFACE_FOLLOWUP_V1 if followup else NATIVE_SURFACE_REPAIR_V1
    private_reference = (preserve_quotes and field == "reasoning_content"
                         and finding["issue"] == "training_surface_hidden_source_reference")
    if followup and private_reference:
        instruction += ("前一版仍在介绍证据来自哪里，换一种说法或翻译也会留下同一问题。"
                        "请把这一句落到相邻推导所用的具体事实或关系上。保留原文引句、作品名和推断边界。\n")
    if finding.get("characters"):
        start = reasoning.index("\ufffd")
        material.update(context=reasoning[max(0, start - 80):start + 81], characters=finding["characters"])
        instruction = ("原稿中只有一个字符损坏。根据上下文和固定答案核对，仅从 characters 中选择对应的单字。"
                       "调用 repair_draft_surface 提交该编号和一个字，不能确定就提交空列表。\n")
    elif finding.get("exact_replacement"):
        material.update(replacement=finding["exact_replacement"])
        instruction = ("核对上次报告的书名占位疑点和原始依据。仅在确认该书名错误而后面的引文能独立定位时，"
                       "调用 repair_draft_surface 提交编号和给出的完整 replacement。否则提交空列表。\n")
    elif finding["issue"] == "knowledge_source_attribution":
        instruction = ("仅改编号标出的来源措辞，前后的正文和标点由程序保留。引用和书名必须逐字保留。"
                       "调用 repair_draft_surface，提交编号和对应短语的替换，无法安全修改则提交空列表。\n")
    if retry_quotes:
        instruction = (NATIVE_SURFACE_REPAIR_V1.rstrip() + "上次修改动到了引文，已撤销。"
                       "仅改来源旁白，逐字保留所有引号、书名号及其中的文字。无法做到就提交空列表。\n")
    note = instruction + json.dumps(material, ensure_ascii=False)
    messages = [*session["messages"], original, {"role": "system", "content": note}]
    key = [sample_id, stage, "native_surface_repair_v1", digest(messages)]
    try:
        turn = port.edit_knowledge_reasoning(key, session, messages, [tool], require_tool=True)
        receipt["author_continuation"] = turn["author_continuation"]
        details = turn.get("response_details") or {}
        if details.get("incomplete_response") or details.get("finish_reason") not in (None, "stop", "tool_calls"):
            return reasoning, answer, {**receipt, "reason": "incomplete_edit"}
        edits = read_edit_tool(turn["assistant"], tool["function"]["name"], schema)["edits"]
        if not edits:
            return reasoning, answer, {**receipt, "reason": "no_safe_edit"}
        changes = [{"old_text": targets[e["number"]], "new_text": e["replacement"]} for e in edits]
        value, receipt["patch"] = replace_local_passages(original[field], changes)
        if finding.get("characters") and changes[0]["new_text"] not in finding["characters"]:
            return reasoning, answer, {**receipt, "reason": "invalid_character_repair"}
        if finding.get("exact_replacement"):
            if value != reasoning.replace(finding["quote"], finding["exact_replacement"], 1):
                return reasoning, answer, {**receipt, "reason": "knowledge_edit_quotation_changed"}
        elif preserve_quotes:
            prefix = session["messages"]
            private = prefix[:-len(prompt)] if prompt and prefix[-len(prompt):] == prompt else []
            instructions = "\n".join(m["content"] for m in private
                                     if m.get("role") == "system" and isinstance(m.get("content"), str))
            visible = "\n".join(m["content"] for m in prompt if isinstance(m.get("content"), str))
            if not preserves_quoted_text(original[field], value, visible=visible,
                                         instructions=instructions, answer=answer):
                if not followup:
                    result_r, result_a, second = repair_native_surface(
                        port, session, sample_id, stage, reasoning, answer, checks, inspect,
                        prompt=prompt, contract=contract, public_positions=public_positions,
                        followup=True, preserve_quotes=True, retry_quotes=True)
                    if second and second["status"] == "edited":
                        return result_r, result_a, {**second, "rejected_attempt":
                            {**receipt, "reason": "knowledge_edit_quotation_changed"}}
                    receipt["followup"] = second
                return reasoning, answer, {**receipt, "reason": "knowledge_edit_quotation_changed"}
    except ValueError as error:
        if (not str(error).startswith(("knowledge_reasoning_editor_", "native_feedback_"))
                and str(error) not in {"model_context_window_exceeded", "max_output_tokens_exceeds_context_window",
                                      "model_tools_unsupported", "model_strict_tools_endpoint_unsupported"}):
            raise
        return reasoning, answer, {**receipt, "reason": str(error)}
    revised = {**original, field: value}
    new_reasoning, new_answer = revised["reasoning_content"], revised["content"]
    after = inspect(new_reasoning, new_answer)
    if text_issue(new_reasoning) or text_issue(new_answer):
        return reasoning, answer, {**receipt, "reason": "invalid_edit_text"}
    if after.surface or after.leakage or not after.delivery["observable_passed"]:
        # Only an actual partial edit can earn a follow-up. Work against the
        # edited text and keep both receipts. Commit the pair or neither.
        remaining = _targets(revised, after, session, prompt, contract, public_positions, field)
        newly_visible = any(part in original[field] and part not in targets.values() for part in remaining.values())
        # A paraphrase (including a translation) can still point at the private
        # source. Let the author see that failed replacement once, in context.
        repeated_reference = (
            private_reference and after.surface == finding["issue"] and any(
                part in edit["new_text"] and part not in original[field]
                for part in remaining.values() for edit in changes)
        )
        if (not followup and not finding.get("characters")
                and after.delivery["observable_passed"] and (after.surface or after.leakage)
                and value != original[field] and (len(remaining) < len(targets) or newly_visible or repeated_reference)):
            result_r, result_a, second = repair_native_surface(
                port, session, sample_id, stage, new_reasoning, new_answer, after, inspect,
                prompt=prompt, contract=contract, public_positions=public_positions, followup=True,
                preserve_quotes=preserve_quotes)
            receipt["followup"] = second
            if second and second["status"] == "edited":
                return result_r, result_a, {**receipt, "status": "edited", "original": original,
                                            "after_sha256": second["after_sha256"]}
        return reasoning, answer, {**receipt, "reason": "unresolved_after_patch",
                                   "remaining": after.editor_findings(locate_surface=True)}
    return new_reasoning, new_answer, {**receipt, "status": "edited", "original": original,
                                      "after_sha256": digest(revised)}
