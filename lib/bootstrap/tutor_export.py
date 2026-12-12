"""Connect offline dialogue replay to the dataset writer."""
from lib.contexts.datasets.infrastructure.tutor_release import write_inspection_sheet, write_tutor_dataset
from lib.contexts.workflows.infrastructure.tutor_deliveries import iter_deliveries


def inspect_tutor(runs, code_reports, render_reports=()):
    for facts, *_ in iter_deliveries(runs, code_reports, render_reports):
        yield dict(facts, split="hold", evidence="")


def prepare_inspection(runs, code_reports, render_reports, path):
    write_inspection_sheet(inspect_tutor(runs, code_reports, render_reports), path)


def export_tutor(runs, code_reports, decisions, output, render_reports=()):
    return write_tutor_dataset(iter_deliveries(runs, code_reports, render_reports), decisions, output)
