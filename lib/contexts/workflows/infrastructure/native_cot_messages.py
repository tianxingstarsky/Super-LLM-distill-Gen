"""Project native generation onto real chat roles, with scoped system memory."""
from copy import deepcopy
from hashlib import sha256
import json

from ..domain.authored_task_contract import compile_task_contract, project_task_context, task_contract_instruction
from ..domain.native_cot import NATIVE_EXECUTION_STATE, NATIVE_CONTEXT_CONTRACT


def _goal_guidance(author, task, contract, instruction):
    """Render only the relevant branches. Source content and conversation keep their own roles."""
    parts = [author["task"]]
    if contract["source_scope"] == "learner_excerpt_only":
        parts.append(author["excerpt"])
    elif task.get("source"):
        parts.append(author["knowledge"])
    if any(m.get("role") == "assistant" for m in task["prompt"]):
        parts.append(author["followup"])
    parts.extend([author["language"].get(contract["answer_language"]), author["effort"], instruction])
    return "\n".join(part for part in parts if part)


def native_cot_messages(template, task, instruction, *, goal_author=None, question_only=False):
    contract = compile_task_contract(task)
    mode = task.get(NATIVE_CONTEXT_CONTRACT) or {}
    learner_visible_source = (mode.get("learning_goal") == "document_reading"
        and mode.get("learner_excerpt_only") is True
        and mode.get("teacher_source_visibility") == "learner_visible")
    if learner_visible_source:
        # This host mode follows the application's actual-message check.
        # Reuse its exact excerpt without repeating it in private system memory.
        contract = {**contract, "source_scope": "learner_excerpt_only",
            "visible_excerpts": [task["source"]["text"]]}
    task = project_task_context(task, contract)
    compact = bool(goal_author and goal_author["builtin_sha256"] == sha256(template.encode("utf8")).hexdigest())
    # An exact, self-contained prompt can stand alone. Never discard a real
    # system message, prior dialogue, separate source, custom template or repair.
    if (question_only and compact and not learner_visible_source
            and mode.get("learning_goal") == "knowledge_application"
            and not task.get("previous_candidate") and not task.get("revision_feedback")
            and len(task["prompt"]) == 1 and task["prompt"][0]["role"] == "user"
            and (task.get("source") or {}).get("text") == task["prompt"][0]["content"]):
        # A same-task rewrite needs only the reviewer's grounded guidance
        # alongside the unchanged question. Keep it out of learner history.
        prompt = deepcopy(task["prompt"])
        if guidance := task.get("guided_instruction"):
            return [{"role": "system", "content": guidance}, *prompt]
        return prompt
    if compact:
        system = _goal_guidance(goal_author, task, contract, instruction)
    else:
        system = template + "\n" + (instruction or "") + "\n" + task_contract_instruction(contract, version=2)
    if not compact and task.get(NATIVE_CONTEXT_CONTRACT) is not None:
        system += ("\n<" + NATIVE_CONTEXT_CONTRACT + ">\n"
            + json.dumps(task[NATIVE_CONTEXT_CONTRACT], ensure_ascii=False, separators=(",", ":"))
            + "\n</" + NATIVE_CONTEXT_CONTRACT + ">")
    source = task.get("source")
    if source and not learner_visible_source:
        system += "\n<knowledge>\n" + json.dumps(source, ensure_ascii=False) + "\n</knowledge>"
    # Prior output is an editable proposal, never an additional user request,
    # a verified assistant turn, or an independent source of facts.
    if task.get("previous_candidate") or task.get("revision_feedback"):
        system += ("\n<revision_context>下列旧稿和疑点仅供修订参考，可能错误；依据真实对话和知识重新判断，"
                   "同时修正推理和答案，不保全旧结论、不把疑点当事实。\n" + json.dumps({
                       k: task[k] for k in ("previous_candidate", "revision_feedback") if k in task},
                       ensure_ascii=False) + "\n</revision_context>")
    if not compact and NATIVE_EXECUTION_STATE in task:
        system += ("\n<" + NATIVE_EXECUTION_STATE + ">\n"
                   + json.dumps(task[NATIVE_EXECUTION_STATE], ensure_ascii=False, separators=(",", ":"))
                   + "\n</" + NATIVE_EXECUTION_STATE + ">")
    examples = task.get("native_answer_examples")
    if examples:
        system += "\n" + examples["opening"]
    return [{"role": "system", "content": system},
            *deepcopy(examples["turns"] if examples else []), *deepcopy(task["prompt"])]
