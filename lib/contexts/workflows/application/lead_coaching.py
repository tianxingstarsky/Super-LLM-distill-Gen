"""Prepare and screen lessons between production runs, keeping live reviews unchanged."""
from copy import deepcopy
import json

from lib.contexts.review.contracts import project_tool_ids
from lib.prompts.workflow_goal_review import (
    LEAD_RETROSPECTIVE_V1, LEAD_TRANSFER_V1, READING_COMPARISON_V1, READING_FEEDBACK_V1,
    READING_LESSON_RECALL_V1, READING_PRACTICE_V2, READING_TRANSFER_V1, reading_practice_tool_v2,
)
from ..domain.dialogue import dialogue_digest
from ..domain.goal_conversation import (
    attach_reading_feedback, freeze_conversation, reading_feedback_targets,
)
from ..domain.production_lead import LeadProgress
from ..domain.reading_calibration import (
    practice_control, practice_verdict, read_practice, summarize_reading_reviews,
)


def propose_lead_coaching(recipe, committed_rows, snapshot, reflect, *, audit_feedback=None, blind_reading=False,
                          reading_findings=None):
    """Distill one optional trial from ordered, authenticated production receipts."""
    messages, trial = _retrospective(recipe, committed_rows, snapshot, audit_feedback, blind_reading, reading_findings)
    response = reflect(messages)
    if not isinstance(response, str) or not response.strip():
        raise ValueError("empty_lead_coaching")
    trial["turn"]["reflection"] = response
    return trial


def _retrospective(recipe, committed_rows, snapshot, audit_feedback, blind_reading, reading_findings):
    policy = recipe["production_lead"]
    goal = policy.get("goal") or {}
    frozen = goal.get("conversation")
    if not frozen:
        raise ValueError("missing_goal_conversation")
    reading = goal.get("reading_composition") or {}
    if reading_findings is not None and (
            not reading or not goal.get("source_learning") or blind_reading or audit_feedback
            or not isinstance(reading_findings, dict) or not reading_findings
            or any(not isinstance(note, str) or not note.strip() for note in reading_findings.values())):
        raise ValueError("invalid_reading_findings")
    targets = {}
    progress = LeadProgress(policy["version"], objective=goal["objective"], conversation=frozen,
                            reading_attention_version=(goal.get("reading_composition") or {}).get("attention_version"),
                            source_learning=goal.get("source_learning") == 1)
    for target, record in committed_rows:
        progress.observe(target, record)
        if reading_findings and target == "sft":
            for key, candidate in reading_feedback_targets(record, reading_findings):
                if candidate in targets:
                    raise ValueError("ambiguous_reading_feedback")
                targets[candidate] = key
    thread = progress.conversation
    if not (thread.history or progress.edits) or thread.snapshot() != snapshot:
        raise ValueError("goal_conversation_receipts_mismatch")
    transfer = LEAD_TRANSFER_V1
    works = thread.reading_contrasts() if reading else ()
    if blind_reading:
        if audit_feedback or not reading or not goal.get("source_learning"):
            raise ValueError("blind_reading_requires_unaided_reading")
        if not works:
            raise ValueError("missing_reading_contrasts")
        transfer = READING_TRANSFER_V1
        messages = [{"role": "system", "content": READING_COMPARISON_V1},
                    {"role": "user", "content": json.dumps({"works": works}, ensure_ascii=False)}]
    else:
        history = thread.messages(frozen, reading_history=reading.get("case_history") == 1)
        instruction = LEAD_RETROSPECTIVE_V1
        if reading_findings:
            attach_reading_feedback(history, targets, reading_findings)
            instruction += "\n" + READING_FEEDBACK_V1
        messages = [{"role": "system", "content": instruction}, *history]
    if progress.edits and not blind_reading:
        messages.append({"role": "user", "content": json.dumps(
            {"source_edit_observations": progress.edits}, ensure_ascii=False, sort_keys=True)})
    if audit_feedback:
        # Batch-specific evidence stays in the retrospective, never in future user turns.
        messages.append({"role": "user", "content": "交付后的核查意见，结合原记录重新判断。\n" + audit_feedback})
    messages.append({"role": "user", "content": transfer})
    trial = {"version": 1, "status": "trial", "parent": frozen["digest"],
             "turn": {"source": snapshot["digest"], "feedback": transfer}}
    if blind_reading:
        trial["method"] = "blind_reading_v1"
    if reading_findings:
        trial["method"] = "reading_feedback_v1"
        trial["findings_sha256"] = dialogue_digest(reading_findings)
    if works:
        trial["reading_inputs"] = sorted({dialogue_digest([turn["user"] for turn in work])
                                          for group in works for work in group})
    if goal.get("source_learning") == 1:
        trial["source_route"] = recipe["qa_director"]["learning_goal"]
    return project_tool_ids(messages), trial


def propose_reading_practice(recipe, committed_rows, snapshot, submit, *, reading_findings=None):
    """Derive one isolated teaching exchange for a new, paired trial. Never publish it here."""
    if (recipe.get("qa_director") or {}).get("learning_goal") != "document_reading":
        raise ValueError("reading_practice_requires_document_reading")
    messages, trial = _retrospective(recipe, committed_rows, snapshot, None, reading_findings is None, reading_findings)
    parent = recipe["production_lead"]["goal"]["conversation"]["coaching"]
    if any(turn["source"] == snapshot["digest"] for turn in parent["turns"]):
        raise ValueError("duplicate_reading_practice")
    messages[-1] = {"role": "user", "content": READING_PRACTICE_V2}
    tool = reading_practice_tool_v2()
    practice, exchange = read_practice(submit(messages, [tool]), tool["function"], reading_findings)
    result = {**trial, "method": "reading_practice_v2", "origin": trial["method"], "practice": practice}
    turn = result.pop("turn")
    result["source"] = turn["source"]
    if exchange is None:
        return {**result, "status": "abstained"}
    question, reply = exchange
    candidate = {**result, "turn": {**turn, "feedback": question, "reflection": reply}}
    coaching = source_goal_coaching(recipe, candidate, reply, author_note=parent.get("author_note", ""))
    return {**result, "goal_coaching": coaching, "candidate": dialogue_digest(coaching)}


def screen_reading_practice(practice, control, labels, review_trial, *, final_labels=None):
    """Request one matched trial at a time. A confirmed regression rules out adoption."""
    if practice.get("status") == "abstained":
        return {"status": "abstained", "evaluated": [], "recommendation": "keep_baseline"}
    if practice.get("method") != "reading_practice_v2" or practice.get("status") != "trial":
        raise ValueError("invalid_reading_practice")
    coaching = practice["goal_coaching"]
    seed = freeze_conversation(coaching)["digest"]
    if seed != practice["candidate"]:
        raise ValueError("reading_practice_changed")
    baseline, original = practice_control(control, labels, practice["parent"], coaching["reading_inputs"])
    decisions, delivered = {}, {}
    # The callback sees neither the reference decision nor readers' notes.
    verified = {**(final_labels or {}), **labels}
    for key, previous in baseline.items():
        row = review_trial(key, deepcopy(coaching))
        decision, final = practice_verdict(row, key, seed)
        decisions[key] = decision
        if final:
            delivered[key] = final
        regression = previous == labels[key] and decision != labels[key]
        worse_final = verified.get(original.get(key)) == "PASS" and verified.get(final) == "REVISE_TEACHER"
        if len(decisions) < len(baseline) and (regression or worse_final or decision is None):
            return {"status": "stopped", "recommendation": "keep_baseline", "candidate": seed,
                    "evaluated": list(decisions), "remaining": len(baseline) - len(decisions),
                    "trigger": key, "baseline": previous, "decision": decision,
                    "reason": "undecided" if decision is None else "final_regression" if worse_final else "regression"}
    report = summarize_reading_reviews(labels, [baseline, decisions], [original, delivered], set(),
                                       {} if final_labels is None else final_labels)
    return {"status": "compared", "candidate": seed, "evaluated": list(decisions), **report}


def source_goal_coaching(recipe, trial, excerpt, *, author_note="", reading_logic=False):
    """Select a transferable passage. A full retrospective can include old questions and answers."""
    goal = recipe["production_lead"]["goal"]
    frozen = goal["conversation"]
    route = recipe["qa_director"]["learning_goal"]
    if (goal.get("source_learning") != 1 or trial.get("source_route") != route
            or trial.get("status") != "trial" or trial.get("parent") != frozen["digest"]):
        raise ValueError("goal_coaching_source_mismatch")
    turn = trial["turn"]
    if not isinstance(excerpt, str) or not excerpt.strip() or excerpt not in turn["reflection"]:
        raise ValueError("goal_coaching_excerpt_mismatch")
    # The original evidence and review remain with the parent. Author instructions
    # are independently selected and never inferred from a reviewer's private notes.
    # The next task receives no comparison packet. A question about "these works"
    # would invite it to invent context that only existed in the retrospective.
    reading = trial.get("method") in ("blind_reading_v1", "reading_feedback_v1")
    feedback = READING_LESSON_RECALL_V1 if reading else turn["feedback"]
    selected = set(frozen["coaching"].get("logic_sources", ()))
    if reading_logic:
        if not reading or route not in ("mixed", "document_reading"):
            raise ValueError("reading_logic_requires_reading_feedback")
        selected.add(turn["source"])
    inputs = sorted(set(frozen["coaching"].get("reading_inputs", ())).union(trial.get("reading_inputs", ())))
    return {"source_route": route, "turns": [*deepcopy(frozen["coaching"]["turns"]),
                                            {**turn, "feedback": feedback, "reflection": excerpt}],
            **({"logic_sources": sorted(selected)} if selected else {}),
            **({"reading_inputs": inputs} if inputs else {}),
            **({"author_note": author_note} if author_note else {})}
