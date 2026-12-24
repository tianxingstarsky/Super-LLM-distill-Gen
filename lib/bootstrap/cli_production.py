"""Compose one local production worker. Recorded conversations never grant tool access."""

from hashlib import sha256
import json
from pathlib import Path

from lib.contexts.workflows.application.cli_revision import measure_delivery
from lib.contexts.workflows.application.measure_cli_maintenance import completed
from lib.contexts.workflows.application.produce_cli_delivery import ProduceCliDelivery, recorded_candidate
from lib.contexts.workflows.domain.agent_execution import valid_agent_call_limit
from lib.contexts.workflows.domain.cli_exercises import EXERCISES, maintenance_project
from lib.contexts.workflows.infrastructure.cli_production_jobs import JobFiles, previous_run
from lib.contexts.workflows.infrastructure.cli_python_probe import probe_delivery, validate_probe
from lib.contexts.workflows.infrastructure.cli_revision_store import read_parent
from lib.contexts.workflows.infrastructure.cli_sandbox import CliPracticeSandbox
from lib.contexts.workflows.infrastructure.cli_style import format_candidate, inspect_style
from .cli_maintenance import check_handover
from .cli_practice import local_delivery_review, loopback_url
from .cli_sandbox import run_cli_sandbox


def _measure(parent, source, answer):
    if "probe" in parent:
        probe = probe_delivery(parent["probe"], source)
        if probe["status"] == "unsupported":
            raise ValueError(probe["reason"])
        return {"probe": probe, "style": inspect_style(source)}
    result = measure_delivery(
        parent,
        source,
        answer,
        style=inspect_style,
        check=lambda code: check_handover(parent["task"], parent["source"], code),
    )
    # The handover began after the original fix. Its comparisons cannot describe the user's input.
    original = CliPracticeSandbox(parent["task"], "linux", write_code=True)
    original.replace_module(source)
    result["comparison"] = original.run("compare")
    return result


class LocalCodeWorker:
    def __init__(self, *, runs, max_calls, **model_options):
        self.runs, self.max_calls, self.model = runs, max_calls, model_options

    def _practice(self, job, row):
        task = row["task"]
        if not isinstance(task, str) or task not in EXERCISES:
            raise ValueError("unsupported_project")
        goal = row.get("request", EXERCISES[task]["task"])
        if not isinstance(goal, str) or not goal.strip():
            raise ValueError("invalid_project_goal")

        def stage(name, request, parent):
            work = JobFiles(job.directory / name)

            def generate():
                report = run_cli_sandbox(
                    out=work.directory,
                    backend="linux",
                    task=task,
                    request=request,
                    maintenance=parent is None,
                    handover_source=parent,
                    write_code=True,
                    coaching=parent is None,
                    max_calls=self.max_calls,
                    inspect_style=inspect_style,
                    checkpoint=work.checkpoint,
                    **self.model,
                )
                if not completed(report):
                    raise ValueError(name + "_incomplete")
                trace = json.loads((work.directory / "trace.jsonl").read_bytes())
                return {"source": report["final_source"], "answer": trace["messages"][-1]["content"]}

            return work.checkpoint("submitted", [task, request, parent], generate)

        first = stage("author", goal, None)
        change = maintenance_project(task, first["source"])["task"]
        second = stage("handover", change, first["source"])
        return dict(
            task=task,
            arm="production",
            version=1,
            module=EXERCISES[task]["module"],
            goals=[goal, change],
            source_sha256=sha256(second["source"].encode()).hexdigest(),
            **second,
        )

    def _candidate(self, job, row):
        if "messages" in row or "probe" in row:
            parent = recorded_candidate(row)
            validate_probe(parent["probe"])
            return parent
        if "run" in row:
            if row.keys() - {"run", "arm", "id"}:
                raise ValueError("ambiguous_maintenance_input")
            path = previous_run(self.runs, row["run"])
            try:
                return read_parent(path, row.get("arm", "coached"))
            except (FileNotFoundError, NotADirectoryError, IsADirectoryError) as exc:
                raise ValueError("missing_maintenance_run") from exc
        if "task" in row and not row.keys() - {"task", "request", "id"}:
            return self._practice(job, row)
        raise ValueError("missing_verifiable_cases")

    def execute(self, job, row):
        parent = job.checkpoint("parent", row, lambda: self._candidate(job, row))

        def review(stage, **request):
            return local_delivery_review(job.directory / stage, resume=True, **self.model, **request)

        return ProduceCliDelivery(
            checkpoint=job.checkpoint, measure=_measure, review=review, format_source=format_candidate
        ).run(parent)


def _recipe(model_options, max_calls, runs):
    from lib.prompts import cli_maintenance
    from lib.contexts.workflows.domain.dialogue import dialogue_digest
    from lib.contexts.workflows.infrastructure.cli_sandbox import IMAGE

    return dict(
        version=2,
        model=model_options,
        max_calls=max_calls,
        image=IMAGE,
        author=cli_maintenance.VERSION,
        reviewer=cli_maintenance.DELIVERY_REVIEW_VERSION,
        runs_digest=dialogue_digest(str(Path(runs).resolve())) if runs else None,
        projects=dialogue_digest(EXERCISES),
    )


def run_production(
    *, input, out, model, local_url, context_tokens, max_tokens, max_calls=10, runs=None, watch_seconds=0
):
    from filelock import FileLock, Timeout

    from lib.contexts.workflows.infrastructure.cli_production_store import ProductionStore
    from lib.contexts.workflows.infrastructure.cli_production_run import consume_inbox
    from lib.io_utils import atomic_json

    if not valid_agent_call_limit(max_calls) or watch_seconds < 0 or not model.strip():
        raise ValueError("invalid_production_settings")
    source, root = Path(input).resolve(), Path(out).resolve()
    if source == root or root in source.parents or not source.exists():
        raise ValueError("separate_production_input_required")
    options = dict(
        model=model, local_url=loopback_url(local_url), context_tokens=context_tokens, max_tokens=max_tokens
    )
    recipe = _recipe(options, max_calls, runs)
    root.mkdir(parents=True, exist_ok=True)
    manifest = root / "manifest.json"
    try:
        with FileLock(str(root / "worker.lock"), timeout=0):
            if manifest.exists():
                if json.loads(manifest.read_bytes()) != recipe:
                    raise ValueError("production_settings_changed")
            elif (root / "queue.sqlite3").exists() or (root / "jobs").exists():
                raise ValueError("missing_production_manifest")
            else:
                atomic_json(manifest, recipe)
            worker = LocalCodeWorker(runs=runs, max_calls=max_calls, **options)
            with ProductionStore(root) as store:
                return consume_inbox(store, source, worker.execute, watch_seconds)
    except Timeout as exc:
        raise ValueError("production_worker_already_running") from exc
