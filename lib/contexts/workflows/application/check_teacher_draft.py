"""Let the original author test a draft before the lead sees it."""
from copy import deepcopy

from lib.contexts.models.contracts import ModelJSONError, ModelQueueTimeout, ModelRequestError, ModelStreamError
from ..domain.dialogue import dialogue_digest
from ..domain.knowledge_reasoning_editor import read_edit_tool
from .tutor_dialogue import NOTEBOOK


def _run_cell(notebook, code):
    try:
        return {"code": code, "output": notebook(code)}
    except ValueError as error:
        return {"code": code, "error": str(error)}


def check_teacher_draft(port, row, policy, make_notebook):
    # Resolve a completed check before consulting optional local dependencies.
    # A resume must not change the lead's evidence or purchase the first review again.
    key = ["teacher_python_observation", dialogue_digest([policy, row])]
    return port.checkpoint(key, lambda: _observe(port, row, policy, make_notebook))


def _observe(port, row, policy, make_notebook):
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
    attempts = []
    receipt = {"draft_sha256": dialogue_digest(messages), "attempts": attempts}
    # Only a failed cell warrants a second turn. A counterexample is a valid result.
    for _ in range(2):
        key = ["teacher_python", policy["version"], dialogue_digest([session, dialogue, tool])]
        try:
            turn = port.author_tool_turn(key, session, dialogue, tool)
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
        for call in calls:
            try:
                cell = read_edit_tool({**assistant, "content": "", "tool_calls": [call]},
                                      "check_python", tool["function"]["parameters"])
            except ValueError:
                result = {"error": "Invalid check_python arguments"}
            else:
                result = port.checkpoint([*key, dialogue_digest(cell)],
                                         lambda code=cell["code"]: _run_cell(notebook, code))
            batch.append({"tool_call_id": call["id"], **result})
        attempts.extend(batch)
        # Independent cells can overlap. Preserve partial evidence and let the
        # lead judge its coverage instead of re-buying a successful check.
        if any("output" in cell for cell in batch):
            status = "executed" if all("output" in cell for cell in batch) else "partial"
            return {**receipt, "status": status}
        dialogue.append(assistant)
        dialogue.extend({"role": "tool", "tool_call_id": cell["tool_call_id"], "content": cell["error"]}
                        for cell in batch)
        dialogue.append({"role": "system", "content": "请根据实际报错修正代码后重新调用 check_python。"})
    return {**receipt, "status": "failed"}
