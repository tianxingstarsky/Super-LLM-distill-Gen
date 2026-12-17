"""Coordinate live teacher work using a bounded, replayable view of the batch."""
from lib.prompts.workflow_tutor_production import CHECKS, DELIVERY_VERSIONS
from ..domain.guided_answers import number
from ..domain.guided_training_targets import GuidedTargetHeld
from ..domain.tutor_corrections import tutor_math_target


def take_watch(review):
    """Keep an optional routing signal out of repair text and only accept known actions."""
    if not review:
        return
    text, _, last = review["feedback"].rpartition("\n")
    if last.startswith("WATCH ") and last[6:] in CHECKS:
        if not text.strip():
            review.update(decision="DEFER", feedback="")
        else:
            review.update(watch=last[6:], feedback=text.strip())


def initial_progress(total, version):
    state = dict(total=total, completed=0, passed=0, returned=0, repaired=0, calls=0,
                 arithmetic_cases=0, reference_disputes=0, contested_reviews=0, trial=None)
    if version in DELIVERY_VERSIONS:
        state.update(training_ready=0, training_held=0)
    return state


def revision_history(draft, review, profile):
    return dict(earlier_solution=draft, reviewer_observation=review.get("author_feedback", review["feedback"]),
                revision_request=profile["revision"]["author"])


def check_training_delivery(case, receipt, profile, drafts, reviews):
    """Run the actual target projection before closing the unit. Never turn a vote into a label."""
    reference = case.get("reference", {}).get("answer")
    if receipt is None:
        return "no_author_receipt"
    if reference is None or number(reference) is None:
        return "no_numeric_reference"
    history = [revision_history(draft, review, profile)
               for draft, review in zip(drafts, reviews, strict=True)]
    try:
        tutor_math_target(case, history, receipt, reference=reference, provenance={},
                          flexible_result=profile.get("result_binding") == "declared/1", check_products=True)
    except GuidedTargetHeld as error:
        return str(error)
    return "ready"


def complete_assignment(progress, case_id, outcome, parent, version):
    """Only a delivered revision with independent support can coach the next author."""
    reviews = outcome["reviews"]
    returned = [r for r in reviews if r["decision"] == "REVISE_TEACHER"]
    arithmetic = any(r.get("arithmetic_conflicts") for r in returned)
    mismatch = any(r.get("reference_check") == "mismatched" for r in reviews)
    contested = any("assessment_audit" in r or "model_decision" in r for r in reviews)
    passed = outcome["status"] == "review_passed"
    repaired = passed and bool(returned)
    trial = None
    if repaired and reviews[-1].get("reference_check") == "matched" and (arithmetic or mismatch):
        selected = next((r["watch"] for r in reversed(reviews) if r.get("watch")), None)
        check = selected or ("arithmetic" if arithmetic else "target")
        trial = dict(check=check, source=case_id, selected_by="manager" if selected else "evidence",
                     evidence="arithmetic_resolved" if arithmetic else "reference_reconciled")
    after = dict(progress, trial=trial)
    for key, delta in dict(completed=1, passed=passed, returned=bool(returned), repaired=repaired,
                           calls=outcome["calls"], arithmetic_cases=arithmetic,
                           reference_disputes=mismatch, contested_reviews=contested).items():
        after[key] += delta
    if version in DELIVERY_VERSIONS:
        ready = passed and reviews[-1].get("training_check") == "ready"
        after["training_ready"] += int(ready)
        after["training_held"] += int(not ready)
        if not ready:
            after["trial"] = None
    return dict(version=version, parent=parent, before=progress, after=after)
