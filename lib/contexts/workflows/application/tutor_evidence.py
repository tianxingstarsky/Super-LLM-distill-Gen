"""Arbitrate questionable assessments inside the existing tutor call budget."""
from lib.prompts.workflow_tutor_evidence import (
    CONTESTED, PILOT, STEP_REVIEW_VERSION, VERSION, audit_messages, prefix_messages, revision_focus,
)

from ..domain.tutor_assessment import (
    disputed_passages, first_error, possible_reinterpretation, reference_check, statement_checks,
)
from ..domain.tutor_math_evidence import cited_contradiction, refuted_review_calculation, review_repeats_other_exercise
from lib.prompts.workflow_tutor_production import author_observation
from .tutor_dialogue import _disputed_pass, _review


def prepare_evidence(material, evidence, draft):
    question = material["question"]
    if "reference" in evidence:
        material["independent_reference"] = dict(evidence["reference"])
        material["reference_check"] = reference_check(question, draft, evidence["reference"]["answer"])
    for observation in material["work_unit"]["challenges"]:
        errors = statement_checks(question, observation["observation"], [draft])
        if errors:
            observation["arithmetic_alerts"] = errors


def unsubstantiated_decision(content, candidates):
    """Route an isolated verdict to an evidence check. It cannot stand on its own."""
    label, = candidates
    token = content.strip()
    if token in ("PASS", "REVISE_TEACHER", f"PASS {label}", f"REVISE_TEACHER {label}"):
        return dict(label=label, decision="DEFER", feedback="", unsupported_verdict=token)
    return None


def bind_revision_focus(question, draft, review, *, across_lines=False, natural=False):
    """Keep all allegations on the receipt. Only draft anchors and host checks reach the author."""
    passages = disputed_passages(draft, review.get("model_feedback", review["feedback"]), across_lines=across_lines)
    render = author_observation if natural else revision_focus
    review["author_feedback"] = render(question, passages, review.get("arithmetic_conflicts"))


def _shared_passages(material, review):
    draft, = material["candidate_answers"].values()
    cited = {item["line"] for challenge in material["work_unit"]["challenges"]
             for item in disputed_passages(draft, challenge["observation"])}
    return [item for item in disputed_passages(draft, review["feedback"]) if item["line"] in cited]


def check_earlier_steps(material, review, call, turn, step_count):
    """One blind prefix check may move a finding earlier. It can never clear the whole solution."""
    index = first_error(review, step_count)
    if not index or index < 0 or material["work_unit"]["calls_after_decision"] < 1:
        return review, None
    draft, = material["candidate_answers"].values()
    boundary = f"\n\n[{index}] "
    if draft.count(boundary) != 1:
        return review, None
    prefix = draft.partition(boundary)[0]
    reply, failure = turn("meta_reviewer", prefix_messages(material["question"], prefix), 1)
    if failure:
        return None, failure
    check = _review(reply["content"], material["candidate_answers"], bind_single=True, managed=True)
    audit = dict(initial_call=call, initial_decision=review["decision"], prefix_before=index, status="examined")
    earlier = first_error(dict(check, assessment_audit=audit), index) if check else None
    if earlier is None or statement_checks(material["question"], check["feedback"], [prefix]):
        return dict(review, decision="DEFER", assessment_audit=dict(audit, status="pending")), None
    return dict(review if earlier == -1 else check, assessment_audit=audit), None


def examine_assessment(task, material, review, call, turn, *, indexed, version=VERSION, step_review=None,
                       step_count=None, history=None):
    """Spend at most one remaining call on a contested or unsupported assessment."""
    question = material["question"]
    candidates = material["candidate_answers"]
    errors = statement_checks(question, review["feedback"], list(candidates.values()))
    if (errors and indexed and step_review == STEP_REVIEW_VERSION and review["decision"] == "REVISE_TEACHER"
            and step_count and first_error(review, step_count) is not None):
        draft = candidates[review["label"]]
        rebuttals = [e for e in errors if refuted_review_calculation(e, review["feedback"], draft)]
        if rebuttals:
            review = dict(review, verified_rebuttals=rebuttals)
            errors = [e for e in errors if e not in rebuttals]
    disagreement = (version != PILOT and material.get("reference_check") == "mismatched"
                    and review["decision"] == "PASS")
    disputed = (version in (CONTESTED, VERSION) and not indexed and review["decision"] == "PASS"
                and (_disputed_pass(review) or possible_reinterpretation(review["feedback"])))
    shared = (_shared_passages(material, review) if version == VERSION and not indexed
              and review["decision"] == "PASS" and not errors and not disagreement else [])
    missing_index = (version == VERSION and indexed and step_count
                     and review["decision"] in ("PASS", "REVISE_TEACHER")
                     and first_error(review, step_count) is None)
    if not (errors or review["decision"] == "DEFER" or disagreement or disputed or shared or missing_index):
        return review, None
    available = material["work_unit"]["calls_after_decision"]
    audit = {"initial_call": call, "initial_decision": review["decision"], "arithmetic_alerts": errors}
    if "unsupported_verdict" in review:
        audit["unsupported_verdict"] = review["unsupported_verdict"]
    if disagreement:
        audit["reference_conflict"] = True
    if disputed:
        audit["contested_acceptance"] = True
    if shared:
        audit["independent_lines"] = [item["line"] for item in shared]
    if missing_index:
        audit["missing_index"] = True
    if available < 1:
        review = dict(review, decision="DEFER", assessment_audit=dict(audit, status="pending"))
        return review, None
    messages = audit_messages(question, task, material, review, errors, indexed=indexed,
                              version=version, step_review=step_review, independent_focus=shared, history=history)
    if history and not shared:
        audit["continued_from"] = call
    reply, failure = turn("meta_reviewer", messages, 1)
    if failure:
        return None, failure
    corrected = _review(reply["content"], candidates, bind_single=True, source_review=True, managed=True,
                        wrapped_label=version != PILOT,
                        accept_labeled_revise=version != PILOT and task["revision"].get("accept_labeled_revise", False))
    if (not corrected or corrected["decision"] not in ("PASS", "REVISE_TEACHER", "HOLD_SOURCE", "DEFER")
            or review_repeats_other_exercise(messages, corrected["feedback"], question, candidates,
                                             known_questions=(row["question"] for row in task["examples"]))):
        return None, "invalid_review"
    conflicts = statement_checks(question, corrected["feedback"], [*candidates.values(), review["feedback"]])
    if conflicts and errors and version == VERSION:
        draft = next(iter(candidates.values()))
        quotations = [item for item in conflicts
                      if any(item.get("equation") == alert.get("equation") for alert in errors)
                      and cited_contradiction(item, corrected["feedback"], draft)]
        if quotations:
            audit["cited_contradictions"] = quotations
            conflicts = [item for item in conflicts if item not in quotations]
    if conflicts:
        audit["remaining_alerts"] = conflicts
        corrected["decision"] = "DEFER"
    if version != PILOT and material.get("reference_check") == "mismatched" and corrected["decision"] == "PASS":
        corrected.update(model_decision="PASS", decision="DEFER")
    audit["status"] = "pending" if corrected["decision"] == "DEFER" else "examined"
    corrected["assessment_audit"] = audit
    return corrected, None
