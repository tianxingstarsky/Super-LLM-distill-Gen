"""Project accepted rows without hiding incompatible records or counting alternate views twice."""
from __future__ import annotations

from collections import Counter
from hashlib import sha256
import json

from ..domain.bailian import project_bailian
from ..domain.portable_records import for_training


def convert_training_rows(rows, writer, *, reasoning, system_policy, note_issue, seen):
    """Deduplicate only identical platform projections across different source objectives."""
    converted = excluded = removed = repeated = 0
    issues = Counter()
    for number, row in enumerate(rows, 1):
        try:
            prepared = for_training(row, system_policy=system_policy)
            items = project_bailian(prepared, reasoning=reasoning)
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
            if not code.startswith(("bailian_", "portable_")):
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
