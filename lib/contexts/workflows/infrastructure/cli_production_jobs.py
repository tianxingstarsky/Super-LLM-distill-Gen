"""Durable per-stage receipts for isolated jobs, separate from the final SQLite decision."""

import json
import math
from pathlib import Path

from lib.io_utils import atomic_json
from ..domain.dialogue import dialogue_digest


class JobFiles:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)

    def checkpoint(self, name, request, execute):
        path = self.directory / f"{name}.json"
        binding = dialogue_digest(request)
        if path.exists():
            row = json.loads(path.read_bytes())
            if (
                not isinstance(row, dict)
                or row.get("input") != binding
                or "output" not in row
                or dialogue_digest(row["output"]) != row.get("digest")
            ):
                raise ValueError("production_checkpoint_mismatch")
            return row["output"]
        result = execute()
        atomic_json(path, {"input": binding, "output": result, "digest": dialogue_digest(result)})
        return result

    def usage(self):
        usage = {"calls": 0, "total_tokens": 0, "elapsed_seconds": 0.0, "unconfirmed": 0}
        for path in self.directory.glob("*/requests/[0-9]*-*.json"):
            try:
                receipt = json.loads(path.read_bytes())
                if receipt["status"] == "awaiting_capacity":
                    continue
                tokens = receipt["response"]["usage"]["total_tokens"]
                elapsed = receipt["elapsed_seconds"]
                if (
                    receipt["status"] != "complete"
                    or type(tokens) is not int
                    or tokens < 0
                    or not math.isfinite(elapsed)
                    or elapsed < 0
                ):
                    raise ValueError("unconfirmed_usage")
            except (ValueError, TypeError, KeyError, OverflowError, RecursionError):
                usage["unconfirmed"] += 1
            else:
                usage["total_tokens"] += tokens
                usage["elapsed_seconds"] += elapsed
            usage["calls"] += 1
        usage["elapsed_seconds"] = round(usage["elapsed_seconds"], 3)
        return usage


def previous_run(directory, name):
    """No file access is granted by conversation text. A trusted run root is explicit."""
    if not directory or not isinstance(name, str) or not name or name in (".", ".."):
        raise ValueError("invalid_maintenance_run")
    if not all(c.isalnum() or c in ".-_" for c in name):
        raise ValueError("invalid_maintenance_run")
    path = (Path(directory) / name).resolve()
    if path.parent != Path(directory).resolve():
        raise ValueError("invalid_maintenance_run")
    return path
