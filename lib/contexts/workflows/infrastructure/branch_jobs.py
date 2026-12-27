"""Files and exclusive worker ownership for standalone text transformations.

Full generation workflows own their own receipts and the global task monitor.
These files are only for direct projections and pre-existing branch jobs.
"""

import json
import logging
import re
from datetime import datetime, timezone
from hashlib import sha256
from os.path import lexists
from pathlib import Path
from uuid import uuid4

from filelock import FileLock, Timeout

from lib.io_utils import atomic_json
from lib.workspace import is_linked

from ..application.custom_branches import generate_records
from .branch_chat import LocalBranchChat, validate_endpoint

_LOG = logging.getLogger(__name__)
_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")


def job_path(root, job_id):
    if not _ID.fullmatch(job_id):
        raise ValueError("branch_unknown")
    job = Path(root) / "branches" / job_id
    if any(lexists(path) and is_linked(path) for path in (job.parent, job)):
        raise ValueError("branch_invalid_path")
    return job


def read_snapshot(path):
    if is_linked(path):
        raise ValueError("branch_invalid_path")
    return json.loads(path.read_text(encoding="utf-8"))


def _stamp():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def read_job_state(job):
    state = read_snapshot(job / "state.json")
    if state["id"] != job.name:
        raise ValueError("branch_invalid_path")
    if state["status"] in {"running", "queued"}:
        try:
            with FileLock(job / "run.lock", timeout=0):
                state = read_snapshot(job / "state.json")
                if state["status"] in {"running", "queued"}:
                    state["status"] = "interrupted"
        except Timeout:
            pass
    return state


def list_branch_jobs(root):
    base = Path(root) / "branches"
    if is_linked(base) or not base.is_dir():
        return []
    jobs = []
    for path in base.glob("*/state.json"):
        try:
            jobs.append(read_job_state(job_path(root, path.parent.name)))
        except (OSError, KeyError, ValueError):
            continue
    return sorted(jobs, key=lambda row: row["updated_at"], reverse=True)


def branch_details(root, job_id):
    job = job_path(root, job_id)
    state = read_job_state(job)
    latest = job / "latest.json"
    current = job / "checkpoints" / "current.txt"
    live = ""
    if (
        state["status"] == "running"
        and current.is_file()
        and not is_linked(current.parent)
        and not is_linked(current)
    ):
        with current.open("rb") as handle:
            handle.seek(max(0, current.stat().st_size - 16384))
            live = handle.read().decode("utf-8", errors="replace")
    files = {}
    if state["status"] == "completed" and not is_linked(job / "delivery"):
        for name in ("bailian.jsonl", "records.jsonl"):
            path = job / "delivery" / name
            if path.is_file() and not is_linked(path):
                files[name] = path
    return dict(state, latest=read_snapshot(latest) if latest.is_file() else [], live=live, files=files)


def run_job(job, started, resolve, deliver):
    try:
        with FileLock(job / "run.lock", timeout=0):
            state = read_snapshot(job / "state.json")
            if state["status"] == "completed":
                return
            _produce(job, state, started, resolve, deliver)
    except Timeout:
        return
    finally:
        started.set()


def _produce(job, state, started, resolve, deliver):
    def publish(**fields):
        state.update(fields, updated_at=_stamp())
        atomic_json(job / "state.json", state)

    chat = None
    try:
        publish(status="running", error="", rows=0)
        started.set()
        config = read_snapshot(job / "recipe.json")
        spec = resolve(state["branch"])
        if is_linked(job / "source.txt") or (lexists(job / "checkpoints") and is_linked(job / "checkpoints")):
            raise ValueError("branch_invalid_path")
        source = (job / "source.txt").read_bytes()
        if config["version"] != spec.version or sha256(source).hexdigest() != config["source_sha256"]:
            raise ValueError("branch_snapshot_changed")
        chat = LocalBranchChat(job / "checkpoints", config["endpoint"], config["model"])

        def update_preview(count, messages):
            atomic_json(job / "latest.json", messages)
            publish(rows=count)

        records = generate_records(spec, source, config, chat, update_preview)
        summary = deliver(job / "delivery", records)
        publish(
            status="completed", rows=summary["rows"], turns=summary["turns"], branches=summary["branches"]
        )
    except Exception as exc:
        _LOG.exception("Branch job failed: %s", job.name)
        error = (
            str(exc)
            if isinstance(exc, ValueError) and re.fullmatch(r"[a-z0-9_]+", str(exc))
            else type(exc).__name__
        )
        publish(status="failed", error=error)
    finally:
        if chat is not None:
            chat.close()


def create_job(*, root, source, branch, seed, options, endpoint, model, spec):
    options = spec.parameters(options)
    validate_endpoint(endpoint)
    try:
        if not source.decode("utf-8-sig").strip():
            raise ValueError("branch_invalid_text")
    except UnicodeDecodeError as exc:
        raise ValueError("branch_invalid_text") from exc
    job = job_path(root, uuid4().hex)
    job.mkdir(parents=True)
    (job / "source.txt").write_bytes(source)
    atomic_json(
        job / "recipe.json",
        {
            "source_sha256": sha256(source).hexdigest(),
            "version": spec.version,
            "seed": seed,
            "options": options,
            "endpoint": endpoint,
            "model": model,
        },
    )
    atomic_json(
        job / "state.json",
        {
            "id": job.name,
            "branch": branch,
            "status": "queued",
            "rows": 0,
            "updated_at": _stamp(),
            "error": "",
        },
    )
    return job


def resumable_job(root, job_id):
    job = job_path(root, job_id)
    if read_job_state(job)["status"] not in {"failed", "interrupted"}:
        raise ValueError("branch_not_resumable")
    return job
