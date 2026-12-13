"""Local Strata chat on the same slot scheduler as guided answers."""
from pathlib import Path
from urllib.parse import urlsplit

from lib.contexts.workflows.infrastructure.guided_llama import MIN_OUTPUT, MIN_CONTEXT
from lib.contexts.workflows.infrastructure.tutor_endpoint import TutorEndpoint
from lib.contexts.workflows.infrastructure.tutor_dialogue_records import run_tutor_batch
from lib.contexts.workflows.infrastructure.tutor_lesson_store import build_tutor_prefix, compare_tutor_reviews
from lib.contexts.workflows.infrastructure.tutor_notebook import make_notebook
from .guided_answers import _native_slot_pool

__all__ = ["tutor_dialogue", "geometry_companion", "build_tutor_prefix", "compare_tutor_reviews", "TutorEndpoint"]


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


def tutor_dialogue(*, input_path, output, prefix, model, local_url, max_calls=None, runtime_root=None,
                   review_mode=None, answers=None, teacher_drafts=None, notebook=False, max_tokens=None,
                   task_profile=None, revise_from=None, agent_environment=None, repair_existing=False):
    if urlsplit(local_url).hostname not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError("The tutor dialogue runs on a local server only")
    if notebook and agent_environment:
        raise ValueError("Use --agent-environment instead of --notebook")
    check = make_notebook() if notebook else None
    url = local_url.rstrip("/").removesuffix("/v1")
    root = Path(runtime_root or Path.cwd())
    endpoint = TutorEndpoint(url, model, None, MIN_OUTPUT, local=True, context=MIN_CONTEXT,
                             pool=_native_slot_pool(root, url, slots=1))
    endpoint.validate()
    endpoint.configure_output(output, max_tokens)
    return run_tutor_batch(endpoint, input_path, output, prefix, max_calls, review_mode=review_mode,
                           answers=answers, teacher_drafts=teacher_drafts, notebook=check,
                           task_profile=task_profile, revise_from=revise_from, environment=agent_environment,
                           notebook_factory=make_notebook, repair_existing=repair_existing)
