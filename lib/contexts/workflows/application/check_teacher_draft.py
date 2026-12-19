"""Let the original author test a draft before the lead sees it."""
from copy import deepcopy
import json

from lib.contexts.models.contracts import ModelJSONError, ModelQueueTimeout, ModelRequestError, ModelStreamError
from lib.contexts.review.contracts import project_tool_ids
from ..domain.dialogue import dialogue_digest
from ..domain.knowledge_reasoning_editor import read_edit_tool
from ..domain.teacher_readback import teacher_edit_tool, teacher_submission
from .optimize_native_sft import _restore_author_turn
from .tutor_dialogue import NOTEBOOK


def _run_cell(notebook, code):
    try:
        return {"code": code, "output": notebook(code)}
    except ValueError as error:
        return {"code": code, "error": str(error)}


def check_teacher_draft(port, row, policy, make_notebook, *, apply_edit=None):
    # Resolve a completed check before consulting optional local dependencies.
    # A resume must not change the lead's evidence or purchase the first review again.
    key = ["teacher_python_observation", dialogue_digest([policy, row])]
    return port.checkpoint(key, lambda: _observe(port, row, policy, make_notebook, apply_edit))


def _observe(port, row, policy, make_notebook, apply_edit):
    messages = row["messages"]
    index = len(messages) - 1
    author = next((turn for turn in row.get("turn_reviews") or ()
                   if turn.get("end_message_index") == index), row)
    native = author.get("native_generation") or {}
    session = native.get("author_session")
    if not session and native.get("author_session_sha256"):
        session = port.recover_edit_session(author.get("reasoning_call") or {}, native["author_session_sha256"])
    if not session:
        return {"status": "unavailable", "reason": "author_session_missing"}
    try:
        notebook = make_notebook()
    except ValueError:
        return {"status": "unavailable", "reason": "notebook_unavailable"}

    tool = deepcopy(NOTEBOOK)
    tool["function"]["strict"] = True
    dialogue = [*deepcopy(session["messages"]), deepcopy(messages[index]),
                {"role": "system", "content": policy["instruction"]}]
    _restore_author_turn(dialogue, session, native, policy)
    attempts = []
    receipt = {"draft_sha256": dialogue_digest(messages), "attempts": attempts}
    readback = policy["version"] == 2
    tools = [tool, teacher_edit_tool()] if readback else tool
    # Keep the declaration prefix stable while the author is experimenting.
    # If every turn ran code, the last receipt still belongs to the author.
    cell_turns = 4 if readback else 2
    for step in range(cell_turns + int(readback)):
        closing = step == cell_turns
        offered = tools[1:] if closing else tools
        key = ["teacher_python", policy["version"], dialogue_digest([session, dialogue, offered])]
        try:
            turn = port.author_tool_turn(key, session, dialogue, offered)
        except (ModelJSONError, ModelStreamError):
            return {**receipt, "status": "incomplete", "reason": "invalid_tool_response"}
        except (ModelQueueTimeout, ModelRequestError) as error:
            return {**receipt, "status": "unavailable", "reason": error.code}
        except ValueError as error:
            if str(error) not in {"native_feedback_native_tools_unsupported", "model_strict_tools_unsupported",
                                  "model_tools_unsupported", "model_context_window_exceeded",
                                  "max_output_tokens_exceeds_context_window"}:
                raise
            return {**receipt, "status": "unavailable", "reason": str(error)}
        assistant = turn["assistant"]
        calls = assistant.get("tool_calls") or []
        if not calls:
            return {**receipt, "status": "incomplete", "reason": "missing_or_invalid_tool_call"}
        batch = []
        feedback = []
        for call in calls:
            if readback and call["function"]["name"] == "submit_teacher_edits":
                if len(calls) != 1:
                    error = "请读完本轮回执，合并为一次修订提交。"
                elif not any("output" in cell for cell in attempts):
                    error = "还未取得执行结果，请检查代码和报错后重试验算。"
                else:
                    try:
                        revised, note = teacher_submission(messages[index], assistant, tools[1])
                    except ValueError as problem:
                        error = f"本次改动没有写入。{problem}。请对照原稿重新定位。"
                    else:
                        return _submit(receipt, author, session, revised, note, apply_edit)
                feedback.append({"role": "tool", "tool_call_id": call["id"], "content": error})
                continue
            if closing:
                continue
            try:
                cell = read_edit_tool({**assistant, "content": "", "tool_calls": [call]},
                                      "check_python", tool["function"]["parameters"])
            except ValueError:
                result = {"error": "Invalid check_python arguments"}
            else:
                result = port.checkpoint([*key, dialogue_digest(cell)],
                                         lambda code=cell["code"]: _run_cell(notebook, code))
            batch.append({"tool_call_id": call["id"], **result})
            if readback:
                feedback.append({"role": "tool", "tool_call_id": call["id"],
                                 "content": json.dumps({k: v for k, v in result.items() if k != "code"},
                                                       ensure_ascii=False)})
        attempts.extend(batch)
        if readback:
            receipt["status"] = _execution_status(attempts)
            if closing or (step + 1 == cell_turns and receipt["status"] == "failed"):
                break
            dialogue = project_tool_ids([*dialogue, assistant, *feedback])
            continue
        # Independent cells can overlap. Preserve partial evidence and let the
        # lead judge its coverage instead of re-buying a successful check.
        if any("output" in cell for cell in batch):
            status = "executed" if all("output" in cell for cell in batch) else "partial"
            return {**receipt, "status": status}
        dialogue.append(assistant)
        dialogue.extend({"role": "tool", "tool_call_id": cell["tool_call_id"], "content": cell["error"]}
                        for cell in batch)
        dialogue.append({"role": "system", "content": "请根据实际报错修正代码后重新调用 check_python。"})
    if readback:
        return {**receipt, "readback": {"status": "incomplete", "reason": "no_final_submission"}}
    return {**receipt, "status": "failed"}


def _execution_status(attempts):
    outputs = sum("output" in cell for cell in attempts)
    if not outputs:
        return "failed"
    return "executed" if outputs == len(attempts) else "partial"


def _submit(receipt, author, session, revised, note, apply_edit):
    receipt["readback"] = note
    if not note["changes"]:
        return receipt
    field = "reasoning_content" if any(e["field"] == "reasoning" for e in note["changes"]) else "content"
    edit = {"reasoning": revised["reasoning_content"], "answer": revised["content"],
            "passage_edit": {"field": field, **{k: note[k] for k in ("before", "after", "changes")}},
            "details": {"author_session": session, "api_format": author.get("reasoning_api_format"),
                        "checkpoint": author.get("reasoning_call"), "generation_control": author.get("generation_control"),
                        "answer_examples": author["native_generation"].get("answer_examples"),
                        "source_edit": author["native_generation"].get("source_edit"),
                        "reasoning_origin": author.get("reasoning_origin")}}
    candidate = apply_edit(edit)
    if candidate.get("record"):
        receipt["record"] = candidate["record"]
        note["status"] = "applied"
    else:
        note.update(status="not_applied", reason=candidate.get("issue"))
    return receipt
