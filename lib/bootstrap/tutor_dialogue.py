"""Local Strata chat on the same slot scheduler as guided answers."""
from pathlib import Path
from urllib.parse import urlsplit

from lib.contexts.workflows.infrastructure.guided_llama import MIN_OUTPUT, MIN_CONTEXT
from lib.contexts.workflows.infrastructure.tutor_endpoint import TutorEndpoint
from lib.contexts.workflows.infrastructure.tutor_supervision import supervise_tutor_archive
from lib.contexts.workflows.infrastructure.tutor_dialogue_records import run_tutor_batch
from lib.contexts.workflows.infrastructure.tutor_calibration import (
    calibrate_reviewer, inspect_review_feedback, inspect_tutor_revisions, read_review_memory, sample_processbench,
    score_review_feedback, score_tutor_benchmark, score_tutor_revisions,
)
from lib.contexts.workflows.infrastructure.tutor_lesson_store import (
    build_tutor_prefix, compare_tutor_reviews, prepare_tutor_continuation, prepare_tutor_correction,
    prepare_tutor_math_target, preview_tutor_reasoning_edit,
)
from lib.contexts.workflows.infrastructure.tutor_notebook import make_notebook
from lib.contexts.workflows.infrastructure.tutor_experience import tutor_attempts, tutor_contrast_episode, tutor_experience
from lib.contexts.workflows.application.tutor_learning import (
    propose_tutor_contrast, propose_tutor_memory, select_tutor_memory, tutor_assessments,
)
from .guided_answers import _native_slot_pool

__all__ = ["tutor_dialogue", "geometry_companion", "build_tutor_prefix", "compare_tutor_reviews", "TutorEndpoint",
           "prepare_tutor_continuation", "prepare_tutor_correction", "prepare_tutor_math_target",
           "preview_tutor_reasoning_edit", "inspect_tutor_revisions", "sample_processbench",
           "score_tutor_benchmark", "score_tutor_revisions", "learn_tutor_revision", "coach_tutor_reviews",
           "inspect_review_feedback", "score_review_feedback", "supervise_tutor_batch",
           "tutor_experience", "learn_tutor_experience", "inspect_tutor_contrast", "learn_tutor_contrast"]


def learn_tutor_experience(run, case_id, *, bank, manifest_sha256, answer_sha256, outcome, evidence, parent_id=None):
    """Propose a candidate using the caller's configured, user-scoped Google ReasoningBank."""
    return propose_tutor_memory(bank, tutor_experience(run, case_id), manifest_sha256=manifest_sha256,
                                answer_sha256=answer_sha256, outcome=outcome, evidence=evidence, parent_id=parent_id)


def learn_tutor_revision(run, case_id, *, form, bank, parent_id=None):
    """Propose one teacher memory only after checking the same independent draft labels."""
    from lib.contexts.workflows.application.tutor_learning import revision_observation
    scores = score_tutor_revisions(run, form)
    observation = revision_observation(form, scores, case_id)
    return learn_tutor_experience(run, case_id, bank=bank, parent_id=parent_id, **observation)


def inspect_tutor_contrast(runs, case_id):
    """Build a blank operator assessment from verified receipts without executing models or tools."""
    return tutor_assessments(tutor_attempts(runs, case_id))


def learn_tutor_contrast(runs, case_id, *, bank, assessments, parent_id=None):
    """Re-authenticate every attempt before requesting one Google MaTTS proposal."""
    return propose_tutor_contrast(bank, tutor_attempts(runs, case_id), assessments,
                                  project=tutor_contrast_episode, parent_id=parent_id)


def geometry_companion(*, run, output, selected, **settings):
    from lib.contexts.workflows.application.tutor_geometry import generate_companion
    from lib.contexts.workflows.infrastructure.tutor_geometry import companion_input, render_companion

    configs = Path(__file__).resolve().parents[2] / "configs"

    def teach(stage, model, source, directory, parent):
        frozen = (directory / "manifest.json").is_file()
        return tutor_dialogue(input_path=source, output=directory, revise_from=parent, notebook=stage == "draw",
                              task_profile=None if frozen else configs / f"tutor-geometry-{stage}.json", model=model, prefix=None,
                              teacher_drafts=1, **settings)

    return generate_companion(run=run, output=output, selected=selected, teach=teach,
                              prepare=companion_input, render=render_companion)


def _local_tutor(model, local_url, output, max_tokens, runtime_root=None):
    if urlsplit(local_url).hostname not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError("The tutor dialogue runs on a local server only")
    root = Path(runtime_root or Path.cwd())
    url = local_url.rstrip("/").removesuffix("/v1")
    endpoint = TutorEndpoint(url, model, None, MIN_OUTPUT, local=True, context=MIN_CONTEXT,
                             pool=_native_slot_pool(root, url, slots=1))
    endpoint.validate()
    endpoint.configure_output(output, max_tokens)
    return endpoint


def supervise_tutor_batch(*, run, control, output, model, local_url, max_tokens=None, max_calls=6,
                          collection=False, references=None, export_index=None, focus=None):
    endpoint = _local_tutor(model, local_url, output, max_tokens)
    return supervise_tutor_archive(run, output, endpoint, control=control, max_calls=max_calls,
                                   collection=collection, references=references, export_index=export_index, focus=focus)


def coach_tutor_reviews(*, runs, rounds, output, model, local_url, parent=None, max_tokens=None, feedback=None,
                        control=None, assessments=None):
    endpoint = _local_tutor(model, local_url, output, max_tokens)
    return calibrate_reviewer(runs, rounds, output, endpoint, parent=parent, feedback=feedback,
                              control=control, assessments=assessments)


def tutor_dialogue(*, input_path, output, prefix, model, local_url, max_calls=None, runtime_root=None,
                   review_mode=None, answers=None, teacher_drafts=None, notebook=False, max_tokens=None,
                   task_profile=None, revise_from=None, agent_environment=None, repair_existing=False,
                   teacher_memory=None, memory_bank=None, self_challenge=False, evidence_review=False, effort=None,
                   verify_prefix=False, focused_steps=False, review_memory=None, review_session=False,
                   production_lead=None, temperature=None, top_p=None):
    if notebook and agent_environment:
        raise ValueError("Use --agent-environment instead of --notebook")
    check = make_notebook() if notebook else None
    calibration = read_review_memory(review_memory) if review_memory else None
    memory = None
    if teacher_memory is not None:
        from .google_reasoning_bank import google_reasoning_bank_application
        bank = memory_bank or google_reasoning_bank_application()
        identifier, number = teacher_memory
        memory = select_tutor_memory(bank.experience.get_version(identifier), int(number))
    endpoint = _local_tutor(model, local_url, output, max_tokens, runtime_root)
    return run_tutor_batch(endpoint, input_path, output, prefix, max_calls, review_mode=review_mode,
                           answers=answers, teacher_drafts=teacher_drafts, notebook=check,
                           task_profile=task_profile, revise_from=revise_from, environment=agent_environment,
                           notebook_factory=make_notebook, repair_existing=repair_existing, teacher_memory=memory,
                           self_challenge=self_challenge, evidence_review=evidence_review, effort=effort,
                           verify_prefix=verify_prefix, focused_steps=focused_steps, review_memory=calibration,
                           review_session=review_session, production_lead=production_lead,
                           temperature=temperature, top_p=top_p)
