"""Assemble paired local maintenance trials and isolated revision checks."""
from pathlib import Path
import time

from lib.contexts.workflows.application.measure_cli_maintenance import MeasureCliMaintenance
from lib.contexts.workflows.application.cli_revision import evaluate_revision
from lib.contexts.workflows.application.run_cli_practice import check_submission
from lib.contexts.workflows.domain.cli_exercises import EXERCISES
from lib.contexts.workflows.infrastructure.cli_sandbox import CliPracticeSandbox
from lib.contexts.workflows.infrastructure.cli_style import inspect_style
from lib.contexts.workflows.infrastructure.cli_revision_store import (
    load_approved_example, prepare_pack, proposed_files, read_parent, save_revision,
)
from lib.io_utils import atomic_json
from .cli_sandbox import run_cli_sandbox


def _regression(task, source):
    box = CliPracticeSandbox(task, "linux", write_code=True)
    box.replace_module(source)
    checks = check_submission(box)
    if checks["checks_passed"]:
        checks["profile"] = box.profile_change()
    return checks


def check_handover(task, parent_source, source):
    extension = CliPracticeSandbox(task, "linux", write_code=True, handover_source=parent_source)
    extension.replace_module(source)
    return _regression(task, source), check_submission(extension)


def run_maintenance(*, task, out, model, request=None, approved_example=None, max_calls=10,
                    local_url="http://127.0.0.1:8080",
                    context_tokens=262144, max_tokens=250000):
    if task not in EXERCISES or not model or (request is not None and not request.strip()):
        raise ValueError("invalid_maintenance_trial")
    example = load_approved_example(approved_example, task) if approved_example else None
    root = Path(out)
    root.mkdir(parents=True, exist_ok=False)
    summary = {"version": 1, "task": task, "model": model, "arms": {}}
    if example:
        summary["approved_revision_digest"] = example["revision_digest"]
    for arm in ("control", "coached"):
        def practice(stage, *, arm_root=root / arm, **options):
            return run_cli_sandbox(
                out=arm_root / stage, task=task, model=model, local_url=local_url,
                backend="linux", write_code=True, maintenance=stage == "author",
                max_calls=max_calls, context_tokens=context_tokens, max_tokens=max_tokens,
                inspect_style=inspect_style, example=example if options["coaching"] else None, **options,
            )

        start = time.monotonic()
        trial = MeasureCliMaintenance(practice, lambda source: _regression(task, source), inspect_style)
        result = trial.run(coached=arm == "coached", request=request)
        result["elapsed_seconds"] = round(time.monotonic() - start, 3)
        summary["arms"][arm] = result
        atomic_json(root / "comparison.json", summary)
    return summary


def refine_delivery(*, run, arm, out, candidate=None):
    """Explicit file exchange only. The nominated editor never gets a runtime or private checks."""
    parent = read_parent(run, arm)
    task = parent["task"]
    directory = Path(out)
    if directory.exists():
        raise FileExistsError(directory)
    project = CliPracticeSandbox(task, "linux", write_code=True)
    project.check_environment()
    if candidate is None:
        project.replace_module(parent["source"])
        profile = project.profile_change()
        return prepare_pack(directory, parent, {
            "workload": profile["workload"], "measurement": profile["measurement"],
            "style": inspect_style(parent["source"]),
        })

    def check(source):
        return check_handover(task, parent["source"], source)

    source, answer = proposed_files(candidate, parent)
    review = evaluate_revision(parent, source, answer, check=check, style=inspect_style)
    save_revision(directory, parent, source, answer, review)
    return review
