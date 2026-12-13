"""Read a single local author's trajectory without importing teaching examples or executing tools."""
from hashlib import sha256
from pathlib import Path

from .tutor_dialogue_records import _digest, _read, replay_teacher_case
from .tutor_task_profile import is_geometry_sketch


def tutor_experience(run, case_id):
    """Replay the exact source on both preview and confirmation. A review-only batch has no author."""
    run = Path(run)
    manifest = _read(run / "manifest.json")
    profile = manifest.get("task_profile")
    cases = [case for case in manifest["cases"] if case["case_id"] == case_id]
    if not profile or is_geometry_sketch(profile) or len(cases) != 1:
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
    last = None
    for number, receipt in enumerate(receipts, 1):
        if receipt["role"] == "teacher":
            last = receipt["response"]["choices"][0]
            messages.append(last["message"])
        if number in checks:
            messages.append({"source": "fallible_review", **checks[number]})
        messages.extend({"source": "recorded_tool", "observation": entry}
                        for entry in outcome["observations"] if entry["call"] == number)
    if (not last or last["finish_reason"] != "stop" or not answer.strip()
            or last["message"].get("content") != answer or last["message"].get("tool_calls")
            or imported and imported.strip() == answer.strip()):
        raise ValueError("Expected a complete local teacher answer distinct from any imported draft")
    return {"case_id": case_id, "manifest_sha256": _digest(manifest),
            "answer_sha256": sha256(answer.encode()).hexdigest(), "answer": answer,
            "question": case["question"], "messages": messages,
            "task": profile["id"], "task_version": profile["version"], "profile_sha256": _digest(profile),
            "model": manifest["model"], "receipts": outcome["receipts"], "review_status": outcome["status"]}
