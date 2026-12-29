"""Keep a single document author in its original tool conversation until confirmation."""
from copy import deepcopy
import json
import re

from ..domain.dialogue import dialogue_digest
from ..domain.document_preview import (
    confirmation_tool, defer_document_tool, document_proposal, preview_document, rejected_patch,
)
from ..domain.knowledge_reasoning_editor import read_edit_tool
from ..domain.native_feedback import history_tool_ids
from ..domain.passage_revision import prepare_document_edit


def confirmed_answer_changes(review, message):
    """Only the author's final, confirmed public edits can inform another turn."""
    receipt = (review.get("native_generation") or {}).get("passage_edit") or {}
    proof = receipt.get("preview") or {}
    steps = proof.get("steps") or []
    if (not steps or steps[-1].get("tool") != "confirm_document"
            or steps[-1].get("status") != "confirmed" or not proof.get("view_sha256")
            or steps[-1].get("preview_sha256") != proof["view_sha256"]
            or not (proof.get("confirmation") or "").strip() or receipt.get("after") != dialogue_digest(message)):
        return []
    turn = review["turn"]
    changes = receipt["changes"]
    refs = proof["refs"]
    positions = receipt.get("document_positions")
    if (len(refs) != len(changes) or proof.get("version") != (2 if positions else 1)
            or positions and [span["ref"] for span in positions["spans"]] != refs):
        return []
    # Pair before filtering. The author may interleave R and A edits.
    return [{"field": "answer", "old_text": change["old_text"], "new_text": change["new_text"],
             **({"ref": ref} if positions else {})}
            for ref, change in zip(refs, changes)
            if change["field"] == "answer" and re.fullmatch(rf"A{turn}\.[1-9][0-9]*", ref)]


def preview_document_edit(port, identity, session, current, hint, instruction, policy, earlier=()):
    channel, draft, messages, tool = prepare_document_edit(instruction, session, current, hint, preview=True)
    if earlier:
        # The checkpoint store sorts object keys. Rebuild the original wire
        # order before serializing a receipt into *text* for a later turn.
        previous = []
        for item in earlier:
            changes = [{"field": "answer", "old_text": change["old_text"], "new_text": change["new_text"],
                        **({"ref": change["ref"]} if "ref" in change else {})}
                       for change in item["changes"] if change["field"] == "answer"]
            if changes:
                previous.append({"turn": item["turn"], "changes": changes})
        if previous:
            messages[-1]["content"] += "\n已确认的前轮改动，仅用于核对前后关系。\n" + json.dumps(previous, ensure_ascii=False)
    confirm = confirmation_tool()
    related = []
    if policy.get("recall_reasoning"):
        queries = [hint["passage"], *(item["note"] for item in hint.get("sections", [])),
                   *hint.get("guidance", [])]
        related = port.recall_document_reasoning(
            {ref: text for ref, text in draft.items() if ref.startswith("R")},
            list(dict.fromkeys(q for q in queries if isinstance(q, str) and q.strip())))
    key = [identity, "document_preview_v1", dialogue_digest([instruction, policy, tool, confirm])]
    pending = None
    steps = []

    def failure(reason):
        return {"issue": "passage_revision_unavailable", "reason": reason, "preview_steps": steps}

    limit = policy["max_calls"]
    for step in range(limit + 1):
        closing = step == limit
        if closing:
            if not pending or policy.get("version") != 1:
                break
            # Last edit produced a valid view. Give the author a real choice,
            # without extending the edit loop or changing any prior request.
            menu = [confirm, defer_document_tool()]
        else:
            menu = [tool] if pending is None else [confirm, tool]
        turn = port.edit_document([*key, step], session, deepcopy(messages), menu, opening=hint["turn"] == 1)
        details = turn.get("response_details") or {}
        if details.get("incomplete_response") or details.get("finish_reason") not in (None, "stop", "tool_calls"):
            return failure("passage_submission_incomplete")
        reply = turn["assistant"]
        calls = reply.get("tool_calls") or []
        if not calls:
            return failure("document_preview_missing_call")
        seen = history_tool_ids(messages)
        for call in calls:
            if (not isinstance(call, dict) or not isinstance(call.get("id"), str) or not call["id"].strip()
                    or call["id"] in seen or call.get("type") != "function"
                    or not isinstance(call.get("function"), dict)):
                return failure("document_preview_invalid_call")
            seen.add(call["id"])
        name = calls[0]["function"].get("name")
        event = {"tool": name, "tool_call_id": calls[0]["id"]}
        if len(calls) > 1:
            event["parallel_ids"] = [c["id"] for c in calls[1:]]
        steps.append(event)
        patch = None
        try:
            if closing:
                event["decision_only"] = True
                if len(calls) != 1 or name not in ("confirm_document", "defer_document"):
                    return failure("document_preview_invalid_decision")
                if name == "defer_document":
                    decision = read_edit_tool({**reply, "content": ""}, name, menu[1]["function"]["parameters"])
                    event.update(status="deferred", preview_sha256=pending["passage_edit"]["preview"]["view_sha256"])
                    return {**failure("document_preview_deferred"), "author_note": decision["notes"]}
            if len(calls) > 1 and any(c["function"].get("name") != "revise_document" for c in calls):
                raise ValueError("document_preview_mixed_actions")
            if name == "confirm_document" and pending:
                decision = read_edit_tool({**reply, "content": ""}, name, confirm["function"]["parameters"])
                if not decision["notes"].strip():
                    raise ValueError("document_preview_missing_confirmation")
                proof = pending["passage_edit"]["preview"]
                event.update(status="confirmed", preview_sha256=proof["view_sha256"])
                proof.update(channel=channel, confirmation=decision["notes"], steps=steps)
                return pending
            patch = document_proposal(reply, tool, draft)
            pending, feedback = preview_document(current, hint, patch, channel, draft, related)
            if pending.get("issue"):
                return pending
            event.update(status="preview", preview_sha256=pending["passage_edit"]["preview"]["view_sha256"])
            feedback["instruction"] = policy["instruction"]
        except ValueError as error:
            # A malformed confirmation has no edits. It can retry against the
            # same view. A failed revision, even in a mixed batch, supersedes it.
            if pending and len(calls) == 1 and name == "confirm_document":
                event.update(status="confirmation_rejected", error=str(error),
                             preview_sha256=pending["passage_edit"]["preview"]["view_sha256"])
                feedback = {"status": "not_applied", "written": False, "error": str(error),
                            "feedback": "上次预览仍有效。确认时只传非空字符串字段 notes，说明核对依据。"
                                        "如果仍需修改，按原稿编号重交完整补丁。"}
            else:
                pending = None
                event.update(status="rejected", error=str(error))
                feedback = rejected_patch(str(error), draft, patch)
        if pending and step + 1 == limit and policy.get("version") == 1:
            feedback["instruction"] = ("这是最后一版预览，还未写入。请对照原始依据、用户要求、推导与答复。"
                                       "已解决且未引入新问题时用 confirm_document 说明依据。"
                                       "仍需修改或证据不足时用 defer_document 说明要留下处理的问题。")
        messages.append(deepcopy(reply))
        for call in calls[:-1]:
            messages.append({"role": "tool", "tool_call_id": call["id"],
                             "content": "本组按同一原稿整体核对，合并结果见本批最后一条回执。"})
        messages.append({"role": "tool", "tool_call_id": calls[-1]["id"],
                         "content": json.dumps(feedback, ensure_ascii=False)})
    return failure(steps[-1].get("error", "document_preview_unconfirmed"))
