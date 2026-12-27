"""Register branch plugins and assemble the standalone job adapters."""

import logging
import re
from functools import lru_cache
from importlib.metadata import entry_points
from threading import Event, Thread

from lib.contexts.datasets.infrastructure.custom_branch_delivery import (
    write_branch_dataset,
)
from lib.contexts.workflows.application.custom_branches import WorkflowBranch
from lib.contexts.workflows.application.zhouyi_branch import generate
from lib.contexts.workflows.infrastructure.branch_jobs import (
    branch_details as branch_details,
)
from lib.contexts.workflows.infrastructure.branch_jobs import (
    create_job,
    resumable_job,
    run_job,
)
from lib.contexts.workflows.infrastructure.branch_jobs import (
    list_branch_jobs as list_branch_jobs,
)

_LOG = logging.getLogger(__name__)
_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")


@lru_cache(maxsize=1)
def _registry():
    entries = {
        "zhouyi": WorkflowBranch(
            "周易 · 研读与模拟占例",
            "以完整《周易》底本生成多轮研读和生活情境对话。占例人物与时间地点为虚构背景。",
            generate,
            options={"study": True, "model_questions": False, "cases": 128},
            option_labels={
                "study": "收录全文背诵、经象对读、爻变和卦象比较",
                "model_questions": "用本地模型拟写背诵追问，答案照录原文",
                "cases": "模拟占例数",
            },
            option_ranges={"cases": (0, 128)},
        )
    }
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
    return [
        dict(
            id=key,
            label=value.label,
            description=value.description,
            options=dict(value.options),
            option_labels=dict(value.option_labels),
            option_ranges=dict(value.option_ranges),
        )
        for key, value in _registry().items()
    ]


def _definition(key):
    if key not in _registry():
        raise ValueError("branch_unknown")
    return _registry()[key]


def _execute(job, started):
    run_job(job, started, _definition, write_branch_dataset)


def _start(job):
    started = Event()
    Thread(target=_execute, args=(job, started), daemon=True, name="branch-" + job.name).start()
    started.wait(timeout=3)
    return job.name


def launch_branch(*, root, source: bytes, branch: str, seed: int, options: dict, endpoint: str, model: str):
    spec = _definition(branch)
    job = create_job(
        root=root,
        source=source,
        branch=branch,
        seed=seed,
        options=options,
        endpoint=endpoint,
        model=model,
        spec=spec,
    )
    return _start(job)


def resume_branch(root, job_id):
    return _start(resumable_job(root, job_id))
