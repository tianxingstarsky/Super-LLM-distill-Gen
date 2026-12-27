"""Use the frozen document to select question anchors independently of answer indexing."""

from hashlib import sha256

from lib.infrastructure.workflow_rows import WorkflowRows
from lib.infrastructure.workflow_source_context import ContextPackRows


def validate_branch_source(branch, selection, files):
    if len(files) != 1 or files[0].suffix.lower() not in {".txt", ".md"}:
        raise ValueError("document_branch_requires_text_source")
    branch.prepare(files[0].read_text(encoding="utf-8-sig"), selection["seed"])


def prepare_question_sources(runtime, branch, selection, indexed):
    (source,) = runtime.recipe["sources"]
    content = (runtime.path / "inputs" / source["file"]).read_bytes()
    if sha256(content).hexdigest() != source["sha256"]:
        raise ValueError("source_snapshot_changed")
    scenario = branch.prepare(content.decode("utf-8-sig"), selection["seed"])
    limit = runtime.recipe["max_units"]

    def is_anchor(row):
        if indexed.predicate is not None and not indexed.predicate(row):
            return False
        return row["text"].strip() not in scenario.context_only

    # Reuse the cleaning spool and pack assignments. Don't copy the full text or
    # reload a single embedding just to skip a title when advancing the cursor.
    count = len(indexed)
    if scenario.context_only:
        rows = WorkflowRows(indexed.path, count, predicate=is_anchor)
        count = sum(1 for _ in rows)
    runtime.state["input_summary"].update(
        question_anchors=min(limit, count),
        context_only=len(indexed) - count,
        deferred_anchors=max(count - limit, 0),
    )
    anchors = WorkflowRows(
        indexed.path, min(count, limit), predicate=is_anchor, transform=indexed.transform, limit=limit
    )
    return scenario, ContextPackRows(anchors, indexed.index_path)
