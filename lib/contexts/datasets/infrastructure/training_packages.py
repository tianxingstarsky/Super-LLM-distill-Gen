"""Local publication of immutable, transportable training data and platform-specific copies."""
from __future__ import annotations

from contextlib import closing
import hashlib
import json
from pathlib import Path
import re
import sqlite3
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from filelock import FileLock

from lib.infrastructure.export_credentials import ExportCredentialGuard
from lib.infrastructure.workflow_store import file_hash, run_path
from lib.workspace import is_linked
from ..application.training_delivery import TRAINING_PLATFORMS, convert_training_rows
from ..domain.bailian import BAILIAN_KINDS
from .archive import fingerprint, verified_archive_bytes, verified_training_source
from .platform_files import platform_files
from .portable_archive import FORMAT, open_training_bundle, write_collection, write_portable

_REPORT = "conversion.json"


class _Seen:
    """Disk-backed index for workflows exporting the same pair as DPO, ORPO and RLAIF."""
    def __init__(self, db):
        self.db = db
        db.execute("CREATE TABLE seen (hash BLOB PRIMARY KEY, target TEXT) WITHOUT ROWID")

    def other_target(self, key, target):
        return self.db.execute("SELECT 1 FROM seen WHERE hash=? AND target<>?", (key, target)).fetchone()

    def remember(self, keys, target):
        self.db.executemany("INSERT OR IGNORE INTO seen VALUES (?, ?)", ((key, target) for key in keys))


def _file(folder, info):
    path = folder / info["name"]
    return {**info, "bytes": path.stat().st_size, "sha256": file_hash(path)}


def _check_file(folder, info, guard):
    name = info["name"]
    if not isinstance(name, str) or not re.fullmatch(r"[\w-]+\.(?:jsonl|zip|json)", name, re.ASCII):
        raise ValueError("invalid_training_filename")
    path = folder / name
    if is_linked(path) or not path.is_file() or file_hash(path) != info["sha256"]:
        raise ValueError("archive_integrity_error")
    guard.check_file(path)
    return path


def _publish(base, config, guard, build):
    """Publish a directory atomically. A previous version is never overwritten."""
    key = fingerprint(config)[:32]
    base.mkdir(exist_ok=True, parents=True)
    if is_linked(base):
        raise ValueError("archive_integrity_error")
    destination = base / key
    with FileLock(str(base / f"{key}.lock")):
        cached = destination.exists()
        if not cached:
            with TemporaryDirectory(dir=base) as temp:
                folder = Path(temp) / "ready"
                folder.mkdir()
                result = build(folder)
                result.update(config)
                for file in result["files"]:
                    guard.check_file(folder / file["name"])
                (folder / _REPORT).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
                folder.rename(destination)
        receipt = destination / _REPORT
        if is_linked(destination) or is_linked(receipt):
            raise ValueError("archive_integrity_error")
        result = json.loads(receipt.read_text(encoding="utf-8"))
        if any(result.get(name) != value for name, value in config.items()):
            raise ValueError("archive_integrity_error")
        if cached:
            for info in result["files"]:
                _check_file(destination, info, guard)
        result["report"] = _file(destination, {"name": _REPORT, "kind": "report"})
        result.update(key=key, directory=str(destination.resolve()))
        return result


def _portable(base, runs, guard, source_keys, expected_versions):
    releases = [(run, verified_training_source(run)) for run in runs]
    releases.sort(key=lambda item: (str(item[1].get("created_at") or ""), item[0].name))
    versions = {run.name: fingerprint(manifest) for run, manifest in releases}
    if expected_versions is not None and versions != expected_versions:
        raise ValueError("archive_source_changed")
    collection = len(runs) > 1 or source_keys is not None
    selection = {"releases": versions, "source_keys": source_keys}
    origin = fingerprint(selection) if collection else versions[runs[0].name]
    name = f"training-{origin[:12]}.zip"

    def build(folder):
        path = folder / name
        summary = {}
        if collection:
            summary["run_counts"] = write_collection(path, releases, origin, guard, source_keys=source_keys)
        else:
            write_portable(path, *releases[0], guard)
        with open_training_bundle(path) as dataset:
            total = sum(1 for _ in dataset.records())
            images = len(dataset.manifest["sha256"]) - 1
        return {**summary, "source_counts": dataset.manifest["counts"], "partial": dataset.manifest["partial"],
                "accepted": total, "excluded": 0,
                "files": [_file(folder, {"name": name, "kind": "portable", "rows": total, "images": images})]}

    result = _publish(base, {"format": FORMAT, "source": origin, "writer_version": 1}, guard, build)
    if any(verified_training_source(run) != original for run, original in releases):
        raise ValueError("archive_source_changed")
    return result


def _stream_hash(stream):
    stream.seek(0)
    h = hashlib.sha256()
    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
        h.update(chunk)
    stream.seek(0)
    return h.hexdigest()


def _convert(base, source, guard, target, reasoning, system_policy, rows_per_file, bailian_kind):
    def build(folder):
        with open_training_bundle(source) as bundle, closing(sqlite3.connect("")) as db:
            manifest = bundle.manifest
            counts = manifest["counts"]
            issue_file = folder / "issues.jsonl"

            def image(ref):
                raw = bundle.image(ref)
                guard.check_bytes(raw)
                return raw

            def records():
                for row in bundle.records():
                    guard.check_value(row)
                    yield row

            with (platform_files(target, folder, image, rows_per_file=rows_per_file,
                                 has_images=len(manifest["sha256"]) > 1) as writer,
                  issue_file.open("w", encoding="utf-8", newline="\n") as errors):
                report = convert_training_rows(
                    records(), writer, target=target, reasoning=reasoning, system_policy=system_policy,
                    bailian_kind=bailian_kind,
                    note_issue=lambda issue: errors.write(json.dumps(issue, ensure_ascii=False) + "\n"),
                    seen=_Seen(db) if len(counts) > 1 and target != "jsonl" else None)
            files = [_file(folder, info) for info in writer.files]
            for info in files:
                if info["name"].endswith(".zip"):
                    with ZipFile(folder / info["name"]) as archive:
                        expected = ({"data.jsonl"} if target == "bailian"
                                    else {kind + ".jsonl" for kind in info["counts"]})
                        if target == "llamafactory":
                            expected.add("dataset_info.json")
                        if not expected.issubset(archive.namelist()) or archive.testzip() is not None:
                            raise ValueError("archive_integrity_error")
            if report["excluded"]:
                files.append(_file(folder, {"name": issue_file.name, "kind": "issues", "rows": report["excluded"]}))
            else:
                issue_file.unlink()
        if _stream_hash(source) != config["source"]:
            raise ValueError("archive_source_changed")
        return {**report, "source_counts": counts, "partial": manifest["partial"], "files": files}

    config = {"format": f"{target}/v1", "source": _stream_hash(source),
              "reasoning": reasoning, "system_policy": system_policy}
    if rows_per_file is not None:
        config["rows_per_file"] = rows_per_file
    if bailian_kind:
        config["bailian_kind"] = bailian_kind
    return _publish(base, config, guard, build)


def _selection(values):
    if (not isinstance(values, (list, tuple, set)) or not values
            or any(not isinstance(key, str) or not key for key in values)):
        raise ValueError("invalid_training_export_options")
    return sorted(set(values))


def prepare_training_package(output, root, *, run_id=None, run_ids=None, source_keys=None,
                             expected_versions=None, rows_per_file=None, bailian_kind=None,
                             source=None, target="portable",
                             reasoning="preserve", system_policy="exclude_internal", destination=None):
    """Package a set of verified releases, or repack a standalone portable ZIP."""
    if (sum(x is not None for x in (run_id, run_ids, source)) != 1
            or target not in ("portable", *TRAINING_PLATFORMS)
            or (bailian_kind is not None and (target != "bailian" or bailian_kind not in BAILIAN_KINDS))
            or (source is not None and (target == "portable" or source_keys is not None or expected_versions is not None))
            or (target == "portable" and (reasoning != "preserve" or rows_per_file is not None))
            or (rows_per_file is not None and (type(rows_per_file) is not int or rows_per_file <= 0))
            or reasoning not in ("preserve", "answer_only")
            or system_policy not in ("preserve", "exclude_internal")):
        raise ValueError("invalid_training_export_options")
    base = Path(destination) if destination else Path(output) / "training-packages"
    guard = ExportCredentialGuard.from_root(root)
    master = None
    if source is None:
        ids = _selection([run_id] if run_id is not None else run_ids)
        keys = _selection(source_keys) if source_keys is not None else None
        runs = [run_path(output, value) for value in ids]
        if any(base.resolve().is_relative_to((run / "artifacts").resolve()) for run in runs):
            raise ValueError("training_destination_overlaps_source")
        master = _portable(base, runs, guard, keys, expected_versions)
        if target == "portable":
            return master
        source = Path(master["directory"]) / master["files"][0]["name"]
    if isinstance(source, (Path, str)):
        with Path(source).open("rb") as file:
            result = _convert(base, file, guard, target, reasoning, system_policy, rows_per_file, bailian_kind)
    else:
        result = _convert(base, source, guard, target, reasoning, system_policy, rows_per_file, bailian_kind)
    if master is not None:
        result["portable"] = master
    return result


def download_training_file(output, root, key, name, expected_sha256):
    if not re.fullmatch("[0-9a-f]{32}", key):
        raise ValueError("invalid_training_package")
    base = Path(output) / "training-packages"
    folder = base / key
    if is_linked(base) or is_linked(folder) or is_linked(folder / _REPORT):
        raise ValueError("archive_integrity_error")
    receipt = json.loads((folder / _REPORT).read_text(encoding="utf-8"))
    if name != _REPORT and not any(
            item["name"] == name and item["sha256"] == expected_sha256 for item in receipt["files"]):
        raise ValueError("artifact_not_listed")
    guard = ExportCredentialGuard.from_root(root)
    path = _check_file(folder, {"name": name, "sha256": expected_sha256}, guard)
    return verified_archive_bytes(path, expected_sha256)
