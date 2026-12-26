"""Bind released training rows to their original sources, without exposing audit data."""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import closing
from copy import deepcopy
from functools import lru_cache
from itertools import repeat
import json
from pathlib import Path, PureWindowsPath
import re
from tempfile import SpooledTemporaryFile

from lib.contexts.workflows.contracts import TARGETS
from lib.infrastructure.json_stream import iter_json_records
from lib.infrastructure.workflow_store import digest, read_json
from lib.workspace import is_linked
from ..application.training_views import reviewed_training_views
from .legacy_training_images import LegacyImage, legacy_image_binding, may_have_legacy_images

_UNKNOWN = (digest(["training-source", None]), "未标注来源")
_HASH = re.compile("[a-f0-9]{64}")


def _name(value):
    if not isinstance(value, str):
        return ""
    name = PureWindowsPath(value).name
    return "".join(c for c in name if c.isprintable()).strip()[:240] if name != ".." else ""


def _source(row, sources):
    context = row.get("source_context")
    context = context if isinstance(context, dict) else {}
    source = row.get("source_id") or context.get("source_id") or ""
    if not isinstance(source, str) or context.get("source_id") not in (source, None, ""):
        return _UNKNOWN
    binding = sources.get(source, {})
    name = (_name(binding.get("name")) or _name(row.get("source_name"))
            or _name(context.get("source_name")) or _name(binding.get("file")))
    if not name:
        return _UNKNOWN
    key = source if _HASH.fullmatch(source) else digest(["training-source", source or name])
    return key, name


def _identity(run, targets):
    folder = run / "artifacts"
    if any(is_linked(p) for p in (run.parent, run, folder)):
        raise ValueError("artifact_integrity_error")
    paths = [folder / "manifest.json", run / "recipe.json"]
    for target in targets:
        if target not in TARGETS:
            raise ValueError("invalid_training_counts")
        paths.extend((folder / f"{target}.jsonl", folder / f"{target}.records.json"))
    identity = []
    for path in paths:
        try:
            stat = path.lstat()
        except FileNotFoundError:
            identity.append(None)
            continue
        if is_linked(path) or not path.is_file():
            raise ValueError("artifact_integrity_error")
        identity.append((stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size, stat.st_ino))
    return tuple(identity)


def _scan(run, manifest, target, keys):
    """A late mismatch invalidates the entire join. Only exports need the key sequence."""
    folder = run / "artifacts"
    ledger = folder / f"{target}.records.json"
    if ledger.name not in manifest["sha256"] or not ledger.is_file():
        return {}
    sources = {s["sha256"]: s for s in manifest.get("sources") or ()
               if isinstance(s, dict) and isinstance(s.get("sha256"), str) and s["sha256"]}
    totals = {}
    count = 0
    recipe = read_json(run / "recipe.json") if (run / "recipe.json").is_file() else {}
    if manifest.get("recipe_hash") and digest(recipe) != manifest["recipe_hash"]:
        return {}
    legacy = (keys is not None and may_have_legacy_images(manifest, target)
              and "visual_sft_version" not in recipe and recipe.get("sources") == manifest["sources"]
              and (recipe.get("document_parser") or {}).get("mode") == "vision")
    with closing(iter_json_records(ledger)) as records, (folder / f"{target}.jsonl").open("rb") as native:
        for row in records:
            if row.get("status") != "eligible":
                continue
            views, _ = next(reviewed_training_views(target, [row], recipe, trl=False, paired=False))
            if json.loads(native.readline()) != views["native"]:
                return {}
            key, name = _source(row, sources)
            totals[key] = (name, totals.get(key, (None, 0))[1] + 1)
            count += 1
            if keys is not None:
                image = legacy_image_binding(row, views["native"], sources.get(key)) if legacy else None
                keys.write(bytes.fromhex(key) + (json.dumps(image).encode() if image else b"") + b"\n")
        if native.read(1) or count != manifest["counts"][target]:
            return {}
    return totals


def _totals(run, manifest, target, keys=None):
    total = manifest["counts"][target]
    if type(total) is not int or total < 0:
        raise ValueError("invalid_training_counts")
    if not total:
        return {}
    try:
        result = _scan(run, manifest, target, keys)
    except (ValueError, KeyError, TypeError, AttributeError, IndexError):
        result = {}
    return result or {_UNKNOWN[0]: (_UNKNOWN[1], total)}


def iter_source_bindings(run: Path, manifest: dict, target: str) -> Iterator[tuple[str, str, LegacyImage | None]]:
    """Release per-row bindings only once the entire reviewed ledger matches."""
    identity = _identity(run, [target])
    with SpooledTemporaryFile(max_size=1024 * 1024) as keys:
        totals = _totals(run, manifest, target, keys)
        if _identity(run, [target]) != identity:
            raise ValueError("preview_file_changed")
        if len(totals) == 1 and (_UNKNOWN[0] in totals or not may_have_legacy_images(manifest, target)):
            key, (name, count) = next(iter(totals.items()))
            yield from repeat((key, name, None), count)
            return
        keys.seek(0)
        while raw := keys.read(32):
            key = raw.hex()
            image = keys.readline().rstrip(b"\n")
            yield key, totals[key][0], LegacyImage(*json.loads(image)) if image else None


@lru_cache(maxsize=128)
def _inventory(run, signature, identity):
    manifest = read_json(run / "artifacts" / "manifest.json")
    if digest(manifest) != signature:
        raise ValueError("preview_file_changed")
    sources = {}
    for target in sorted(manifest["counts"]):
        for key, (name, count) in _totals(run, manifest, target).items():
            source = sources.setdefault(key, {"key": key, "name": name, "counts": {}})
            source["counts"][target] = count
    return list(sources.values())


def source_inventory(run: Path, manifest: dict) -> list[dict]:
    """Cache display totals only. Actual exports must recheck the files and read fresh keys."""
    identity = _identity(run, manifest["counts"])
    result = _inventory(run, digest(manifest), identity)
    if _identity(run, manifest["counts"]) != identity:
        raise ValueError("preview_file_changed")
    return deepcopy(result)
