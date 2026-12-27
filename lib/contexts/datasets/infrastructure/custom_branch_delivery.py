"""Publish final multi-turn text dialogues from custom workflow branches."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterable
from pathlib import Path
from tempfile import TemporaryDirectory

from lib.infrastructure.export_credentials import ExportCredentialGuard
from lib.workspace import is_linked

from ..domain.bailian import project_bailian
from ..domain.portable_records import for_training, to_portable
from .archive import fingerprint
from .bailian_files import BailianFiles


def _project(row: dict) -> tuple[dict, str, int]:
    if (
        not isinstance(row, dict)
        or set(row) != {"id", "branch", "messages", "metadata"}
        or not isinstance(row["metadata"], dict)
        or any(not isinstance(row[k], str) or not row[k].strip() for k in ("id", "branch"))
    ):
        raise ValueError("invalid_branch_record")
    native = to_portable("multiturn", {"messages": row["messages"]}, record_id=row["id"])
    # The upload represents the entire dialogue once. The companion records
    # retain every original reasoning field and the provenance of each branch.
    (item,) = project_bailian(for_training(native), reasoning="answer_only")
    dialogue = [m for m in item["record"]["messages"] if m["role"] != "system"]
    turns = sum(m["role"] == "user" for m in dialogue)
    if item["kind"] != "text" or turns < 2:
        raise ValueError("branch_multiturn_text_required")
    # A new branch, system prompt or trace does not make the same Q&A new.
    identity = fingerprint({"dialogue": [[m["role"], m["content"].strip()] for m in dialogue]})
    return item, identity, turns


def write_branch_dataset(directory: Path, records: Iterable[dict]) -> dict:
    """Atomically deliver a new directory. Invalid or duplicate rows abort the whole batch."""
    directory = Path(directory)
    if directory.exists() or directory.is_symlink():
        raise FileExistsError(directory)
    directory.parent.mkdir(parents=True, exist_ok=True)
    if is_linked(directory.parent):
        raise ValueError("archive_integrity_error")
    guard = ExportCredentialGuard.from_root()
    ids, dialogues = set(), set()
    branches = Counter()
    turns = 0
    with TemporaryDirectory(dir=directory.parent) as temporary:
        ready = Path(temporary) / "ready"
        with (
            BailianFiles(ready, {}.__getitem__) as writer,
            (ready / "records.jsonl").open("x", encoding="utf-8", newline="\n") as originals,
        ):
            for row in records:
                item, identity, count = _project(row)
                key = row["id"].strip()
                if key in ids:
                    raise ValueError("branch_duplicate_id")
                if identity in dialogues:
                    raise ValueError("branch_duplicate_dialogue")
                line = json.dumps(row, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
                guard.check_value(row)
                writer.add([item])
                originals.write(line + "\n")
                ids.add(key)
                dialogues.add(identity)
                branches[row["branch"]] += 1
                turns += count
        if not ids:
            raise ValueError("empty_branch_dataset")
        if len(writer.files) != 1:
            # Do not publish the first shard alone or merge past the platform limit.
            raise ValueError("branch_dataset_requires_sharding")
        (ready / writer.files[0]["name"]).rename(ready / "bailian.jsonl")
        files = []
        for name in ("bailian.jsonl", "records.jsonl"):
            path = ready / name
            guard.check_file(path)
            files.append({"name": name, "rows": len(ids), "bytes": path.stat().st_size})
        ready.rename(directory)
    return {"rows": len(ids), "turns": turns, "branches": dict(branches), "files": files}
