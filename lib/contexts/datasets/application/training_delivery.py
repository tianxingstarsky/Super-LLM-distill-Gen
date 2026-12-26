"""Project accepted rows without hiding incompatible records or counting alternate views twice."""
from __future__ import annotations

from collections import Counter
from hashlib import sha256
import json

from ..domain.ark import project_ark
from ..domain.bailian import project_bailian
from ..domain.llamafactory import project_llamafactory
from ..domain.ms_swift import project_ms_swift
from ..domain.portable_records import for_training
from ..domain.trl import project_trl
from ..domain.vertex import project_vertex

_PROJECTORS = {
    "bailian": project_bailian,
    "ark": project_ark,
    "vertex": project_vertex,
    "llamafactory": project_llamafactory,
    "ms-swift": project_ms_swift,
    "trl": project_trl,
}
TRAINING_PLATFORMS = tuple(_PROJECTORS)
_ROW_ERRORS = ("portable_", "platform_", "bailian_", "ark_", "vertex_", "llamafactory_", "swift_", "trl_")


def convert_training_rows(rows, writer, *, target, reasoning, system_policy, note_issue, seen):
    """Deduplicate only identical platform projections across different source objectives."""
    project = _PROJECTORS[target]
    converted = excluded = removed = repeated = 0
    issues = Counter()
    for number, row in enumerate(rows, 1):
        try:
            prepared = for_training(row, system_policy=system_policy)
            items = project(prepared, reasoning=reasoning)
            if not items:
                raise ValueError("platform_no_training_rows")
            selected = []
            keys = []
            for item in items:
                if seen is not None:
                    key = sha256(json.dumps(item, ensure_ascii=False, sort_keys=True,
                                            allow_nan=False).encode("utf-8")).digest()
                    if seen.other_target(key, row["source_target"]):
                        continue
                    keys.append(key)
                selected.append(item)
            if selected:
                writer.add(selected)
        except ValueError as error:
            code = str(error)
            if not code.startswith(_ROW_ERRORS):
                raise
            issues[code] += 1
            note_issue({"line": number, "id": row["id"], "code": code})
            excluded += 1
            continue
        if seen is not None:
            seen.remember(keys, row["source_target"])
        repeated += len(items) - len(selected)
        removed += len(row.get("messages", [])) - len(prepared.get("messages", []))
        converted += 1
    return {"accepted": converted, "excluded": excluded, "issues": dict(issues),
            "removed_system_messages": removed, "duplicate_projections": repeated}
