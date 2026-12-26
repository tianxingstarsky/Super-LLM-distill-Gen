"""The portable ZIP is self-contained. Never extract paths supplied by an archive."""
from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import re
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile, ZipInfo

from lib.contexts.workflows.contracts import TARGETS, valid_visual_reference
from lib.infrastructure.workflow_store import MAX_FILE_BYTES, read_visual_source
from .archive import fingerprint
from .legacy_training_images import may_have_legacy_images
from ..domain.portable_records import to_portable

FORMAT = "dataforge.training/v1"
ROWS = "records.jsonl"
_HEX = re.compile("[0-9a-f]{64}")
_TYPES = {"cpt": "cpt", "orpo": "preference", "rlaif": "preference", "dpo": "preference"}


def _encode(data):
    return json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")


def _check_counts(counts):
    if (not isinstance(counts, dict) or set(counts) - set(TARGETS)
            or any(type(n) is not int or n < 0 for n in counts.values())):
        raise ValueError("invalid_training_counts")
    if not sum(counts.values()):
        raise ValueError("no_training_rows")


def _row_id(origin, target, number):
    return f"{origin[:16]}/{target}/{number}"


def _compressed(name):
    # Fixed entry timestamps make identical exports repeatable across directories.
    entry = ZipInfo(name)
    entry.compress_type = ZIP_DEFLATED
    return entry


def _native_rows(run, manifest, target, *, trace):
    """Zip admitted rows to their original sources before applying any selection."""
    from itertools import zip_longest
    from .training_sources import iter_source_bindings

    total = manifest["counts"][target]
    name = target + ".jsonl"
    files = manifest["sha256"]
    if total == 0 and name not in files:
        return
    if name not in files:
        raise ValueError("training_view_missing")
    source_hash = hashlib.sha256()
    count = 0
    with (run / "artifacts" / name).open("rb") as source:
        bind = trace or may_have_legacy_images(manifest, target)
        pairs = (zip_longest(source, iter_source_bindings(run, manifest, target)) if bind
                 else ((line, ("", "", None)) for line in source))
        for count, (line, attribution) in enumerate(pairs, 1):
            if line is None or attribution is None:
                raise ValueError("training_view_mismatch")
            source_hash.update(line)
            yield count, line, attribution
    if count != total or source_hash.hexdigest() != files[name]:
        raise ValueError("training_view_mismatch")


def write_portable(path: Path, run: Path, manifest: dict, guard) -> None:
    """Preserve v1 single-run identifiers, including old archives without source ledgers."""
    write_collection(path, [(run, manifest)], fingerprint(manifest), guard, trace=False)


def write_collection(path, releases, origin, guard, *, source_keys=None, trace=True):
    """One stream for all tasks, with stable IDs and only the images of selected rows."""
    images = {}
    checksums = {}
    totals = Counter()
    source_keys = set(source_keys) if source_keys is not None else None
    selected_sources = set()
    included = {}
    partial = False
    with ZipFile(path, "x", ZIP_DEFLATED) as archive:
        rows_hash = hashlib.sha256()
        with archive.open(_compressed(ROWS), "w", force_zip64=True) as out:
            for run, manifest in releases:
                _check_counts(manifest["counts"])
                contributed = 0
                for target in sorted(manifest["counts"]):
                    for count, line, (key, label, image) in _native_rows(run, manifest, target, trace=trace):
                        if source_keys is not None and key not in source_keys:
                            continue
                        selected_sources.add(key)
                        totals[target] += 1
                        contributed += 1
                        try:
                            row = to_portable(target, json.loads(line),
                                              record_id=_row_id(origin, target, totals[target]))
                            if image:
                                image.attach(row)
                            if trace:
                                row.setdefault("metadata", {})["origin"] = {
                                    "run_id": run.name, "line": count, "source_key": key, "source_name": label}
                            guard.check_value(row)
                            data = _encode(row) + b"\n"
                        except (ValueError, KeyError, TypeError) as exc:
                            raise ValueError(f"{run.name[:8]}/{target}.jsonl [{count}] {exc}") from exc
                        for name in row.get("images", []):
                            expected = image.source_sha256 if image else manifest["sha256"].get(name)
                            if not valid_visual_reference(name) or expected != Path(name).stem:
                                raise ValueError("training_image_binding_mismatch")
                            images.setdefault(name, set()).add((run, image))
                        rows_hash.update(data)
                        out.write(data)
                if contributed:
                    included[run.name] = contributed
                    partial |= bool((manifest.get("production") or {}).get("partial_export", False))
        if source_keys is not None and selected_sources != source_keys:
            raise ValueError("training_source_selection_changed")
        counts = dict(totals) if trace else releases[0][1]["counts"]
        _check_counts(counts)
        checksums[ROWS] = rows_hash.hexdigest()
        for name, bindings in sorted(images.items()):
            for run, image in bindings:
                raw = image.read(run) if image else read_visual_source(run / "artifacts", name)
            guard.check_bytes(raw)
            archive.writestr(ZipInfo(name), raw)
            checksums[name] = Path(name).stem
        archive.writestr(_compressed("manifest.json"), _encode({
            "schema": FORMAT, "source_sha256": origin, "counts": counts, "sha256": checksums,
            "partial": partial,
        }))
    return included


class TrainingBundle:
    """Read a checked bundle sequentially. Media bytes are fetched only on demand."""
    def __init__(self, archive: ZipFile):
        self._archive = archive
        names = archive.namelist()
        if (len(set(names)) != len(names) or "manifest.json" not in names or ROWS not in names
                or any(info.flag_bits & 1 for info in archive.infolist())
                or archive.getinfo("manifest.json").file_size > 4096 + len(names) * 256):
            raise ValueError("invalid_training_bundle")
        manifest = json.loads(archive.read("manifest.json"))
        if not isinstance(manifest, dict) or manifest.get("schema") != FORMAT:
            raise ValueError("unsupported_training_bundle")
        checksums = manifest.get("sha256")
        if (not isinstance(checksums, dict) or set(checksums) != set(names) - {"manifest.json"}
                or not isinstance(manifest.get("source_sha256"), str)
                or not _HEX.fullmatch(manifest["source_sha256"])
                or type(manifest.get("partial")) is not bool):
            raise ValueError("invalid_training_bundle")
        _check_counts(manifest.get("counts"))
        for name, expected in checksums.items():
            if not isinstance(expected, str) or not _HEX.fullmatch(expected):
                raise ValueError("invalid_training_bundle")
            if name != ROWS and (not valid_visual_reference(name) or Path(name).stem != expected
                                 or archive.getinfo(name).file_size > MAX_FILE_BYTES):
                raise ValueError("invalid_training_image_reference")
            with archive.open(name) as file:
                if hashlib.file_digest(file, "sha256").hexdigest() != expected:
                    raise ValueError("archive_integrity_error")
        self.manifest = manifest

    def records(self):
        counts = Counter()
        referenced = set()
        expected = self.manifest["counts"]
        with self._archive.open(ROWS) as records:
            for number, line in enumerate(records, 1):
                row = json.loads(line)
                target = row.get("source_target") if isinstance(row, dict) else None
                if not isinstance(target, str) or target not in expected:
                    raise ValueError(f"invalid_training_target [{number}]")
                counts[target] += 1
                images = row.get("images", [])
                if (row.get("id") != _row_id(self.manifest["source_sha256"], target, counts[target])
                        or row.get("type") != _TYPES.get(target, "sft")
                        or not isinstance(images, list)
                        or any(not valid_visual_reference(ref) for ref in images)):
                    raise ValueError(f"invalid_training_record [{number}]")
                referenced.update(images)
                yield row
        if counts != Counter(expected) or referenced != set(self.manifest["sha256"]) - {ROWS}:
            raise ValueError("training_view_mismatch")

    def image(self, name: str) -> bytes:
        if not valid_visual_reference(name) or name not in self.manifest["sha256"]:
            raise ValueError("invalid_training_image_reference")
        raw = self._archive.read(name)
        if hashlib.sha256(raw).hexdigest() != self.manifest["sha256"][name]:
            raise ValueError("archive_integrity_error")
        return raw


@contextmanager
def open_training_bundle(source):
    """Public reader for secondary exporters. Accept a ZIP path or a seekable binary stream."""
    try:
        with ZipFile(source) as archive:
            yield TrainingBundle(archive)
    except (BadZipFile, NotImplementedError, RecursionError) as exc:
        raise ValueError("invalid_training_bundle") from exc
