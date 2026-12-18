"""A persistent lead editing session over one immutable, source-backed candidate."""
from copy import deepcopy
import json

from lib.prompts.workflow_goal_review import SOURCE_EDITOR_V1
from ..domain.dialogue import dialogue_digest
from ..domain.teacher_readback import source_edit_submission, source_edit_tool


def _draft(message):
    return "【reasoning】\n" + message["reasoning_content"] + "\n\n【answer】\n" + message["content"]


def edit_native_pair(port, identity, prompt, reasoning, answer, learning_goal, evidence):
    """Return the proposed text for ordinary checks. Keep the unmodified author response in the audit."""
    original = {"role": "assistant", "reasoning_content": reasoning, "content": answer}
    proposal = port.edit_source_draft(identity, [*prompt, original], learning_goal=learning_goal,
                                      evidence=evidence if learning_goal == "knowledge_application" else "")
    last = proposal["messages"][-1]
    receipt = {"version": proposal["version"], "status": proposal["status"], "original": original,
               "history": proposal["history"], "thread_sha256": dialogue_digest(proposal["thread"])}
    return last["reasoning_content"], last["content"], receipt


class EditSourceDraft:
    """Return a proposal with its transcript. Only the normal delivery path can publish it."""

    def __init__(self, turn, *, instruction=SOURCE_EDITOR_V1, max_calls=6):
        self.turn = turn
        self.instruction = instruction
        self.max_calls = max_calls

    def execute(self, messages, *, learning_goal, evidence=""):
        if (learning_goal not in ("document_reading", "knowledge_application") or len(messages) < 2
                or messages[-1].get("role") != "assistant"
                or not all(isinstance(messages[-1].get(k), str) and messages[-1][k].strip()
                           for k in ("reasoning_content", "content"))):
            raise ValueError("invalid_source_draft")
        current = deepcopy(messages[-1])
        visible = [{k: m[k] for k in ("role", "content", "tool_calls", "tool_call_id", "name") if k in m}
                   for m in messages[:-1]]
        task = {"learning_goal": learning_goal, "conversation": visible}
        if learning_goal == "knowledge_application" and evidence:
            task["teacher_evidence"] = evidence.strip()
        thread = [{"role": "system", "content": self.instruction},
                  {"role": "user", "content": json.dumps(task, ensure_ascii=False) + "\n\n" + _draft(current)}]
        tool = source_edit_tool()
        history = []
        status = "exhausted"
        for _ in range(self.max_calls):
            reply = self.turn(deepcopy(thread), [deepcopy(tool)])
            calls = reply.get("tool_calls") or []
            before = dialogue_digest(current)
            text = reply.get("content")
            if not calls and reply.get("role") == "assistant" and isinstance(text, str) and text.strip():
                thread.extend([deepcopy(reply), {"role": "user", "content":
                    "调度回执：收到了文字说明，尚未收到工具决定。请用 edit_source_draft 提交对当前稿的决定。"}])
                history.append({"action": "unsubmitted", "reason": reply["content"], "edits": [],
                                "before": before, "after": before})
                continue
            if (not isinstance(calls, list) or len(calls) != 1 or not isinstance(calls[0], dict)
                    or not calls[0].get("id") or reply.get("role") != "assistant"):
                status = "invalid_submission"
                break
            try:
                current, step = source_edit_submission(current, reply, tool)
                action = step["action"]
                feedback = ("已应用。当前稿如下。\n" + _draft(current) if action == "edit"
                            else "决定已记录。")
            except ValueError as error:
                action = "invalid"
                step = {"action": action, "reason": str(error), "edits": []}
                feedback = f"本次修改未生效（{error}）。请核对当前稿的唯一原文和工具参数。\n" + _draft(current)
            thread.extend([deepcopy(reply), {"role": "tool", "tool_call_id": calls[0]["id"], "content": feedback}])
            history.append({**step, "before": before, "after": dialogue_digest(current)})
            if action in ("accept", "hold"):
                status = action
                break
        return {"version": 1, "status": status, "history": history, "thread": thread,
                "messages": [*deepcopy(messages[:-1]), current]}
