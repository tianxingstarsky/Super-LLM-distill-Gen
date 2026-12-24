"""Local-only composition for continuous repository trials and queue-scoped experience."""

import json
import re
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from filelock import FileLock, Timeout
import httpx

from lib.contexts.models.contracts import ModelQueueTimeout
from lib.contexts.workflows.application.run_repository_queue import (
    RepositoryStopRequested,
    RunRepositoryQueue,
)
from lib.contexts.workflows.domain.agent_execution import valid_agent_call_limit
from lib.contexts.workflows.domain.dialogue import dialogue_digest
from lib.contexts.workflows.infrastructure.cli_production_jobs import JobFiles
from lib.contexts.workflows.infrastructure.cli_production_run import (
    _UNAVAILABLE,
    watch_inbox,
)
from lib.contexts.workflows.infrastructure.cli_repository_queue import (
    RepositoryQueue,
    load_project,
    replay_failure,
    worker_heartbeat,
)
from lib.contexts.workflows.infrastructure.cli_repository_lessons import repository_contrast_observation
from lib.contexts.workflows.infrastructure.cli_sandbox import CliPracticeSandbox
from lib.contexts.workflows.infrastructure.guided_llama import MIN_CONTEXT, MIN_OUTPUT
from lib.io_utils import atomic_json
from lib.prompts.cli_repository import (
    EVOLUTION_VERSION,
    EXPLORATION,
    FIRST_MATTS_VERSION,
    MATTS_VERSION,
    VERSION,
    repository_demonstrations,
    repository_protocol,
)

from .cli_practice import loopback_url
from .cli_repository import run_repository_pack


class LocalRepositoryWorker:
    def __init__(self, root, projects, dependencies, max_calls, options, min_free_mib,
                 matts_version=MATTS_VERSION):
        self.root = root
        self.projects = projects
        self.dependencies = dependencies
        self.max_calls = max_calls
        self.options = options
        self.library = root / "library"
        self.min_free = min_free_mib << 20
        self.matts_version = matts_version

    def bank(self):
        from .guided_teacher_feedback import local_teacher_induction

        # The bank's gateway reserves the requested output before admission. Leave
        # room for the complete batch of action traces, unlike the sliding author cap.
        capacity = min(self.options["max_tokens"], self.options["context_tokens"] // 2)
        return local_teacher_induction(
            self.library,
            Path(__file__).resolve().parents[2],
            chat_effort="xhigh",
            **{
                **self.options,
                "local_url": self.options["local_url"] + "/v1",
                "max_tokens": capacity,
            },
        )

    def check_model(self):
        # Reserve observations only once the configured native server is back.
        response = httpx.get(
            self.options["local_url"] + "/v1/models",
            timeout=10,
            trust_env=False,
            follow_redirects=False,
        )
        response.raise_for_status()
        if self.options["model"] not in {row["id"] for row in response.json()["data"]}:
            raise ValueError("configured model is not served by llama-server")

    def progress(self, status, **fields):
        atomic_json(
            self.root / "current.json",
            dict(status=status, at=datetime.now(timezone.utc).isoformat(), **fields),
        )

    def stopping(self):
        if (self.root / "stop.request").is_file():
            return True
        if shutil.disk_usage(self.root).free < self.min_free:
            raise ValueError("insufficient_worker_disk")
        return False

    def before_request(self, index):
        if self.stopping():
            raise RepositoryStopRequested()

    def note_failure(self, phase, error, *, key=None, cycle=None):
        directory = (
            self.root / "jobs" / key if key else self.root / "cycles" / str(cycle)
        )
        directory.mkdir(parents=True, exist_ok=True)
        atomic_json(
            directory / f"{phase}-error.json",
            dict(kind=type(error).__name__, detail=str(error)[:400]),
        )

    def record_proposal(self, cycle, lessons):
        directory = self.root / "cycles" / str(cycle["id"])
        atomic_json(directory / "policy.json", {"protocol": EVOLUTION_VERSION})
        JobFiles(directory).checkpoint("proposal", cycle, lambda: lessons)

    def job_error(self, key, phase, error):
        if (
            phase == "control"
            and isinstance(error, ValueError)
            and str(error).startswith(("cli_container_failed", "cli_sandbox_timeout"))
        ):
            # Distinguish an unhealthy Docker service from a bad pack on a healthy host.
            CliPracticeSandbox("pagination", "linux").check_environment()
            self.note_failure(phase, error, key=key)
            return "repository_sandbox_failed"
        unavailable = (
            isinstance(
                error, (ModelQueueTimeout, httpx.HTTPError, subprocess.TimeoutExpired)
            )
            or (isinstance(error, ValueError) and str(error).startswith(_UNAVAILABLE))
            or (
                isinstance(error, OSError)
                and not isinstance(error, (FileNotFoundError, NotADirectoryError))
            )
        )
        # A shadow evaluation has no authority to keep a completed incumbent pending.
        if phase == "control" and unavailable:
            raise error
        self.note_failure(phase, error, key=key)
        if unavailable:
            return "trial_unavailable"
        if isinstance(error, ValueError) and re.fullmatch(
            r"[a-z][a-z_0-9]{1,80}", str(error)
        ):
            return str(error)
        return "invalid_repository_job_or_response"

    def load(self, row):
        return load_project(self.projects, self.dependencies, row)

    def run(self, key, pack, arm, lessons, **exploration):
        self.progress(arm, key=key, lessons=lessons)
        job = JobFiles(self.root / "jobs" / key / arm)
        if job.usage()["unconfirmed"]:
            raise ValueError("unconfirmed_request")
        summary = run_repository_pack(
            pack,
            out=job.directory,
            library=self.library,
            lesson=lessons,
            max_calls=self.max_calls,
            before_request=self.before_request,
            matts_version=self.matts_version,
            **exploration,
            **self.options,
        )
        manifest = json.loads((job.directory / "inputs.json").read_bytes())["output"]
        return dict(
            issue=dialogue_digest(pack.problem), manifest=manifest, summary=summary
        )

    def failure(self, key, control):
        return replay_failure(self.root / "jobs" / key / "control", control["summary"])

    def contrast(self, key, attempts):
        directory = self.root / "jobs" / key
        return repository_contrast_observation([directory / name for name in attempts])

    def record_selection(self, key, **selection):
        atomic_json(self.root / "jobs" / key / "selection.json", selection)


def run_repository_worker(
    *,
    inbox,
    projects,
    dependencies,
    out,
    model,
    local_url,
    context_tokens,
    max_tokens,
    max_calls=64,
    watch_seconds=0,
    evolve_after=3,
    trial_size=3,
    history=(),
    matts="off",
    contrast_history=(),
    min_free_mib=1024,
):
    if not (
        model.strip()
        and valid_agent_call_limit(max_calls)
        and 0 <= watch_seconds <= 3600
        and MIN_OUTPUT <= max_tokens < context_tokens
        and (evolve_after == 0 or 2 <= evolve_after <= 32)
        and 2 <= trial_size <= 100
        and matts in ("off", "adaptive", "parallel", "sequential", "both")
        and (not contrast_history or evolve_after)
        and context_tokens >= MIN_CONTEXT
        and min_free_mib >= 0
    ):
        raise ValueError("invalid_repository_worker_settings")
    source, projects, dependencies, root = [
        Path(item).resolve() for item in (inbox, projects, dependencies, out)
    ]
    inputs = (source, projects, dependencies)
    if any(not p.is_dir() for p in inputs) or any(
        a.is_relative_to(b) or b.is_relative_to(a)
        for i, a in enumerate(inputs)
        for b in (*inputs[i + 1 :], root)
    ):
        raise ValueError("separate_repository_directories_required")
    options = dict(
        local_url=loopback_url(local_url),
        model=model,
        context_tokens=context_tokens,
        max_tokens=max_tokens,
    )
    recipe = dict(
        version=1,
        protocol=VERSION,
        prompt=dialogue_digest(
            [repository_protocol(VERSION), repository_demonstrations([])]
        ),
        roots=dialogue_digest(list(map(str, inputs))),
        model=options,
        max_calls=max_calls,
        evolve_after=evolve_after,
        trial_size=trial_size,
    )
    root.mkdir(parents=True, exist_ok=True)
    try:
        with FileLock(str(root / "worker.lock"), timeout=0):
            path = root / "manifest.json"
            if not path.exists() and any(
                p.name != "worker.lock" for p in root.iterdir()
            ):
                raise ValueError("missing_repository_worker_manifest")
            version = MATTS_VERSION
            if matts != "off":
                if path.exists():
                    frozen = json.loads(path.read_bytes())["output"].get("exploration", {})
                    if frozen.get("version") == FIRST_MATTS_VERSION:
                        version = FIRST_MATTS_VERSION
                prompts = EXPLORATION if version == FIRST_MATTS_VERSION else [
                    EXPLORATION, repository_protocol(VERSION, continuing=True)
                ]
                recipe["exploration"] = dict(mode=matts, version=version, prompt=dialogue_digest(prompts))
            JobFiles(root).checkpoint("manifest", recipe, lambda: recipe)
            worker = LocalRepositoryWorker(
                root, projects, dependencies, max_calls, options, min_free_mib, version
            )
            service = RunRepositoryQueue(
                worker=worker, evolve_after=evolve_after, trial_size=trial_size, matts=matts
            )
            with RepositoryQueue(root) as store:
                store.initialize()
                store.recover_learning()
                with store.db:
                    for directories in contrast_history:
                        observation = repository_contrast_observation(directories)
                        if not observation:
                            raise ValueError("unverified_repository_contrast")
                        store.remember(observation)
                    for directory in history:
                        failure = replay_failure(directory)
                        if not failure:
                            raise ValueError("unverified_repository_failure")
                        store.remember(failure)
                with worker_heartbeat(root):
                    return watch_inbox(store, source, service.process, watch_seconds)
    except Timeout as exc:
        raise ValueError("production_worker_already_running") from exc
