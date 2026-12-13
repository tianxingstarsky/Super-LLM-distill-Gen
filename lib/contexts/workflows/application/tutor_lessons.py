"""Project completed tutor work into the next batch. No inference or active-batch edits."""
import json

from lib.prompts.workflow_tutor_review import LESSON_VERSION, notebook_lesson, observed_result
from lib.prompts.workflow_tutor_task import TASK_LESSON_VERSION
from ..domain.tutor_evidence import notebook_examples
from ..domain.tutor_material import material, unpack
from .tutor_dialogue import _review


def compose_lessons(manifest, *, selected, reviews, scopes, false_passes, load, evidence):
    """Teacher solutions, reviews, and notebook demonstrations have separate admission decisions."""
    teacher = list(manifest["lessons"])
    reviewer = list(manifest.get("review_lessons", ()))
    sources, used_checks = [], set()
    observations = list(manifest.get("observed_lessons", ()))
    seen = set()
    for turn in teacher:
        if turn["role"] == "user":
            text, image = unpack(turn["content"])
            seen.add(image or text.strip())
    cases = manifest["cases"]
    ids = {case["case_id"] for case in cases}
    if len(ids) != len(cases) or selected - ids or reviews - ids or set(false_passes) - ids:
        raise ValueError("Unknown or duplicate lesson case")
    if reviews - selected:
        raise ValueError("Select the checked solutions before including their reviews")
    if selected.intersection(false_passes):
        raise ValueError("A false pass cannot also be a teacher example")
    explicit = selected.union(false_passes)
    for case in cases:
        key, question = case["case_id"], case["question"]
        if explicit and key not in explicit:
            continue
        outcome, receipts = load(case)
        if outcome["status"] != "review_passed" or outcome["reviews"][-1]["decision"] != "PASS":
            if explicit:
                raise ValueError(f"Not a released teacher solution: {key}")
            continue
        identity = case.get("image") or question.strip()
        if identity in seen:
            raise ValueError(f"Repeated lesson question: {key}")
        seen.add(identity)
        entry = dict(case_id=key, receipts=outcome["receipts"], checks=[], reviews=[])
        sources.append(entry)
        if key in false_passes:
            # The adjudication is a separate annotation. Never mutate the archived decision.
            call = outcome["reviews"][-1]["call"]
            correction = false_passes[key].strip() + "\nREVISE_TEACHER A"
            if not _review(correction, {"A"}):
                raise ValueError("Supply a reason without a verdict for each false pass")
            reviewer.extend([receipts[call - 1]["request"]["messages"][-1],
                             {"role": "assistant", "content": correction}])
            entry.update(adjudication="external_false_pass", original_review=call)
            continue
        answer = outcome["teacher_work"]
        teacher.extend([{"role": "user", "content": material(question, case.get("image"))},
                        {"role": "assistant", "content": answer}])
        if key in reviews:
            for decision in outcome["reviews"]:
                receipt = receipts[decision["call"] - 1]
                exercise = receipt["request"]["messages"][-1]
                text, image = unpack(exercise["content"])
                if (json.loads(text)["question"] != question or receipt["role"] != "reviewer"
                        or image != case.get("image")):
                    raise ValueError("Review example belongs to another question or role")
                # Pair each draft with its actual verdict, including the turn that identified the mistake.
                reply = receipt["response"]["choices"][0]["message"]["content"]
                reviewer.extend([exercise, {"role": "assistant", "content": reply}])
                entry["reviews"].append(decision["call"])
        if scopes:
            checks, trace = evidence(case) if evidence else (outcome, receipts)
            for check in notebook_examples(trace, question, answer):
                call = check["call_id"]
                if call not in scopes:
                    continue
                if call in used_checks or not scopes[call].strip():
                    raise ValueError("Each notebook needs a unique call and a verification scope")
                used_checks.add(call)
                observations.append(dict(offset=len(teacher), messages=observed_result(check, scopes[call])))
                teacher.extend(notebook_lesson(check, scopes[call]))
                entry["checks"].append(dict(call_id=call, author=check["role"], scope=scopes[call],
                                            receipts=checks["receipts"]))
    if used_checks != set(scopes):
        raise ValueError("Notebook evidence does not match the selected question and final draft")
    if not sources:
        raise ValueError("No completed teacher lessons")
    edition = dict(format=LESSON_VERSION, parent=manifest.get("lesson_edition"), sources=sources,
                   observed_lessons=observations, selection="explicit" if explicit else "trial",
                   messages=teacher, review_lessons=reviewer)
    if "task_profile" in manifest:
        edition.update(format=TASK_LESSON_VERSION, task_profile=manifest["task_profile"])
    if "environment" in manifest:
        edition["agent_mode"] = manifest["environment"]["mode"]
    return edition
