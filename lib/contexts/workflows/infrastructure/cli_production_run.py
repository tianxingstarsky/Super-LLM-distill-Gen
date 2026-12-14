"""Consume finished local JSONL files. Failed infrastructure leaves work pending."""

from __future__ import annotations

import re
import subprocess
import time

import httpx

from lib.contexts.models.contracts import ModelQueueTimeout
from lib.io_utils import atomic_json
from .cli_production_jobs import JobFiles

_UNAVAILABLE = (
    "docker_required",
    "cli_container_failed",
    "cli_environment_probe_failed",
    "ruff_unavailable",
    "Local server",
    "Local tutor",
    "CLI practice requires",
    "configured model is not served",
    "llama-server must expose",
    "native context",
    "generation cap leaves",
    "cli_sandbox_timeout",
    "insufficient_worker_disk",
)


def _publish(store, state, **fields):
    report = dict(store.publish(), status=state, **fields)
    atomic_json(store.root / "summary.json", report)
    return report


def _process(store, execute):
    for key, row in store.pending():
        if (store.root / "stop.request").is_file():
            return
        job = JobFiles(store.root / "jobs" / key)
        atomic_json(store.root / "current.json", {"status": "running", "key": key})
        try:
            if job.usage()["unconfirmed"]:
                record, issues = None, ["unconfirmed_request"]
            else:
                record, issues = execute(job, row)
        except (ValueError, RecursionError) as exc:
            if str(exc).startswith(_UNAVAILABLE):
                raise
            code = str(exc) if re.fullmatch(r"[a-z][a-z_0-9]{1,80}", str(exc)) else "invalid_job_or_response"
            record, issues = None, [code]
        usage = job.usage()
        if usage["unconfirmed"]:
            record, issues = None, ["unconfirmed_request"]
        if "ruff_unavailable" in issues:
            raise ValueError("ruff_unavailable")
        atomic_json(job.directory / "usage.json", usage)
        store.finish(key, record=record, issues=issues, usage=usage)


def _ingest(store, source, seen):
    changed = False
    paths = sorted(source.glob("*.jsonl")) if source.is_dir() else [source]
    for path in paths:
        if path.is_symlink() or not path.is_file():
            continue
        stat = path.stat()
        stamp = (stat.st_size, stat.st_mtime_ns)
        if seen.get(path) != stamp:
            store.ingest(path)
            seen[path] = stamp
            changed = True
    return changed


def _wait(root, seconds):
    for _ in range(seconds):
        if (root / "stop.request").is_file():
            break
        time.sleep(1)


def consume_inbox(store, source, execute, watch_seconds):
    return watch_inbox(store, source, lambda queue: _process(queue, execute), watch_seconds)


def watch_inbox(store, source, process, watch_seconds):
    """A watcher reads atomically delivered files. Reopening a ledger deduplicates old rows."""
    seen = {}
    dirty = True
    delay = 2
    while True:
        try:
            if (store.root / "stop.request").is_file():
                atomic_json(store.root / "current.json", {"status": "stopped"})
                return _publish(store, "stopped")
            if _ingest(store, source, seen) or dirty:
                process(store)
                if (store.root / "stop.request").is_file():
                    continue
                status = "watching" if watch_seconds else "finished"
                report = _publish(store, status)
                atomic_json(store.root / "current.json", {"status": status})
                delay = 2
                dirty = False
            if not watch_seconds:
                return report
            _wait(store.root, watch_seconds)
        except (
            ModelQueueTimeout,
            httpx.HTTPError,
            subprocess.TimeoutExpired,
            OSError,
            ValueError,
        ) as exc:
            if isinstance(exc, ValueError) and not str(exc).startswith(_UNAVAILABLE):
                raise
            state = {"status": "paused", "fault": type(exc).__name__}
            if isinstance(exc, ValueError):
                state["fault"] = str(exc).split(":")[0].splitlines()[0][:80]
            atomic_json(store.root / "current.json", state)
            _publish(store, "paused", fault=state["fault"])
            if not watch_seconds:
                raise ValueError("production_paused") from exc
            dirty = True
            _wait(store.root, delay)
            delay = min(delay * 2, 120)
