"""Connect offline dialogue replay to the dataset writer."""
from lib.contexts.datasets.infrastructure.tutor_release import write_inspection_sheet, write_tutor_dataset
from lib.contexts.datasets.infrastructure.tutor_qwen import iter_tutor_batches
from lib.contexts.workflows.infrastructure.tutor_deliveries import iter_deliveries


def inspect_tutor(runs, code_reports, render_reports=(), *, geometry_companion=None):
    for facts, *_ in iter_deliveries(runs, code_reports, render_reports, geometry_companion=geometry_companion):
        yield dict(facts, split="hold", evidence="")


def prepare_inspection(runs, code_reports, render_reports, path, *, geometry_companion=None):
    write_inspection_sheet(inspect_tutor(runs, code_reports, render_reports, geometry_companion=geometry_companion), path)


def export_tutor(runs, code_reports, decisions, output, render_reports=(), *, geometry_companion=None):
    deliveries = iter_deliveries(runs, code_reports, render_reports, geometry_companion=geometry_companion)
    return write_tutor_dataset(deliveries, decisions, output)


def qwen35_tutor_batches(directory, model_directory, *, length_bands=None, on_target=None):
    """Load the local template and vision processor only. No weights or optimizer."""
    from transformers import AutoProcessor

    processor = AutoProcessor.from_pretrained(model_directory, local_files_only=True)
    yield from iter_tutor_batches(directory, processor, length_bands=length_bands, on_target=on_target)
