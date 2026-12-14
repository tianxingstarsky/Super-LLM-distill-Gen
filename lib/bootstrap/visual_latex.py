"""Wire the local release, processor and optional training backend."""
from functools import partial

from lib.contexts.datasets.infrastructure.tutor_qwen import qwen_visual_inputs
from lib.contexts.datasets.infrastructure.visual_latex import check_visual_latex_release, write_visual_latex_release
from lib.contexts.training.api import RunVisualLatexSft
from lib.contexts.training.infrastructure.transformers_backend import TransformersTrainingBackend
from lib.contexts.training.infrastructure.visual_latex import prepare_visual_latex


def build_visual_latex(manifest, output, *, assessments=None):
    """Publish an inspected release from local sources, without loading ML packages."""
    readings = None
    if assessments is not None:
        from lib.contexts.workflows.application.paper_recognition import approved_transcripts
        from lib.contexts.workflows.infrastructure.paper_recognition import assessed_readings
        readings = approved_transcripts(assessed_readings(assessments, with_image=True))
    return write_visual_latex_release(manifest, output, readings=readings)


def visual_latex_sft():
    """Construct the use case without loading a processor or starting training."""
    return RunVisualLatexSft(check_visual_latex_release, partial(prepare_visual_latex, encode_pair=qwen_visual_inputs),
                             TransformersTrainingBackend().train)
