"""Read small release manifests for browsing. Publication always verifies the full files."""
from __future__ import annotations

from lib.contexts.workflows.contracts import TARGETS
from lib.infrastructure.workflow_store import read_json, run_path
from lib.workspace import is_linked
from ..domain.delivery import delivery_manifest_matches
from .archive import fingerprint


def _manifest(run):
    folder = run / "artifacts"
    path = folder / "manifest.json"
    if any(is_linked(p) for p in (run.parent, run, folder, path)):
        raise ValueError("artifact_integrity_error")
    manifest = read_json(path)
    if (not isinstance(manifest, dict) or manifest.get("run_id") != run.name
            or manifest.get("status") != "complete"):
        raise ValueError("incomplete_artifact_manifest")
    counts = manifest.get("counts")
    if (not isinstance(counts, dict) or set(counts) - set(TARGETS)
            or any(type(n) is not int or n < 0 for n in counts.values())):
        raise ValueError("invalid_training_counts")
    return manifest


def training_summary(output, row):
    try:
        manifest = _manifest(run_path(output, row["id"]))
        if delivery_manifest_matches(row, manifest):
            return {"counts": manifest["counts"], "version": fingerprint(manifest),
                    "published_at": manifest.get("created_at")}
    except (OSError, ValueError, TypeError, KeyError):
        pass
    # A broken release must still be reachable on the individual archive page.
    return None


def training_sources(output, run_ids):
    from .training_sources import source_inventory
    result = {}
    for run_id in dict.fromkeys(run_ids):
        run = run_path(output, run_id)
        manifest = _manifest(run)
        result[run_id] = source_inventory(run, manifest)
    return result
