"""Construct immutable, explicitly selectable context editions from local tutor receipts."""
from pathlib import Path

from filelock import FileLock

from lib.io_utils import atomic_json
from lib.prompts.workflow_tutor_review import MODEL_REVIEW_PROTOCOLS
from ..application.tutor_lessons import compose_lessons
from ..domain.tutor_comparison_decisions import compare_decisions
from ..domain.tutor_delivery import tutor_instruction_echoes
from ..domain.tutor_reasoning_edits import preview_quote_edit
from .tutor_dialogue_records import _digest, _read, replay_teacher_case


def _reviewed_exchange(run, case_id):
    run = Path(run)
    manifest = _read(run / "manifest.json")
    if (manifest.get("task_profile") or {}).get("teacher_context") != "conversation/1":
        raise ValueError("Expected a text conversation profile")
    case = next((item for item in manifest["cases"] if item["case_id"] == case_id), None)
    if case is None:
        raise ValueError("Unknown tutor exercise")
    outcome, receipts = replay_teacher_case(run, manifest, case)
    if outcome["status"] != "review_passed" or outcome["reviews"][-1]["decision"] != "PASS":
        raise ValueError("Expected a reviewed teacher solution")
    teacher = next((r for r in reversed(receipts) if r["role"] == "teacher"), None)
    if not teacher:
        raise ValueError("Missing teacher generation receipt")
    reply = teacher["response"]["choices"][0]["message"]
    if (reply.get("content") or "").strip() != outcome["teacher_work"].strip():
        raise ValueError("Expected the reviewed author's own final answer")
    return case, teacher, reply


def preview_tutor_reasoning_edit(run, *, case_id):
    """Read-only projection from authenticated receipts. Never publish or overwrite a sample."""
    case, teacher, reply = _reviewed_exchange(run, case_id)
    preview = preview_quote_edit(case["question"], teacher["request"]["messages"], reply)
    return dict(preview, case_id=case_id, teacher_receipt_sha256=_digest(teacher), version="tutor-quote-edit/1")


def prepare_tutor_continuation(run, output, *, case_id):
    """Offer a checked exchange for a new problem only when the trace copied instructions."""
    case, teacher, reply = _reviewed_exchange(run, case_id)
    copies = tutor_instruction_echoes(case["question"], teacher["request"]["messages"], reply)
    edition = None
    if "reasoning_content" in copies and "content" not in copies:
        edition = build_tutor_prefix(run, output, selected=[case_id])["sha256"]
    return {"echoes": copies, "next_prefix_sha256": edition}


def build_tutor_prefix(run, output, *, selected=(), reviews=(), checks=None, scopes=None, false_passes=None):
    run, output = Path(run), Path(output)
    source = _read(run / "manifest.json")
    if source["version"] not in MODEL_REVIEW_PROTOCOLS:
        raise ValueError("Select a model-reviewed single-teacher batch")
    if scopes and not selected:
        raise ValueError("Select the approved solutions for code checks")
    if checks and not scopes:
        raise ValueError("Specify which notebook checks to include with --verify")
    if checks:
        checks = Path(checks)
        archive = _read(checks / "manifest.json")
        if source.get("task_profile") != archive.get("task_profile"):
            raise ValueError("Notebook evidence belongs to a different task profile")
        by_id = {row["case_id"]: row for row in archive["cases"]}

    def evidence(case):
        original = by_id.get(case["case_id"])
        if not original or original["question"] != case["question"] or original.get("image") != case.get("image"):
            return {}, []
        return replay_teacher_case(checks, archive, original)

    edition = compose_lessons(source, selected=set(selected), reviews=set(reviews),
                              scopes=scopes or {}, false_passes=false_passes or {},
                              load=lambda case: replay_teacher_case(run, source, case),
                              evidence=evidence if checks else None)
    edition["source_manifest"] = _digest(source)
    if checks:
        edition["check_manifest"] = _digest(archive)
    edition["sha256"] = _digest(edition)
    output.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(str(output) + ".lock", timeout=0):
        if output.exists():
            if _read(output) != edition:
                raise ValueError("Choose a new filename for a changed tutor edition")
        else:
            atomic_json(output, edition)
    return edition


def _blind_decisions(root, manifest):
    if (manifest.get("teacher_drafts") != 1 or manifest["max_calls"] != 1
            or manifest["version"] not in MODEL_REVIEW_PROTOCOLS):
        raise ValueError("Comparison needs two one-request teacher review batches")
    decisions = {}
    for case in manifest["cases"]:
        key = case["case_id"]
        if key in decisions or not case.get("teacher_work"):
            raise ValueError("Expected distinct case IDs with a frozen draft")
        outcome, receipts = replay_teacher_case(root, manifest, case)
        if len(receipts) != 1 or receipts[0]["role"] != "reviewer":
            raise ValueError("Expected one independent verdict")
        decisions[key] = outcome["reviews"][0]["decision"] if outcome["reviews"] else None
    return decisions


def compare_tutor_reviews(baseline, candidate, labels):
    """Read labels after replay. They must never enter the request that is being measured."""
    base, trial = Path(baseline), Path(candidate)
    left, right = _read(base / "manifest.json"), _read(trial / "manifest.json")
    if any(left.get(key) != right.get(key) for key in ("model", "endpoint", "max_tokens", "review_mode")):
        raise ValueError("Compare the same model, endpoint, mode and output cap")
    if (left.get("task_profile") or {}).get("id") != (right.get("task_profile") or {}).get("id"):
        raise ValueError("Compare the same task family")
    if sorted(left["cases"], key=lambda c: c["case_id"]) != sorted(right["cases"], key=lambda c: c["case_id"]):
        raise ValueError("Compare identical questions and drafts")
    before, after = _blind_decisions(base, left), _blind_decisions(trial, right)
    expected = _read(Path(labels))
    if not isinstance(expected, dict):
        raise ValueError("Use a JSON object with case IDs and expected decisions")
    report = compare_decisions(expected, before, after)
    return dict(report, baseline=before, candidate=after, expected=expected,
                baseline_manifest=_digest(left), candidate_manifest=_digest(right))
