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


def write_portable(path: Path, run: Path, manifest: dict, guard) -> None:
    """Read only native, admitted rows. TRL/paired views and audit ledgers are not extra examples."""
    counts = manifest["counts"]
    _check_counts(counts)
    origin = fingerprint(manifest)
    files = manifest["sha256"]
    folder = run / "artifacts"
    images = set()
    checksums = {}
    with ZipFile(path, "x", ZIP_DEFLATED) as archive:
        rows_hash = hashlib.sha256()
        with archive.open(_compressed(ROWS), "w", force_zip64=True) as out:
            for target, total in sorted(counts.items()):
                name = target + ".jsonl"
                if total == 0 and name not in files:
                    continue
                if name not in files:
                    raise ValueError("training_view_missing")
                count = 0
                source_hash = hashlib.sha256()
                with (folder / name).open("rb") as source:
                    for count, line in enumerate(source, 1):
                        source_hash.update(line)
                        try:
                            row = to_portable(target, json.loads(line), record_id=_row_id(origin, target, count))
                            guard.check_value(row)
                            data = _encode(row) + b"\n"
                        except (ValueError, KeyError, TypeError) as exc:
                            raise ValueError(f"{name} [{count}] {exc}") from exc
                        images.update(row.get("images", []))
                        rows_hash.update(data)
                        out.write(data)
                if count != total or source_hash.hexdigest() != files[name]:
                    raise ValueError("training_view_mismatch")
        checksums[ROWS] = rows_hash.hexdigest()
        for name in sorted(images):
            if not valid_visual_reference(name) or files.get(name) != Path(name).stem:
                raise ValueError("training_image_binding_mismatch")
            raw = read_visual_source(folder, name)
            guard.check_bytes(raw)
            archive.writestr(ZipInfo(name), raw)
            checksums[name] = files[name]
        archive.writestr(_compressed("manifest.json"), _encode({
            "schema": FORMAT, "source_sha256": origin, "counts": counts, "sha256": checksums,
            "partial": (manifest.get("production") or {}).get("partial_export", False),
        }))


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
