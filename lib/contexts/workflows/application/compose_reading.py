"""One SFT author writes a working draft and develops it using authenticated quotations."""
from copy import deepcopy
import json

from ..domain.dialogue import dialogue_digest
from ..domain.knowledge_reasoning_editor import read_edit_tool
from ..domain.reading_composition import (
    MissingReadingQuote, ReadingPhraseError, ReadingQuoteConflict, UnmarkedReadingDraft, compose_passages,
    index_passage, reading_tool,
    render_passages,
)
from ..domain.reading_draft import draft_changes, draft_fragments, edit_fragments, join_fragments, visible_fragments


def _evidence_receipt(policy, quotes, excerpts, question, catalog):
    if policy.get("evidence_context") == 1:
        # The author's own wording stays in the prior tool call. Read the
        # source in document order, including qualifiers outside the selection.
        if quotes:
            indices = {int(key) - 1 + delta for key in quotes for delta in (-1, 0, 1)}
            receipt = {"sentences": [catalog[i]["text"] for i in sorted(indices) if 0 <= i < len(catalog)]}
        else:
            receipt = {"sentences": [entry["text"] for entry in catalog], "selection": "unmarked_draft"}
    elif policy.get("inline_quotes") == 1:
        receipt = {"sentences": [q["text"] for q in quotes.values()]}
    else:
        receipt = {"sentences": {f"[S{k}]": q["text"] for k, q in quotes.items()}}
    if excerpts and policy.get("evidence_context") != 1:
        receipt["excerpts"] = {key: item["text"] for key, item in excerpts.items()}
    if question:
        receipt["question"] = question
    return dict(receipt, next_submission="final", message=policy["draft_feedback"])


def _edit_receipt(editor, parts, evidence, *, previous=None):
    message = editor["verify" if previous is not None else "message"]
    if previous is not None:
        evidence = {**evidence, "changed": [k for k in parts if parts[k] != previous[k]]}
    if evidence.get("selection") == "unmarked_draft":
        message += "\n" + editor["uncited"]
    return {"draft": parts, **evidence, "next_submission": editor["tool"]["function"]["name"], "message": message}


def _edit_practice(turns, example, key, editor, parts):
    for phase in ("edit", "verify"):
        observation, changes = example[phase]
        edits = [dict(target=k, action=action, text=text) for k, action, text in changes]
        submission = {"reader_check": observation, "edits": edits}
        call_id = f"{key}_{phase}"
        call = {"id": call_id, "type": "function", "function": {"name": editor["tool"]["function"]["name"],
                "arguments": json.dumps(submission, ensure_ascii=False)}}
        receipt = {"example": "final"}
        if phase == "edit" and edits:
            changed = edit_fragments(parts, edits)
            receipt = _edit_receipt(editor, changed, {}, previous=parts)
        turns.extend([{"role": "assistant", "content": "", "tool_calls": [call]},
                      {"role": "tool", "tool_call_id": call_id, "content": json.dumps(receipt, ensure_ascii=False)}])
        if not edits:
            break


def reading_workshop(exercises, policy, *, final_only=False):
    """Build labelled examples with the same evidence lookup used by the actual author."""
    tool = reading_tool(drafting=True, indexed=True, author_version=policy["author_version"],
                        tool_text=policy["tool_text"])
    turns = []
    for n, example in enumerate(exercises):
        text, question = example["text"], example["question"]
        _, catalog = index_passage(text, segmenter=policy.get("segmenter") if policy.get("evidence_context") else None)
        turns.append({"role": "user", "content": text + "\n\n" + question})
        for phase in (("final",) if final_only else ("draft", "final")):
            reasoning, answer = example[phase]
            key = f"example_{n}_{phase}"
            call = {"id": key, "type": "function", "function": {"name": tool["function"]["name"],
                    "arguments": json.dumps({"reasoning": reasoning, "answer": answer}, ensure_ascii=False)}}
            proposal = {"role": "assistant", "content": "", "tool_calls": [call]}
            spans = {}
            _, _, mentions = compose_passages(proposal, tool, text, catalog, indexed=True, excerpts=spans,
                                               inline_quotes=True, quote_version=policy.get("quote_version", 1))
            selected = {str(i): catalog[i - 1] for field in mentions.values() for i in field}
            receipt = (_evidence_receipt(policy, selected, spans, question, catalog) if phase == "draft"
                       else {"example": "final"})
            if "edit" in example:
                editor = policy["draft_editor"]
                parts = draft_fragments({"reasoning": reasoning, "answer": answer})
                receipt = _edit_receipt(editor, parts, receipt)
            turns.extend([proposal, {"role": "tool", "tool_call_id": key,
                                     "content": json.dumps(receipt, ensure_ascii=False)}])
            if "edit" in example:
                _edit_practice(turns, example, key, editor, parts)
                break
    return turns


def _handoff(prefix, submission, receipt, instruction=None):
    """Start a distinct writing session without elevating provisional content to system instructions."""
    reader = prefix[-1]
    if reader["role"] != "user":
        raise ValueError("reading_writer_requires_reader_turn")
    # Only the accepted tool arguments carry the original quote markers. Do
    # not copy rejected sibling calls or an earlier author's private context.
    proposal = json.loads(submission["tool_calls"][0]["function"]["arguments"])
    notes = {"evidence": receipt["sentences"], "proposal": proposal}
    content = "附带笔记（待核对）\n" + json.dumps(notes, ensure_ascii=False) + "\n\n读者原话\n" + reader["content"]
    messages = prefix[:-1]
    if instruction:
        # Frozen v1 sessions appended a second instruction after the discovery prefix.
        messages.append({"role": "system", "content": instruction})
    return [*messages, {**reader, "content": content}]


def compose_reading(port, identity, task, guidance, passage, policy, *, question=None):
    version = policy["version"]
    if version not in (1, 2):
        raise ValueError("unsupported_reading_composition")
    indexed = version == 2
    audit = {"version": version, "source_sha256": dialogue_digest(passage),
             "status": "incomplete", "turns": [], "semantic_support": "not_assessed"}
    author_version = policy.get("author_version") if indexed else None
    draft_attention = author_version in (3, 4, 5, 6, 7)
    instruction = guidance + "\n" + policy["instruction"]
    attention = ""
    if draft_attention:
        audit["author_version"] = author_version
        signal = port.reading_attention()
        if signal and (note := policy["attention"].get(signal["signal"])):
            audit["prior_attention"] = signal
            attention = "\n" + note
            instruction += attention
    practice = policy.get("author_practice")
    if practice and (examples := task.get("native_answer_examples")):
        # Project practice only into the private author session. Keep the
        # original boundary between examples and the reader's real question.
        task = {**task, "native_answer_examples": {**examples, **practice}}
        audit["practice_sha256"] = dialogue_digest(practice)
    thread = deepcopy(port.reading_messages(task, instruction))
    quotes = None
    if indexed:
        numbered, quotes = index_passage(passage, segmenter=policy.get("segmenter"))
        if policy.get("literal_brackets") == 1:
            audit["literal_brackets"] = 1
        if segmenter := policy.get("segmenter"):
            audit.update(segmenter=segmenter, catalog_sha256=dialogue_digest(quotes))
        message = next((m for m in reversed(thread) if m["role"] == "user"), None)
        if not message or passage not in message["content"]:
            audit["issue"] = "reading_source_not_visible"
            return {"reasoning": "", "answer": ""}, {}, audit
        before, _, after = message["content"].partition(passage)
        visible_question = question if isinstance(question, str) and question.strip() and (
            question in before or question in after) else None
        if policy.get("inline_quotes") == 1:
            audit["inline_quotes"] = 1
            if policy.get("quote_version") in (2, 3, 4, 5):
                audit["quote_version"] = policy["quote_version"]
        else:
            message["content"] = before + numbered + after
        audit["passage_count"] = len(quotes)
        audit["quotes"] = {}
    writer = policy.get("independent_writer")
    editor = policy.get("draft_editor")
    parts = original = None
    verify_changes = bool(editor and editor.get("verify"))
    verifying = False
    prefix_size = len(thread)
    seen = set()
    details = {}
    # A changed proposal gets one read-back in the same session. Keep the existing shared retry.
    for turn in range(3 + int(verify_changes)):
        drafting = "draft" not in audit
        if turn == 2 and drafting and author_version == 7:
            # No turn left to finish even if the next draft succeeds.
            break
        tool_text = writer.get("tool_text") if writer and not drafting else None
        editing = editor and not drafting
        tool = editor["tool"] if editing else reading_tool(
            drafting=drafting, indexed=indexed, author_version=author_version,
            tool_text=tool_text or policy.get("tool_text"))
        response = port.reading_turn([identity, f"reading_composition_v{version}", turn], deepcopy(thread), [tool])
        reply = response["assistant"]
        details = response.get("response_details") or {}
        calls = reply.get("tool_calls") or []
        record = {"tool": tool["function"]["name"], "request_sha256": dialogue_digest(thread),
                  "response_sha256": dialogue_digest(reply)}
        if indexed:
            record["phase"] = "draft" if drafting else "verify" if verifying else "finish"
        audit["turns"].append(record)
        if (policy.get("resubmit") and not calls and reply.get("role") == "assistant"
                and isinstance(reply.get("content"), str) and reply["content"].strip()
                and not details.get("incomplete_response") and details.get("finish_reason") in (None, "stop")):
            # Plain prose is a real assistant turn. There is no tool id to acknowledge.
            record["issue"] = "reading_missing_submission"
            thread.extend([reply, {"role": "system", "content": editor["retry"] if editing else policy["resubmit"]}])
            continue
        if (details.get("incomplete_response") or details.get("finish_reason") not in (None, "stop", "tool_calls")
                or not isinstance(calls, list) or not calls or not all(isinstance(c, dict) for c in calls)):
            record["issue"] = "reading_invalid_tool_turn"
            break
        ids = [c.get("id") for c in calls]
        if (not all(isinstance(key, str) and key and key not in seen for key in ids)
                or len(set(ids)) != len(ids)):
            record["issue"] = "reading_invalid_tool_turn"
            break
        submission = reply
        if len(calls) > 1:
            # The author may try to submit both phases in one turn. No
            # sibling call could have seen the actual evidence receipt.
            if not (drafting and policy.get("serial_drafts") == 1 and all(
                    isinstance(c.get("function"), dict) and c["function"].get("name") == record["tool"]
                    and isinstance(c["function"].get("arguments"), str) for c in calls)):
                record["issue"] = "reading_invalid_tool_turn"
                break
            submission = {**reply, "tool_calls": calls[:1]}
            record["premature_calls"] = ids[1:]
        seen.update(ids)
        thread.append(reply)
        try:
            placements = {} if drafting and policy.get("preview_insertions") else None
            excerpts = {} if author_version in (4, 5, 6, 7) else None
            marked = read_edit_tool(submission, record["tool"], tool["function"]["parameters"])
            if editing:
                record["base_sha256"] = dialogue_digest(parts)
                if "reader_check" in marked:
                    record["reader_check"] = marked["reader_check"]
                record["edits"] = marked["edits"]
                proposed = edit_fragments(parts, marked["edits"])
                marked = join_fragments(proposed)
            pair, located, usage = render_passages(marked, passage, quotes, indexed=indexed,
                                                 placements=placements, excerpts=excerpts,
                                                 typography=author_version in (5, 6, 7),
                                                 literal_brackets=audit.get("literal_brackets") == 1,
                                                 inline_quotes=audit.get("inline_quotes") == 1,
                                                 quote_version=audit.get("quote_version", 1))
        except ValueError as error:
            record["issue"] = str(error)
            feedback = {"issue": str(error), "message": (
                editor["retry"] if editing else policy["quote_retry"] if audit.get("inline_quotes") == 1 else
                "片段没有在指定句中唯一定位。对照原文字词和标点，或直接用整句编号引用。"
                if isinstance(error, ReadingPhraseError) else
                f"没有写入。请提交 reasoning 和 answer 两个正文。推导里用选段中的标记嵌入原句，可用标记为 [S1] 到 [S{len(quotes)}]。"
                if indexed else
                "草稿未写入。用原文中唯一的连续片段作 start，结尾不明确可把完整引文填入 start 并留空 end。跨段分开引用，推导内用 [[1]] 等标明位置。"
                if quotes is None else "终稿未写入。请使用草稿回执中存在的编号，保留推导里的实文依据和完整答复。")}
            if isinstance(error, ReadingPhraseError) and author_version == 7:
                feedback.update(marker=error.marker, sentence=error.sentence, original=error.original)
            if isinstance(error, ReadingQuoteConflict) and policy.get("evidence_context") == 1:
                feedback.update(marker=error.marker, alternatives=error.alternatives)
            if isinstance(error, MissingReadingQuote) and policy.get("quote_location_feedback") == 1:
                feedback["marker"] = error.marker
            if editing and editor["version"] >= 2 and isinstance(error, UnmarkedReadingDraft):
                # Both channels were written successfully. Keep them as working text only.
                parts = proposed if verify_changes else draft_fragments(error.notes)
                record["pending_sha256"] = dialogue_digest(parts)
                feedback.update(draft=parts, message=editor["pending"] + "\n" + editor["uncited"])
            if (isinstance(error, UnmarkedReadingDraft) and drafting and policy.get("evidence_context") == 1
                    and 0 < len(passage) <= policy.get("draft_lookup_chars", 0) and quotes):
                # Return the actual short passage. No spans are credited to the notes.
                # A missing or malformed quotation in the final still requires resubmission.
                audit["draft"] = error.notes
                record["lookup"] = "visible_passage"
                feedback = _evidence_receipt(policy, {}, {}, visible_question, quotes)
        else:
            record["mentions"] = usage
            if excerpts:
                record["excerpts"] = excerpts
            if indexed:
                for index in usage["reasoning"] + usage["answer"]:
                    audit["quotes"][str(index)] = located[index - 1]
            if editing and verify_changes:
                current = visible_fragments(proposed, excerpts)
                changes = draft_changes(original, current, pair)
                if changes and not verifying:
                    record["proposal"] = pair
                    record["changes"] = changes
                    feedback = _edit_receipt(editor, proposed, {}, previous=parts)
                    thread.append({"role": "tool", "tool_call_id": ids[0],
                                   "content": json.dumps(feedback, ensure_ascii=False)})
                    parts = proposed
                    verifying = True
                    continue
                audit["draft_changes"] = changes
            if not drafting:
                if author_version == 5:
                    record["challenge"] = pair.pop("challenge")
                audit.update(status="composed", content_sha256=dialogue_digest([pair["reasoning"], pair["answer"]]))
                # The provider submitted a function call, never an assistant utterance with the composed text.
                details = {**details, "author_session": {**response["author_session"],
                                                         "reading_submission": deepcopy(reply)}}
                return pair, details, audit
            quotes = located
            audit["draft"] = pair
            if indexed and policy.get("evidence_receipt") == 1:
                # The original tool call already contains the author's working notes.
                # A tool can attest to source text, never to an inference in the notes.
                feedback = _evidence_receipt(policy, audit["quotes"], excerpts, visible_question, quotes)
            elif author_version in (6, 7):
                # Return exactly what the reader would see, including punctuation at
                # quote boundaries. The numbered excerpt is still in the original turn.
                feedback = {"reading": pair, "message": policy["draft_feedback"]}
            elif not indexed:
                audit["quotes"] = quotes
                feedback = {"draft": pair, "quotes": {i: q["text"] for i, q in enumerate(quotes, 1)},
                            "message": "引文按原文写入。对照实际含义，展开推导并完成答复。"}
            else:
                # The numbered passage stays in the author's request. Return just the selected originals.
                feedback = {"quotes": {f"[S{k}]": q["text"] for k, q in audit["quotes"].items()}}
                if excerpts:
                    feedback["excerpts"] = {key: item["text"] for key, item in excerpts.items()}
                notes = [policy["draft_feedback"]]
                if set(usage["reasoning"]).intersection(usage["answer"]):
                    notes.append(policy["reuse_feedback"])
                if placements:
                    feedback["draft_links"] = placements
                    if any(len(seq) > len(set(seq)) for seq in usage.values()):
                        notes.append(policy["repeat_feedback"])
                if not draft_attention and (signal := port.reading_attention()):
                    audit["prior_attention"] = signal
                    notes.append(policy["scope_feedback"])
                if author_version == 5:
                    notes.append(policy["finish"])
                feedback["message"] = "\n".join(notes)
        if drafting and "draft" in audit and editor:
            parts = draft_fragments(marked)
            audit["draft_editor"] = {"version": editor["version"], "draft_sha256": dialogue_digest(parts)}
            if verify_changes:
                original = visible_fragments(parts, excerpts)
            if editor["version"] >= 2:
                feedback = _edit_receipt(editor, parts, feedback)
            else:
                feedback.update(draft=parts, message=editor["message"], next_submission="edit_reading")
        if drafting and "draft" in audit and (lesson := policy.get("finish_example")):
            # Match on learner-visible turns, never the author's private examples or formatting.
            reader = dialogue_digest([m["content"] for m in task["prompt"] if m["role"] == "user"])
            reused = reader in lesson["reading_inputs"]
            audit["finish_example"] = {"version": lesson["version"], "candidate": lesson["candidate"],
                                       "source": lesson["source"],
                                       "status": "skipped_reused_input" if reused else "shown"}
            if not reused:
                feedback = {"other_document_edit": lesson["example"], **feedback}
                feedback["message"] = lesson["guidance"] + "\n" + feedback["message"]
        evidence = {"role": "tool", "tool_call_id": ids[0], "content": json.dumps(feedback, ensure_ascii=False)}
        thread.append(evidence)
        for premature in ids[1:]:
            thread.append({"role": "tool", "tool_call_id": premature, "content": json.dumps({
                "issue": "reading_before_evidence", "accepted": False,
                "next_submission": "final" if "draft" in audit else "draft",
            })})
        if writer and drafting and "draft" in audit:
            # The discovery dialogue stays intact for audit. Corrections and
            # retries belong to the actual writer, not the discovery session.
            if writer["version"] in (2, 3):
                # The final writer has its own examples and tool description. Preserve
                # the full discovery prefix in the receipt, outside training messages.
                audit["handoff"] = {"version": writer["version"], "discovery": thread}
                if writer.get("practice") and task.get("native_answer_examples"):
                    task = {**task, "native_answer_examples": {**task["native_answer_examples"], **writer["practice"]}}
                prefix = port.reading_messages(task, guidance + "\n" + writer["instruction"] + attention)
                if prefix[-1] != thread[prefix_size - 1]:
                    raise ValueError("reading_writer_reader_changed")
                if writer["version"] == 3:
                    # Only the paired lookup that actually produced the evidence
                    # enters the new session. The reader never authored our notes.
                    lookup = {"role": "assistant", "content": "", "tool_calls": [deepcopy(calls[0])]}
                    thread = [*prefix, lookup, deepcopy(evidence)]
                else:
                    thread = _handoff(prefix, submission, feedback)
            else:
                audit["handoff"] = {"version": writer["version"], "discovery": thread[prefix_size - 1:]}
                thread = _handoff(thread[:prefix_size], submission, feedback, writer["instruction"])
    return {"reasoning": "", "answer": ""}, details, audit
