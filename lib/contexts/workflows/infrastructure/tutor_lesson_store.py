"""Construct immutable, explicitly selectable context editions from local tutor receipts."""
from pathlib import Path

from filelock import FileLock

from lib.io_utils import atomic_json
from lib.prompts.workflow_tutor_review import MODEL_REVIEW_PROTOCOLS
from lib.prompts.workflow_tutor_evidence import VERSIONS as EVIDENCE_VERSIONS
from ..application.tutor_lessons import compose_lessons
from ..application.tutor_production import revision_history
from ..domain.guided_answers import number
from ..domain.guided_training_targets import GuidedTargetHeld
from ..domain.tutor_comparison_decisions import compare_decisions
from ..domain.tutor_corrections import tutor_math_target
from ..domain.tutor_delivery import tutor_instruction_echoes
from ..domain.tutor_reasoning_edits import preview_quote_edit
from .tutor_dialogue_records import _digest, _read, replay_teacher_case


def _reviewed_source(run, case_id, *, replacement_review=None):
    run = Path(run)
    manifest = _read(run / "manifest.json")
    if (manifest.get("task_profile") or {}).get("teacher_context") != "conversation/1":
        raise ValueError("Expected a text conversation profile")
    case = next((item for item in manifest["cases"] if item["case_id"] == case_id), None)
    if case is None:
        raise ValueError("Unknown tutor exercise")
    outcome, receipts = replay_teacher_case(run, manifest, case)
    if replacement_review is not None:
        if manifest.get("work_unit"):
            raise ValueError("A standalone review cannot replace the unit manager's decision")
        if outcome["status"] != "invalid_review" or receipts[-1]["role"] != "reviewer":
            raise ValueError("Only a malformed review can be replaced")
        replacement = Path(replacement_review)
        other = _read(replacement / "manifest.json")
        exercise = next((item for item in other["cases"] if item["case_id"] == case_id), None)
        expected = dict(case_id=case_id, question=case["question"], teacher_work=outcome["teacher_work"])
        if (exercise != expected or other["max_calls"] != 1 or other["model"] != manifest["model"]
                or other["task_profile"] != manifest["task_profile"]
                or other.get("environment") != manifest.get("environment")):
            raise ValueError("Replacement review must bind the original question, draft, model and profile")
        verified, logs = replay_teacher_case(replacement, other, exercise)
        if (verified["status"] != "review_passed" or [log["role"] for log in logs] != ["reviewer"]
                or verified["reviews"][-1]["decision"] != "PASS"):
            raise ValueError("The replacement review did not accept this draft")
        # The first run and its invalid decision remain immutable. Only the offline
        # projection includes the follow-up review and its separate receipt.
        outcome = dict(outcome, reviews=[*outcome["reviews"], verified["reviews"][-1]],
                       replacement_review=dict(manifest=_digest(other), receipts=verified["receipts"]))
    elif outcome["status"] != "review_passed" or outcome["reviews"][-1]["decision"] != "PASS":
        raise ValueError("Expected a reviewed teacher solution")
    teacher = next((r for r in reversed(receipts) if r["role"] == "teacher"), None)
    if not teacher:
        raise ValueError("Missing teacher generation receipt")
    reply = teacher["response"]["choices"][0]["message"]
    if (reply.get("content") or "").strip() != outcome["teacher_work"].strip():
        raise ValueError("Expected the reviewed author's own final answer")
    return manifest, case, outcome, receipts, teacher


def _reviewed_exchange(run, case_id):
    _, case, _, _, teacher = _reviewed_source(run, case_id)
    return case, teacher, teacher["response"]["choices"][0]["message"]


def prepare_tutor_correction(run, *, case_id, question, reference, parent=None):
    """Replay an approved text repair and project only its actual problem-specific context."""
    return _prepare_math_target(run, case_id, question, reference, parent, require_correction=True)


def prepare_tutor_math_target(run, *, case_id, question, reference, parent=None, replacement_review=None):
    """Apply the same numeric and provenance checks to first drafts and corrections."""
    return _prepare_math_target(run, case_id, question, reference, parent,
                                require_correction=False, replacement_review=replacement_review)


def _prepare_math_target(run, case_id, question, reference, parent, *, require_correction, replacement_review=None):
    manifest, case, outcome, receipts, teacher = _reviewed_source(run, case_id, replacement_review=replacement_review)
    profile = manifest["task_profile"]
    imported = bool(case.get("teacher_work"))
    if (case["question"] != question or case.get("image") or (imported and not manifest.get("production_lead"))
            or not profile.get("revision") or (manifest.get("environment") or {}).get("mode") != "text"):
        raise ValueError("Expected the original question of a text-only math task")
    reviews = outcome["reviews"]
    if "reference" in case:
        expected = case["reference"]["answer"]
        if str(reference) != expected and (number(expected) is None or number(reference) != number(expected)):
            raise ValueError("Training reference differs from the frozen reference")
    # Replay authenticates all turns. Only the manager's binding identifies the
    # delivered author message when self-challenges or focused probes intervene.
    if manifest.get("work_unit"):
        previous_call = 0
        for index, review in enumerate(reviews):
            draft = review["draft_call"]
            audit = review.get("assessment_audit")
            first = audit["initial_call"] if audit else review["call"]
            # Call zero is frozen input, never the last receipt or a training answer.
            if imported and index == 0:
                bound = draft == 0 and first > 0 and review["decision"] == "REVISE_TEACHER"
            else:
                bound = previous_call < draft < first and receipts[draft - 1]["role"] == "teacher"
            if (not bound
                    or receipts[first - 1]["role"] != "reviewer"
                    or audit and (audit["status"] != "examined" or review["call"] != first + 1
                                  or receipts[first]["role"] != "meta_reviewer")):
                raise ValueError("Unbound work unit decision")
            previous_call = review["call"]
    elif [r["role"] for r in receipts] != ["teacher", "reviewer"] * len(reviews):
        raise ValueError("Expected consecutive teacher revisions and delivery reviews")
    if any(r["decision"] != "REVISE_TEACHER" for r in reviews[:-1]):
        raise ValueError("Expected consecutive teacher revisions and delivery reviews")
    source = dict(case_binding=_digest(manifest), source_sha256=_digest(case),
                  reference_sha256=_digest(dict(case_id=case_id, question=question, reference=str(reference))),
                  case_archive=f"{case_id}/outcome.json", receipts=outcome["receipts"],
                  answer_receipt=f"{reviews[-1].get('draft_call', len(receipts) - 1):02}-teacher.json")
    if replacement_review is not None:
        source["replacement_review"] = outcome["replacement_review"]
    # A separate follow-up run includes its immediate parent's delivery, not that run's private history.
    history = []
    if prior := case.get("revision"):
        if parent is None:
            raise ValueError("Replaying a follow-up requires its parent run")
        original, exercise, checked, _, _ = _reviewed_source(parent, case_id)
        if (original["model"] != manifest["model"] or original["task_profile"]["id"] != profile["id"]
                or exercise["question"] != question or _digest(original) != prior["parent"]
                or checked["receipts"] != prior["receipts"] or checked["teacher_work"] != prior["draft"]
                or exercise.get("revision") or exercise.get("image") or not prior["feedback"].strip()):
            raise ValueError("Correction does not match the original author and parent receipts")
        source.update(parent_manifest=prior["parent"], parent_receipts=prior["receipts"])
        history.append(dict(earlier_solution=prior["draft"], inspection_feedback=prior["feedback"]))
    elif parent is not None:
        raise ValueError("This case has no parent run")
    for review in reviews[:-1]:
        draft_call = review.get("draft_call", review["call"] - 1)
        draft = (case["teacher_work"] if draft_call == 0 else
                 receipts[draft_call - 1]["response"]["choices"][0]["message"]["content"])
        history.append(revision_history(draft, review, profile))
    if require_correction and not history:
        raise ValueError("A first draft is not a correction")
    # Only actual task turns after the question. Do not pick up revision demonstrations.
    messages = teacher["request"]["messages"]
    start = len(messages) - 2 * len(history)
    if start < 1 or messages[start - 1] != {"role": "user", "content": question}:
        raise ValueError("Cannot locate this problem's correction history")
    for index, step in enumerate(history):
        draft, note = messages[start + 2 * index:start + 2 * index + 2]
        if (draft != {"role": "assistant", "content": step["earlier_solution"]}
                or note.get("name") != "workflow" or note["role"] != "user"):
            raise ValueError("Unbound draft or author feedback")
        step["revision_request"] = profile["revision"]["author"]
    try:
        return tutor_math_target(case, history, teacher, reference=reference, provenance=source,
                                 check_products=manifest.get("work_unit") in EVIDENCE_VERSIONS,
                                 flexible_result=profile.get("result_binding") == "declared/1")
    except GuidedTargetHeld as exc:
        return dict(id=case_id, status="held", reason=str(exc), evidence=source)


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
    adaptive = manifest.get("work_unit") in EVIDENCE_VERSIONS
    challenge = manifest.get("initial_challenge") if adaptive else manifest.get("work_unit")
    roles = ["challenger", "reviewer"] if challenge else ["reviewer"]
    budgets = (len(roles), 2) if adaptive else (len(roles),)
    if (manifest.get("teacher_drafts") != 1 or manifest["max_calls"] not in budgets
            or manifest.get("repair_existing")
            or manifest["version"] not in MODEL_REVIEW_PROTOCOLS):
        raise ValueError("Comparison needs two review-only batches without author revisions")
    decisions = {}
    for case in manifest["cases"]:
        key = case["case_id"]
        if key in decisions or not case.get("teacher_work"):
            raise ValueError("Expected distinct case IDs with a frozen draft")
        outcome, receipts = replay_teacher_case(root, manifest, case)
        actual_roles = [r["role"] for r in receipts]
        allowed = [roles]
        if adaptive and not challenge:
            allowed.append([*roles, "meta_reviewer"])
        if not any(actual_roles == r[:len(receipts)] and (not outcome["reviews"] or actual_roles == r)
                   for r in allowed):
            raise ValueError("Expected one independent verdict")
        decision = outcome["reviews"][0]["decision"] if outcome["reviews"] else None
        decisions[key] = None if decision == "DEFER" or outcome["status"] == "invalid_review" else decision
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
