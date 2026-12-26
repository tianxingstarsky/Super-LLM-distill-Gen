"""Discover installed branches and run them independently of Streamlit rerenders."""
from datetime import datetime, timezone
from functools import lru_cache
from hashlib import sha256
from importlib.metadata import entry_points
import json
import logging
from os.path import lexists
from pathlib import Path
import re
from threading import Event, Thread
from time import monotonic
from uuid import uuid4

from filelock import FileLock, Timeout

from lib.contexts.datasets.infrastructure.custom_branch_delivery import write_branch_dataset
from lib.contexts.workflows.application.custom_branches import WorkflowBranch
from lib.contexts.workflows.application.zhouyi_branch import generate
from lib.contexts.workflows.infrastructure.branch_chat import LocalBranchChat, validate_endpoint
from lib.io_utils import atomic_json
from lib.workspace import is_linked


_LOG = logging.getLogger(__name__)
_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")


@lru_cache(maxsize=1)
def _registry():
    entries = {"zhouyi": WorkflowBranch(
        "周易 · 研读与模拟占例", "以完整《周易》底本生成多轮研读和生活情境对话。占例人物与时间地点为虚构背景。",
        generate, options={"study": True, "model_questions": False, "cases": 128},
        option_labels={"study": "收录全文背诵、经象对读、爻变和卦象比较",
                       "model_questions": "用本地模型拟写背诵追问，答案照录原文", "cases": "模拟占例数"},
        option_ranges={"cases": (0, 128)})}
    # Only installed Python distributions can provide executable code.
    for plugin in entry_points(group="shujian.workflow_branches"):
        if not _ID.fullmatch(plugin.name) or plugin.name in entries:
            _LOG.warning("Ignoring invalid or duplicate branch %s", plugin.name)
            continue
        try:
            extension = plugin.load()
            if not isinstance(extension, WorkflowBranch):
                raise TypeError("branch_definition_required")
            extension.parameters({})
        except Exception:
            _LOG.exception("Cannot load workflow branch %s", plugin.name)
            continue
        entries[plugin.name] = extension
    return entries


def list_branches():
    return [dict(id=key, label=value.label, description=value.description, options=dict(value.options),
                 option_labels=dict(value.option_labels), option_ranges=dict(value.option_ranges))
            for key, value in _registry().items()]


def _definition(key):
    if key not in _registry():
        raise ValueError("branch_unknown")
    return _registry()[key]


def _job(root, job_id):
    if not _ID.fullmatch(job_id):
        raise ValueError("branch_unknown")
    job = Path(root) / "branches" / job_id
    if any(lexists(path) and is_linked(path) for path in (job.parent, job)):
        raise ValueError("branch_invalid_path")
    return job


def _read(path):
    if is_linked(path):
        raise ValueError("branch_invalid_path")
    return json.loads(path.read_text(encoding="utf-8"))


def _stamp():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _state(job):
    state = _read(job / "state.json")
    if state["id"] != job.name:
        raise ValueError("branch_invalid_path")
    if state["status"] in {"running", "queued"}:
        try:
            with FileLock(job / "run.lock", timeout=0):
                state = _read(job / "state.json")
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
            jobs.append(_state(_job(root, path.parent.name)))
        except (OSError, KeyError, ValueError):
            continue
    return sorted(jobs, key=lambda row: row["updated_at"], reverse=True)


def branch_details(root, job_id):
    job = _job(root, job_id)
    state = _state(job)
    latest = job / "latest.json"
    current = job / "checkpoints" / "current.txt"
    live = ""
    if state["status"] == "running" and current.is_file() and not is_linked(current.parent) and not is_linked(current):
        with current.open("rb") as handle:
            handle.seek(max(0, current.stat().st_size - 16384))
            live = handle.read().decode("utf-8", errors="replace")
    files = {}
    if state["status"] == "completed" and not is_linked(job / "delivery"):
        for name in ("bailian.jsonl", "records.jsonl"):
            path = job / "delivery" / name
            if path.is_file() and not is_linked(path):
                files[name] = path
    return dict(state, latest=_read(latest) if latest.is_file() else [], live=live, files=files)


def _execute(job, started):
    try:
        with FileLock(job / "run.lock", timeout=0):
            state = _read(job / "state.json")
            if state["status"] == "completed":
                return
            _produce(job, state, started)
    except Timeout:
        return
    finally:
        started.set()


def _produce(job, state, started):
    def publish(**fields):
        state.update(fields, updated_at=_stamp())
        atomic_json(job / "state.json", state)

    chat = None
    try:
        publish(status="running", error="", rows=0)
        started.set()
        config = _read(job / "recipe.json")
        spec = _definition(state["branch"])
        if is_linked(job / "source.txt") or (lexists(job / "checkpoints") and is_linked(job / "checkpoints")):
            raise ValueError("branch_invalid_path")
        source = (job / "source.txt").read_bytes()
        if config["version"] != spec.version or sha256(source).hexdigest() != config["source_sha256"]:
            raise ValueError("branch_snapshot_changed")
        chat = LocalBranchChat(job / "checkpoints", config["endpoint"], config["model"])

        def progress():
            records = spec.generate(source.decode("utf-8-sig"), seed=config["seed"],
                                    options=spec.parameters(config["options"]), chat=chat)
            count, last_write = 0, 0
            for count, record in enumerate(records, 1):
                yield record
                if count == 1 or monotonic() - last_write >= 0.5:
                    atomic_json(job / "latest.json", record["messages"])
                    publish(rows=count)
                    last_write = monotonic()
            if count and state["rows"] != count:
                atomic_json(job / "latest.json", record["messages"])

        summary = write_branch_dataset(job / "delivery", progress())
        publish(status="completed", rows=summary["rows"], turns=summary["turns"], branches=summary["branches"])
    except Exception as exc:
        _LOG.exception("Branch job failed: %s", job.name)
        error = str(exc) if isinstance(exc, ValueError) and re.fullmatch(r"[a-z0-9_]+", str(exc)) else type(exc).__name__
        publish(status="failed", error=error)
    finally:
        if chat is not None:
            chat.close()


def _start(job):
    started = Event()
    Thread(target=_execute, args=(job, started), daemon=True, name="branch-" + job.name).start()
    started.wait(timeout=3)
    return job.name


def launch_branch(*, root, source: bytes, branch: str, seed: int, options: dict, endpoint: str, model: str):
    spec = _definition(branch)
    options = spec.parameters(options)
    validate_endpoint(endpoint)
    try:
        if not source.decode("utf-8-sig").strip():
            raise ValueError("branch_invalid_text")
    except UnicodeDecodeError as exc:
        raise ValueError("branch_invalid_text") from exc
    job = _job(root, uuid4().hex)
    job.mkdir(parents=True)
    (job / "source.txt").write_bytes(source)
    atomic_json(job / "recipe.json", {"source_sha256": sha256(source).hexdigest(), "version": spec.version,
        "seed": seed, "options": options, "endpoint": endpoint, "model": model})
    atomic_json(job / "state.json", {"id": job.name, "branch": branch, "status": "queued", "rows": 0,
                                    "updated_at": _stamp(), "error": ""})
    return _start(job)


def resume_branch(root, job_id):
    job = _job(root, job_id)
    if _state(job)["status"] not in {"failed", "interrupted"}:
        raise ValueError("branch_not_resumable")
    return _start(job)
