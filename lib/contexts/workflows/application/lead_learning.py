"""Let a lead consult prior outcomes without mixing them into the learner's history."""
from copy import deepcopy
import json

from jsonschema import Draft202012Validator

from lib.prompts.lead_learning import LEAD_LEARNING_V1, RECALL_V1, lead_learning_tool_v1
from ..domain.dialogue import dialogue_digest
from ..domain.goal_conversation import freeze_conversation
from .lead_coaching import source_goal_coaching


ROUTES = ("document_reading", "knowledge_application")


def remember_coaching(library, recipe, trial):
    """Archive a trial for selection, without promoting it to verified guidance."""
    turn = trial["turn"]
    # Reuse the original parent, route, uniqueness and demonstration checks.
    coaching = source_goal_coaching(recipe, trial, turn["reflection"])
    freeze_conversation(coaching)
    example = trial.get("author_example")
    route = trial["source_route"]
    if example:
        if example["source"] != turn["source"] or not trial.get("audit_feedback_sha256"):
            raise ValueError("unbound_lead_example")
        route = example["route"]
    if route not in ROUTES:
        raise ValueError("ambiguous_lead_lesson_route")
    entry = {"version": 1, "source": turn["source"], "parent": trial["parent"],
             "route": route, "origin": "retrospective", "trial_sha256": dialogue_digest(trial),
             "reflection": turn["reflection"]}
    if example:
        entry["example"] = deepcopy(example)
    library.save(entry)
    return dialogue_digest(entry)


def freeze_learning(recipe, library):
    goal = recipe["production_lead"]["goal"]
    route = recipe["qa_director"]["learning_goal"]
    routes = ROUTES if route == "mixed" else (route,)
    candidates = {key: entries for key in routes if (entries := library.recent(key))}
    goal["learning"] = {"version": 1, "pool": candidates, "digest": dialogue_digest(candidates),
                        "instruction": LEAD_LEARNING_V1, "recall": RECALL_V1, "tool": lead_learning_tool_v1()}


def consult_lead(policy, route, questions, *, examples, submit):
    """One decision per route and planning window. An invalid choice teaches nothing."""
    entries = policy["pool"][route]
    options = []
    for n, entry in enumerate(entries, 1):
        item = {"id": n, "origin": entry["origin"], "proposal": entry["reflection"]}
        if examples and entry.get("example"):
            item["corrected_dialogue"] = entry["example"]["pairs"]
        options.append(item)
    task = {"route": route, "questions": questions, "candidates": options}
    messages = [{"role": "system", "content": policy["instruction"]},
                {"role": "user", "content": json.dumps(task, ensure_ascii=False)}]
    tool = policy["tool"]
    receipt = {"route": route, "pool": policy["digest"], "request": dialogue_digest(messages),
               "status": "invalid_selection", "sources": []}
    response = submit(messages, [tool])
    if response is None:
        return {**receipt, "status": "tools_unavailable"}, [], None
    calls = (response.get("assistant") or {}).get("tool_calls") or []
    function = calls[0].get("function") or {} if len(calls) == 1 else {}
    if function.get("name") != tool["function"]["name"]:
        return receipt, [], None
    try:
        decision = json.loads(function.get("arguments"))
    except (TypeError, ValueError):
        return receipt, [], None
    if not Draft202012Validator(tool["function"]["parameters"]).is_valid(decision):
        return receipt, [], None
    indices = decision["sources"]
    demo = decision["example"]
    # A lead may explain its own checks even when it declines every lesson.
    # Only a backed selection can send a cross-task note into the review.
    note = decision["review"].strip() if indices else ""
    if (any(type(i) is not int or not 1 <= i <= len(entries) for i in indices)
            or type(demo) is not int or (demo and (demo not in indices or "corrected_dialogue" not in options[demo-1]))):
        return receipt, [], None
    used = bool(note or demo)
    receipt.update(status="selected" if used else "abstained", reason=decision["reason"],
                   sources=[dialogue_digest(entries[i-1]) for i in dict.fromkeys(indices)] if used else [],
                   example=dialogue_digest(entries[demo-1]) if demo else None, review=note)
    history = [{"role": "user", "content": policy["recall"]},
               {"role": "assistant", "content": note}] if note else []
    return receipt, history, entries[demo-1]["example"]["pairs"] if demo else None
