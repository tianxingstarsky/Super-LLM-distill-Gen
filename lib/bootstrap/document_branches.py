"""Bind installed question designers to the standard document workflow."""

import logging
import re
from functools import lru_cache
from importlib.metadata import entry_points

from lib.contexts.workflows.application.document_branches import DocumentBranch
from lib.contexts.workflows.application.zhouyi.consultations import CONSULTATIONS


@lru_cache(maxsize=1)
def document_branches() -> dict[str, DocumentBranch]:
    registry = {"zhouyi": CONSULTATIONS}
    for plugin in entry_points(group="shujian.document_branches"):
        if plugin.name in registry or not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", plugin.name):
            continue
        try:
            branch = plugin.load()
            if not isinstance(branch, DocumentBranch) or not callable(branch.prepare):
                raise TypeError("document_branch_definition_required")
            registry[plugin.name] = branch
        except Exception:
            logging.getLogger(__name__).exception("Cannot load document branch %s", plugin.name)
    return registry


def resolve_document_branch(options):
    key = options.get("id") if isinstance(options, dict) else None
    if not isinstance(key, str) or key not in document_branches():
        raise ValueError("unknown_document_branch")
    branch = document_branches()[key]
    return branch, branch.selection(key, options)
