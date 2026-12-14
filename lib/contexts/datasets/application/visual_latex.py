"""Project one inspected source at a time, keeping attribution outside the conversation."""
from ..domain.visual_latex import checked_region, transcription_pair


def visual_latex_examples(sources, stage_crop):
    for number, source in enumerate(sources, 1):
        try:
            region = checked_region(source)
            evidence = stage_crop(region)
            row = transcription_pair(region, evidence["image"])
            yield dict(region, **evidence), row
        except (OSError, ValueError) as exc:
            raise ValueError(f"Region {number}: {exc}") from exc
