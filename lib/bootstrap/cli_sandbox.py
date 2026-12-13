"""CLI-only composition. A backend check needs no model dependencies."""
from __future__ import annotations

import json
from pathlib import Path

from lib.contexts.workflows.application.run_cli_practice import RunCliPractice, exercise_backend
from lib.contexts.workflows.domain.cli_exercises import EXERCISES
from lib.contexts.workflows.infrastructure.cli_sandbox import CliPracticeSandbox
from lib.io_utils import atomic_json


def run_cli_sandbox(*, out, backend, task, model=None, local_url=None, context_tokens=262144,
                    max_tokens=250000, max_calls=10, coaching=True, write_code=False, request=None,
                    maintenance=False, handover_source=None, inspect_style=None, example=None, checkpoint=None):
    if task not in EXERCISES:
        raise ValueError("unknown_cli_exercise")
    if write_code and not model:
        raise ValueError("write_code_requires_local_model")
    if request is not None and (not model or not request.strip()):
        raise ValueError("custom_request_requires_model_and_text")
    sandbox = CliPracticeSandbox(task, backend, write_code=write_code, handover_source=handover_source)
    directory = Path(out)
    if directory.exists() and not checkpoint:
        raise FileExistsError(directory)
    sandbox.check_environment()
    directory.mkdir(parents=True, exist_ok=bool(checkpoint))
    if model:
        from .cli_practice import local_cli_actor
        actor = local_cli_actor(directory, local_url=local_url, model=model,
                                context_tokens=context_tokens, max_tokens=max_tokens,
                                coaching=coaching, write_code=write_code, maintenance=maintenance, example=example,
                                resume=bool(checkpoint))
        trace, report = RunCliPractice(sandbox, actor, inspect_style=inspect_style, checkpoint=checkpoint).execute(
            f"cli-{task}-{directory.name}", max_calls, request=request)
        if request is not None:
            report["request_origin"] = "supplied"
        report.update(model=model, coaching=coaching, write_code=write_code)
        with (directory / "trace.jsonl").open("w" if checkpoint else "x", encoding="utf-8") as f:
            print(json.dumps(trace, ensure_ascii=False), file=f)
    else:
        report = exercise_backend(sandbox)
    report["task"] = task
    report["module"] = sandbox.exercise["module"]
    # Generated files are inert review artifacts; never import them on the host.
    report["initial_source"] = sandbox.exercise["files"][report["module"]]
    report["final_source"] = sandbox.source
    atomic_json(directory / "report.json", report)
    return report
