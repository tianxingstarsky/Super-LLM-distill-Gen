"""Assemble repeatable, isolated repository trials. Benchmark outputs stay out of production records."""

from __future__ import annotations

from collections import Counter
import json
from pathlib import Path
import time

from filelock import FileLock
import httpx

from lib.contexts.workflows.application.repair_repository import RepairRepository, evaluate_repository
from lib.contexts.workflows.application.repository_learning import (
    propose_repository_lesson, select_repository_lessons,
)
from lib.contexts.workflows.domain.cli_repository import RepositoryDraft
from lib.contexts.workflows.domain.dialogue import dialogue_digest
from lib.contexts.workflows.infrastructure.cli_production_jobs import JobFiles
from lib.contexts.workflows.infrastructure.cli_repository_input import RepositoryPack
from lib.contexts.workflows.infrastructure.cli_repository_lessons import repository_attempts
from lib.io_utils import atomic_json
from lib.prompts.cli_repository import (
    DELIVERY_VERSION, EXPLORATION, FIRST_VERSION, LEARNING_VERSION, MATTS_VERSION, VERSION,
    repository_demonstrations, repository_protocol,
)
from lib.contexts.models.contracts import ModelQueueTimeout
from .cli_practice import local_cli_dialogue, loopback_url
from .experience_evolution import experience_evolution_application


def learn_repository_attempts(*, attempt, evidence, outcome, library, local_url, **options):
    from .guided_teacher_feedback import local_teacher_induction

    bank = local_teacher_induction(
        Path(library), Path(__file__).resolve().parents[2],
        local_url=loopback_url(local_url) + "/v1", chat_effort="xhigh", **options,
    )
    attempts = repository_attempts(attempt)
    source = dict(attempts=attempts, outcome=outcome, evidence=evidence)
    JobFiles(bank.repository.root / "repository-observations").checkpoint(
        dialogue_digest([attempts, outcome, evidence]), source, lambda: source
    )
    proposal = propose_repository_lesson(bank, attempts, outcome=outcome, evidence=evidence)
    return {k: proposal[k] for k in ("id", "status", "upstream_memory_items") if k in proposal}


def _author(pack, job, options, max_calls, protocol, demonstrations, before_request,
            system, tools, resume_draft, capture_draft):
    work = job.directory
    actions = Counter()
    first_edit = None
    errors = 0

    def progress(index, function, observed, draft):
        nonlocal first_edit, errors
        actions[function.get("name") or "unknown"] += 1
        if draft.changes and first_edit is None:
            first_edit = index
        errors += int(bool(observed.get("error")))
        atomic_json(
            work / "progress.json",
            dict(
                call=index,
                action=function.get("name"),
                error=observed.get("error"),
                exit_code=observed.get("exit_code"),
                files=list(draft.changes),
                digest=draft.digest,
                first_edit=first_edit,
                actions=dict(actions),
                tool_errors=errors,
                calls_left=max_calls - index,
            ),
        )

    dialogue = local_cli_dialogue(work / "author", resume=True, **options)
    agent = RepairRepository(
        RepositoryDraft(pack.files, pack.package),
        dialogue=dialogue,
        system=system,
        tools=tools,
        experiment=pack.experiment if protocol != FIRST_VERSION else None,
        reserve_delivery=protocol in (DELIVERY_VERSION, LEARNING_VERSION, VERSION),
        learning=protocol in (LEARNING_VERSION, VERSION),
        recovery=protocol == VERSION,
        runner=pack.runner,
        demonstrations=demonstrations,
        before_request=before_request,
        resume_draft=resume_draft,
        capture_draft=capture_draft,
        public=lambda edits: pack.check("public", edits),
        checkpoint=job.checkpoint,
        progress=progress,
    )
    submission = agent.run(pack.problem, max_calls)
    trace = dict(id=dialogue_digest([pack.digest, dialogue.chain]), **agent.trace)
    atomic_json(work / "trace.json", trace)
    submission["activity"] = dict(
        execution=trace["execution"],
        trace_sha256=dialogue_digest(trace),
        first_edit=first_edit,
        actions=dict(actions),
        tool_errors=errors,
        files=list(submission["edits"]),
        tests=submission["tests"],
        submitted=bool(submission["answer"]),
        protocol=protocol,
    )
    atomic_json(work / "submission.json", submission)
    return submission


def run_repository_task(*, project, dependencies, **options):
    return run_repository_pack(RepositoryPack(project, dependencies), **options)


def run_repository_pack(pack, *, out, max_calls, library=None, lesson=(), before_request=None,
                        exploration=None, resume_draft=None, capture_draft=None, matts_version=MATTS_VERSION,
                        **options):
    work = Path(out).resolve()
    if any(work.is_relative_to(p.resolve()) for p in (pack.source, pack.dependencies, pack.overlay)):
        raise ValueError("repository_output_inside_input")
    job = JobFiles(work)
    with FileLock(str(work / "lock"), timeout=0):
        started = time.monotonic()
        path = work / "inputs.json"
        protocol = json.loads(path.read_bytes())["output"]["protocol"] if path.is_file() else VERSION
        system, tools = repository_protocol(
            protocol, continuing=exploration == "refine" and matts_version == MATTS_VERSION
        )
        if (exploration == "refine") != bool(resume_draft) or (exploration and protocol != VERSION):
            raise ValueError("invalid_repository_exploration")
        if exploration:
            system += "\n\n" + EXPLORATION[exploration]
        learning = protocol in (LEARNING_VERSION, VERSION)
        if lesson and (not library or not learning):
            raise ValueError("repository_lessons_require_library_and_new_run")
        lessons = select_repository_lessons(experience_evolution_application(root=Path(library)), lesson) if lesson else []
        demonstrations = repository_demonstrations(lessons) if learning else []
        manifest = dict(
            pack=pack.digest,
            protocol=protocol,
            prompt=dialogue_digest([system, tools]),
            model=options["model"],
            max_calls=max_calls,
            context_tokens=options["context_tokens"],
            max_tokens=options["max_tokens"],
        )
        if learning:
            manifest.update(lesson_items=lessons, demonstration_sha256=dialogue_digest(demonstrations))
        if exploration:
            manifest["exploration"] = dict(
                version=matts_version, arm=exploration,
                parent=dialogue_digest(resume_draft) if resume_draft else None,
            )
        if not (work / "inputs.json").exists() and any(p.name != "lock" for p in work.iterdir()):
            raise ValueError("repository_output_in_use")
        job.checkpoint("inputs", manifest, lambda: manifest)
        summary = evaluate_repository(
            pack, job, lambda: _author(pack, job, options, max_calls, protocol, demonstrations,
                                      before_request, system, tools, resume_draft, capture_draft)
        )
        summary["invocation_seconds"] = round(time.monotonic() - started, 3)
        atomic_json(work / "summary.json", summary)
        return summary


def run_repository_batch(*, project, out, **settings):
    root = Path(out)
    root.mkdir(parents=True, exist_ok=True)
    with FileLock(str(root / "batch.lock"), timeout=0):
        return _run_batch(project, root, settings)


def _run_batch(project, out, settings):
    projects = [Path(path).resolve() for path in project]
    if len({path.name.casefold() for path in projects}) != len(projects):
        raise ValueError("duplicate_repository_trial_name")
    results = {}
    for path in projects:
        if not path.name:
            raise ValueError("invalid_repository_project")
        try:
            results[path.name] = run_repository_task(project=path, out=Path(out) / path.name, **settings)
        except (OSError, KeyError, ValueError, TypeError, httpx.HTTPError, ModelQueueTimeout) as error:
            results[path.name] = dict(status="blocked", error=type(error).__name__, detail=str(error)[:240])
        atomic_json(Path(out) / "summary.json", results)
    return results
