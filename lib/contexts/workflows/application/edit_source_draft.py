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


def edit_native_pair(port, sample, prompt, reasoning, answer, learning_goal, evidence, policy, *, observe=None):
    """Return the proposed text for ordinary checks. Keep the unmodified author response in the audit."""
    original = {"role": "assistant", "reasoning_content": reasoning, "content": answer}
    private = learning_goal == "knowledge_application"
    lookup = port.source_edit_lookup(sample) if private and policy["version"] == 2 else None
    options = {"lookup": lookup} if lookup else {}
    if observe:
        options["observe"] = observe
    proposal = port.edit_source_draft(sample["id"], [*prompt, original], learning_goal=learning_goal,
                                      evidence=evidence if private else "", **options)
    last = proposal["messages"][-1]
    receipt = {"version": proposal["version"], "status": proposal["status"], "original": original,
               "history": proposal["history"], "thread_sha256": dialogue_digest(proposal["thread"])}
    if proposal["version"] == 2:
        receipt.update(turns=proposal["turns"], learning=proposal["learning"])
    return last["reasoning_content"], last["content"], receipt


def _apply(current, versions, reply, tool, version, *, confirm_applied):
    updated, step = source_edit_submission(current, reply, tool, locate_conflicts=version == 2,
                                           confirm_applied=confirm_applied)
    action = step["action"]
    feedback = "决定已记录。"
    if action == "edit":
        versions.append(current)
        if version == 1:
            feedback = "已应用。当前稿如下。\n" + _draft(updated)
        else:
            fragments = changed_passages(current, updated, step["edits"])
            feedback = "已应用。改动处及相邻原文如下，其他部分未变。\n" + json.dumps(fragments, ensure_ascii=False)
    elif action == "invalid":
        feedback = ("整组未写入。下列序号从 1 开始，附近原文仅供定位。请核对后一起重交仍需要的改动。\n"
                    + json.dumps(step["conflicts"], ensure_ascii=False))
    elif action == "view":
        feedback = _draft(current)
    elif action == "undo":
        if not versions:
            raise ValueError("source_edit_no_previous_version")
        updated = versions.pop()
        feedback = "已恢复上一版。\n" + _draft(updated)
    return updated, step, feedback


def _lookup_receipt(reply, tool, lookup, cache):
    """Keep a receipt per call ID, even when the same query is served from memory."""
    try:
        query = source_lookup_query(reply, tool)
    except ValueError as error:
        return {"action": "invalid", "reason": str(error), "edits": []}, f"查询参数无效（{error}）。"
    # Storage and authentication failures must not be mistaken for model mistakes.
    if query not in cache:
        cache[query] = lookup(query)
    observation = cache[query]
    step = {"action": "lookup", "query": query, "result_sha256": dialogue_digest(observation),
            "edits": [], "matches": len(observation.get("hits", []))}
    return step, json.dumps(observation, ensure_ascii=False, sort_keys=True)


class EditSourceDraft:
    """Return a proposal with its transcript. Only the normal delivery path can publish it."""

    def __init__(self, turn, *, instruction=None, max_calls=6, version=1):
        if version not in (1, 2):
            raise ValueError("unsupported_source_editor_version")
        self.turn = turn
        self.version = version
        self.instruction = instruction or (SOURCE_EDITOR_V2 if version == 2 else SOURCE_EDITOR_V1)
        self.max_calls = max_calls

    def execute(self, messages, *, learning_goal, evidence="", lookup=None, learning=None, feedback=None,
                observe=None):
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
        if self.version == 2 and observe:
            task["observations"] = observe(current)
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
        initial = task.get("observations")
        applied = None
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
                applied = None
                continue
            if (not isinstance(calls, list) or not calls or reply.get("role") != "assistant"
                    or (self.version == 1 and len(calls) != 1)
                    or any(not isinstance(c, dict) or not isinstance(c.get("id"), str) or not c["id"] for c in calls)
                    or len({c["id"] for c in calls}) != len(calls)):
                status = "invalid_submission"
                break
            thread.append(deepcopy(reply))
            previous = current
            for call in calls:
                function = call.get("function")
                if len(tools) > 1 and isinstance(function, dict) and function.get("name") == "lookup_source":
                    step, receipt = _lookup_receipt({**reply, "tool_calls": [call]}, tools[1], lookup, lookups)
                elif len(calls) > 1:
                    # Parallel calls share one pre-edit snapshot. An edit cannot
                    # depend on unread evidence or a sibling write in that turn.
                    step = {"action": "invalid", "reason": "source_edit_parallel_decision", "edits": []}
                    receipt = "稿件未改动。请先读完查证结果，再用一次编辑调用提交同一稿上的全部决定。"
                else:
                    try:
                        current, step, receipt = _apply(current, versions, reply, tool, self.version,
                                                        confirm_applied=applied == before)
                    except ValueError as error:
                        step = {"action": "invalid", "reason": str(error), "edits": []}
                        receipt = f"本次修改未生效（{error}）。请核对当前稿的唯一原文和工具参数。\n"
                        receipt += _draft(current) if self.version == 1 else "整组均未写入。如需查看当前全文可调用 view。"
                if initial is not None and step["action"] in ("edit", "submit", "undo"):
                    observations = observe(current)
                    findings = observations["local_findings"]
                    step["local_issues"] = list(dict.fromkeys(f["issue"] for f in findings))
                    if step["action"] == "submit" and findings and turns < self.max_calls:
                        # Keep the actual patch, its undo point and the original tool exchange.
                        versions.append(previous)
                        step["pending"] = True
                        receipt = "已写入当前稿。交付检查仍有未解决项，可在本稿上继续修改。"
                    receipt += "\n" + json.dumps(observations, ensure_ascii=False)
                thread.append({"role": "tool", "tool_call_id": call["id"], "content": receipt})
                after = dialogue_digest(current)
                if step["action"] not in ("view", "lookup"):
                    applied = after if step["action"] == "edit" and step.get("local_issues") == [] else None
                history.append({**step, "before": before, "after": after})
            if step["action"] in ("accept", "submit", "hold") and not step.get("pending"):
                status = "hold" if step["action"] == "hold" else "accept"
                break
        if initial is not None and history:
            history[0]["initial_check"] = {
                "sha256": dialogue_digest(initial),
                "issues": list(dict.fromkeys(f["issue"] for f in initial["local_findings"])),
                "overlapping_quotes": len(initial.get("learner_view", {}).get(
                    "draft_quotes_in_private_instructions", [])),
            }
        return {"version": self.version, "status": status, "history": history, "thread": thread,
                **({"turns": turns, "learning": dialogue_digest([learning or [], task.get("prior_edit_observations")])}
                   if self.version == 2 else {}),
                "messages": [*deepcopy(messages[:-1]), current]}
