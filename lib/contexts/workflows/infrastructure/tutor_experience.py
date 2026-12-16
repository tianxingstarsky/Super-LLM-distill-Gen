"""Read a single local author's trajectory without importing teaching examples or executing tools."""
from hashlib import sha256
import json
from pathlib import Path

from .google_reasoning_bank import recorded_episode
from .tutor_dialogue_records import _digest, _read, replay_teacher_case
from .tutor_task_profile import is_geometry_sketch


def tutor_experience(run, case_id):
    """Replay the exact source on both preview and confirmation. A review-only batch has no author."""
    return _replay_delivery(run, case_id, contrast=False)


def tutor_attempts(runs, case_id):
    """Replay the same exercise in separate author runs, including task-specific intermediate drawings."""
    return [_replay_delivery(run, case_id, contrast=True) for run in runs]


def _replay_delivery(run, case_id, *, contrast):
    run = Path(run)
    manifest = _read(run / "manifest.json")
    profile = manifest.get("task_profile")
    cases = [case for case in manifest["cases"] if case["case_id"] == case_id]
    if not profile or (not contrast and is_geometry_sketch(profile)) or len(cases) != 1:
        raise ValueError("Select a unique case from a task-scoped author batch")
    case = cases[0]
    outcome, receipts = replay_teacher_case(run, manifest, case)
    answer = outcome["teacher_work"]
    revision = case.get("revision", {})
    imported = case.get("teacher_work") or revision.get("recheck", {}).get("draft") or revision.get("draft")
    messages = [{"role": "user", "content": case["question"]}]
    if case.get("image"):
        messages[0]["image_reference_sha256"] = _digest(case["image"])
    if imported:
        messages.append({"source": "prior_draft", "content": imported})
    if revision.get("feedback"):
        messages.append({"source": "prior_inspection", "content": revision["feedback"]})
    checks = {review["call"]: review for review in outcome["reviews"]}
    final_call = max((n for n, receipt in enumerate(receipts, 1) if receipt["role"] == "teacher"), default=0)
    last = receipts[final_call - 1]["response"]["choices"][0] if final_call else None
    patches = [review["local_repair"] for review in outcome["reviews"] if "local_repair" in review]
    patched = contrast and any(patch["status"] == "patched" and patch["call"] == final_call for patch in patches)
    complete = (last and last["finish_reason"] == "stop" and last["message"].get("content") == answer
                and not last["message"].get("tool_calls"))
    if (not (complete or patched) or not answer.strip()
            or imported and imported.strip() == answer.strip()):
        raise ValueError("Expected a complete local teacher answer distinct from any imported draft")
    for number, receipt in enumerate(receipts, 1):
        if receipt["role"] == "teacher":
            messages.append(receipt["response"]["choices"][0]["message"])
            if patched and number == final_call:
                # The host applied a verified author edit. The tool call itself is not the final prose.
                messages.append({"source": "applied_geometry_patch", "content": answer})
        if number in checks:
            review = checks[number]
            if "author_feedback" in review:
                messages.append({"source": "fallible_review", "decision": review["decision"],
                                 "feedback": review["author_feedback"]})
            else:
                messages.append({"source": "fallible_review", **review})
        messages.extend({"source": "recorded_tool", "observation": entry}
                        for entry in outcome["observations"] if entry["call"] == number)
    binding = {}
    if contrast:
        binding = {"case_sha256": _digest(case),
                   "delivery_kind": "geometry_sketch" if is_geometry_sketch(profile) else "answer"}
    return {"case_id": case_id, "manifest_sha256": _digest(manifest),
            "answer_sha256": sha256(answer.encode()).hexdigest(), "answer": answer,
            "question": case["question"], "messages": messages,
            "task": profile["id"], "task_version": profile["version"], "profile_sha256": _digest(profile),
            "model": manifest["model"], "receipts": outcome["receipts"], "review_status": outcome["status"],
            **binding}


def tutor_contrast_episode(observation):
    """Keep pre-repair review differences inside each trajectory, outside the shared exercise."""
    episode = recorded_episode(observation)
    context = json.loads(episode["query"])
    earlier = [message for message in context if message.get("source") == "fallible_review"]
    if earlier:
        context = [message for message in context if message.get("source") != "fallible_review"]
        actions = episode["action_list"]
        actions[0] = json.dumps({"prior_recorded_observations": earlier, **json.loads(actions[0])},
                                ensure_ascii=False)
    if episode["tutor_source"]["delivery_kind"] == "geometry_sketch":
        context.append({"source": "task_profile", "delivery": "geometry_sketch"})
        episode["assessment_source"].update(kind="operator_assessed_tutor_sketch", scope="geometry_sketch_only")
    episode["query"] = json.dumps(context, ensure_ascii=False)
    return episode
