"""Compose one recorded Agent editor with the existing experience framework."""
from copy import deepcopy

from lib.bootstrap.google_reasoning_bank import google_reasoning_bank_application
from lib.bootstrap.experience_evolution import experience_evolution_application
from lib.contexts.workflows.application.optimize_recorded_agent import OptimizeRecordedAgent
from lib.contexts.workflows.infrastructure.agent_optimization_adapter import RecordedAgentOptimizationAdapter
from lib.contexts.workflows.domain.dialogue import dialogue_digest
from lib.contexts.workflows.domain.reasoning_bank import cumulative_review_base_text, edition_reference
from lib.contexts.workflows.domain.public_experience import initial_experience_text


def freeze_agent_reasoning_memory(experience, *, google=None):
    """Pin adoption once; querying and authoring occur against this fixed version."""
    google = google or google_reasoning_bank_application()
    selected = experience["scopes"]["reasoning"]
    text, reference, projection = selected["text"], None, None
    identifier = google.active().get("scopes", {}).get("reasoning") if selected["enabled"] else None
    if identifier:
        edition = google.repository.get_version(identifier)
        if edition["scope"] != "reasoning":
            raise ValueError("experience_evolution_parent_scope_mismatch")
        reference = edition_reference(edition)
        if text == edition["text"]:
            text = cumulative_review_base_text(edition)
            if text is None:
                text = initial_experience_text("reasoning")
            projection = {"submitted_text_sha256": dialogue_digest(selected["text"]), "base_text_sha256": dialogue_digest(text)}
    body = {"version": 1, "scope": "reasoning", "enabled": selected["enabled"], "text": text,
            "edition_ref": deepcopy(reference), "base_projection": projection}
    return {**body, "sha256": dialogue_digest(body)}


def visual_revision_learning(library, runtime_root, kind, *, model, local_url, context_tokens, max_tokens):
    """Each visual medium gets its own user library. No change to default SFT memory."""
    from pathlib import Path
    from .guided_teacher_feedback import local_teacher_induction
    from lib.contexts.workflows.application.visual_revision import LearnVisualRevisions

    if kind not in {"graphic", "ui", "3d", "character", "svg_motion", "motion_3d"}:
        raise ValueError("visual_revision_kind_required")
    bank = local_teacher_induction(Path(library) / "visual-revisions" / kind, runtime_root, model,
                                   local_url=local_url, context_tokens=context_tokens,
                                   max_tokens=max_tokens, chat_effort="xhigh")
    return LearnVisualRevisions(kind, bank)


def recorded_agent_optimizer(runtime, *, render_directory=None, image=None, study_directory=None, studies=(),
                             frames=(), visual_memory=None):
    """Only an explicit visual handoff can give the editor illustration lessons."""
    examples = ()
    if studies:
        from lib.contexts.workflows.infrastructure.agent_render_advice import visual_study_dialogue
        if not image or study_directory is None:
            raise ValueError("agent_visual_study_requires_frame")
        examples = visual_study_dialogue(study_directory, studies)
    if visual_memory and not image:
        raise ValueError("agent_visual_study_requires_frame")
    return OptimizeRecordedAgent(RecordedAgentOptimizationAdapter(runtime,
        google_reasoning_bank_application(), experience_evolution_application(),
        render_directory=render_directory, image=image, study_messages=examples, frames=frames,
        visual_memory=visual_memory),
        runtime.recipe.get("conversation_reasoning"),
        coaching_version=runtime.recipe.get("agent_edit_coaching", {}).get("version"),
        visual_kind=visual_memory["kind"] if visual_memory else None)


def guide_rendered_agent(unit, *, local_url, model, runtime_root, output, directory, image,
                         artifact_sha256, image_sha256, kind, studies=(), inspection=None, frames=(),
                         render_snapshot=None):
    """Opt-in inspection. Imported files cannot enable a model call or select a local path."""
    from urllib.parse import urlsplit
    from pathlib import Path
    from .guided_answers import _native_slot_pool
    from lib.contexts.workflows.infrastructure.agent_render_advice import inspect_agent_render
    from lib.contexts.workflows.infrastructure.tutor_endpoint import TutorEndpoint
    from lib.contexts.workflows.infrastructure.guided_llama import MIN_CONTEXT, MIN_OUTPUT

    if urlsplit(local_url).hostname not in {"127.0.0.1", "localhost", "::1"}:
        raise ValueError("agent_visual_guide_requires_local_server")
    url = local_url.rstrip("/").removesuffix("/v1")
    endpoint = TutorEndpoint(url, model, None, MIN_OUTPUT, local=True, context=MIN_CONTEXT,
                             pool=_native_slot_pool(Path(runtime_root), url, slots=1))
    endpoint.validate()
    endpoint.configure_output(output)
    return inspect_agent_render(endpoint, unit, directory=directory, image=image, output=output,
                                artifact_sha256=artifact_sha256, image_sha256=image_sha256, kind=kind,
                                studies=studies, inspection=inspection, frames=frames, render_snapshot=render_snapshot)
