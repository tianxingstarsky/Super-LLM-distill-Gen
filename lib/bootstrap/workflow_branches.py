"""Register branch plugins and assemble the standalone job adapters."""

import logging
import re
from dataclasses import replace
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


def list_document_branches():
    from .document_branches import document_branches

    return {
        key: {"label": branch.label, "description": branch.description}
        for key, branch in document_branches().items()
    }


def document_embeddings_available() -> bool:
    """Check the same local encoder used by the document index, without encoding text."""
    from lib.contexts.workflows.infrastructure.document_embeddings import get_embedder

    return get_embedder() is not None


@lru_cache(maxsize=1)
def _registry():
    entries = {
        "zhouyi": WorkflowBranch(
            "周易 · 原文研读",
            "按完整底本生成全文背诵、经象对读、爻变和卦象比较。旧版占例可从右侧历史任务继续。",
            generate,
            options={"study": True, "model_questions": False, "cases": 0},
            option_labels={
                "model_questions": "用本地模型拟写背诵追问，答案照录原文",
            },
            option_ranges={"cases": (0, 0)},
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


def _saved_definition(key):
    """Only archived version 1 recipes may replay their original consultation count."""
    definition = _definition(key)
    if key == "zhouyi":
        return replace(
            definition, options={**definition.options, "cases": 128}, option_ranges={"cases": (0, 128)}
        )
    return definition


def _execute(job, started):
    run_job(job, started, _saved_definition, write_branch_dataset)


def _start(job):
    started = Event()
    Thread(target=_execute, args=(job, started), daemon=True, name="branch-" + job.name).start()
    started.wait(timeout=3)
    return job.name


def launch_branch(*, root, source: bytes, branch: str, seed: int, options: dict, endpoint: str, model: str):
    spec = _definition(branch)
    if branch == "zhouyi" and not spec.parameters(options)["study"]:
        raise ValueError("branch_invalid_options")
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
