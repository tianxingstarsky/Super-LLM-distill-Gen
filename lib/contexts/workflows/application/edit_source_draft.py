"""A persistent lead editing session over one immutable, source-backed candidate."""
from copy import deepcopy
import json

from lib.prompts.workflow_goal_review import SOURCE_EDITOR_V1, SOURCE_EDITOR_V2
from ..domain.dialogue import dialogue_digest
from ..domain.teacher_readback import (
    changed_passages, source_edit_submission, source_edit_tool, source_lookup_query, source_lookup_tool,
)


def _draft(message):
    return "【reasoning】\n" + message["reasoning_content"] + "\n\n【answer】\n" + message["content"]


def edit_native_pair(port, sample, prompt, reasoning, answer, learning_goal, evidence, policy):
    """Return the proposed text for ordinary checks. Keep the unmodified author response in the audit."""
    original = {"role": "assistant", "reasoning_content": reasoning, "content": answer}
    private = learning_goal == "knowledge_application"
    lookup = port.source_edit_lookup(sample) if private and policy["version"] == 2 else None
    proposal = port.edit_source_draft(sample["id"], [*prompt, original], learning_goal=learning_goal,
                                      evidence=evidence if private else "", **({"lookup": lookup} if lookup else {}))
    last = proposal["messages"][-1]
    receipt = {"version": proposal["version"], "status": proposal["status"], "original": original,
               "history": proposal["history"], "thread_sha256": dialogue_digest(proposal["thread"])}
    if proposal["version"] == 2:
        receipt.update(turns=proposal["turns"], learning=proposal["learning"])
    return last["reasoning_content"], last["content"], receipt


def _apply(current, versions, reply, tool, version):
    updated, step = source_edit_submission(current, reply, tool)
    action = step["action"]
    feedback = "决定已记录。"
    if action == "edit":
        versions.append(current)
        if version == 1:
            feedback = "已应用。当前稿如下。\n" + _draft(updated)
        else:
            fragments = changed_passages(current, updated, step["edits"])
            feedback = "已应用。改动处及相邻原文如下，其他部分未变。\n" + json.dumps(fragments, ensure_ascii=False)
    elif action == "view":
        feedback = _draft(current)
    elif action == "undo":
        if not versions:
            raise ValueError("source_edit_no_previous_version")
        updated = versions.pop()
        feedback = "已恢复上一版。\n" + _draft(updated)
    return updated, step, feedback


class EditSourceDraft:
    """Return a proposal with its transcript. Only the normal delivery path can publish it."""

    def __init__(self, turn, *, instruction=None, max_calls=6, version=1):
        if version not in (1, 2):
            raise ValueError("unsupported_source_editor_version")
        self.turn = turn
        self.version = version
        self.instruction = instruction or (SOURCE_EDITOR_V2 if version == 2 else SOURCE_EDITOR_V1)
        self.max_calls = max_calls

    def execute(self, messages, *, learning_goal, evidence="", lookup=None, learning=None, feedback=None):
        if (learning_goal not in ("document_reading", "knowledge_application") or len(messages) < 2
                or messages[-1].get("role") != "assistant"
                or not all(isinstance(messages[-1].get(k), str) and messages[-1][k].strip()
                           for k in ("reasoning_content", "content"))):
            raise ValueError("invalid_source_draft")
        current = deepcopy(messages[-1])
        visible = [{k: m[k] for k in ("role", "content", "tool_calls", "tool_call_id", "name") if k in m}
                   for m in messages[:-1]]
        task = {"learning_goal": learning_goal, "conversation": visible}
        if self.version == 2 and feedback:
            task["prior_edit_observations"] = feedback
        if learning_goal == "knowledge_application" and evidence:
            task["teacher_evidence"] = evidence.strip()
        thread = [{"role": "system", "content": self.instruction},
                  {"role": "user", "content": json.dumps(task, ensure_ascii=False) + "\n\n" + _draft(current)}]
        tool = source_edit_tool(self.version)
        tools = [tool]
        if self.version == 2 and learning_goal == "knowledge_application" and lookup:
            tools.append(source_lookup_tool())
        if self.version == 2 and learning:
            thread[1:1] = deepcopy(learning)
        history, versions, lookups = [], [], {}
        status = "exhausted"
        turns = 0
        for turns in range(1, self.max_calls + 1):
            reply = self.turn(deepcopy(thread), deepcopy(tools))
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
            function = calls[0].get("function")
            query = None
            try:
                if len(tools) > 1 and isinstance(function, dict) and function.get("name") == "lookup_source":
                    query = source_lookup_query(reply, tools[1])
                else:
                    current, step, feedback = _apply(current, versions, reply, tool, self.version)
            except ValueError as error:
                step = {"action": "invalid", "reason": str(error), "edits": []}
                feedback = f"本次修改未生效（{error}）。请核对当前稿的唯一原文和工具参数。\n"
                feedback += _draft(current) if self.version == 1 else "整组均未写入。如需查看当前全文可调用 view。"
            if query is not None:
                # Storage and authentication failures must not be mistaken for model mistakes.
                if query not in lookups:
                    lookups[query] = lookup(query)
                observation = lookups[query]
                step = {"action": "lookup", "query": query, "result_sha256": dialogue_digest(observation),
                        "edits": [], "matches": len(observation.get("hits", []))}
                feedback = json.dumps(observation, ensure_ascii=False, sort_keys=True)
            thread.extend([deepcopy(reply), {"role": "tool", "tool_call_id": calls[0]["id"], "content": feedback}])
            history.append({**step, "before": before, "after": dialogue_digest(current)})
            if step["action"] in ("accept", "submit", "hold"):
                status = "hold" if step["action"] == "hold" else "accept"
                break
        return {"version": self.version, "status": status, "history": history, "thread": thread,
                **({"turns": turns, "learning": dialogue_digest([learning or [], task.get("prior_edit_observations")])}
                   if self.version == 2 else {}),
                "messages": [*deepcopy(messages[:-1]), current]}
