"""Stream a training-only ZIP from one authenticated workflow version."""
from contextlib import ExitStack
from hashlib import sha256
import io
import json
from pathlib import Path
from tempfile import TemporaryFile, TemporaryDirectory
from zipfile import ZipFile, ZIP_DEFLATED, ZIP_STORED

from filelock import FileLock

from lib.contexts.workflows.contracts import TARGETS
from lib.infrastructure.export_credentials import ExportCredentialGuard
from lib.infrastructure.json_stream import iter_json_records
from lib.infrastructure.workflow_store import digest, file_hash, is_active, read_json, verify_artifacts, visual_source_path
from lib.workspace import is_linked
from ..application.training_views import reviewed_training_views
from ..domain.delivery import require_packageable
from .archive import verified_archive_bytes, verify_archive


_FILENAME = "without-grade-b.zip"


def _source(run):
    if any(is_linked(path) for path in (run.parent, run, run / "artifacts", run / "artifacts" / "manifest.json",
                                       run / "state.json", run / "recipe.json")):
        raise ValueError("artifact_integrity_error")
    manifest = verify_artifacts(run)
    require_packageable(read_json(run / "state.json"), active=is_active(run), manifest=manifest)
    if manifest.get("run_id") != run.name or not manifest.get("counts") or set(manifest["counts"]) - set(TARGETS):
        raise ValueError("artifact_integrity_error")
    return manifest


def _guarded_source(run):
    source = _source(run)
    ExportCredentialGuard.from_root().check_folder(run / "artifacts")
    return source


def _write_target(archive, folder, target, source, recipe, output, images):
    names = {"native": f"{target}.jsonl"}
    listed = source["sha256"]
    trl = f"trl_{target}.jsonl"
    if trl in listed:
        names["trl"] = trl
    pair = {mode: f"{target}.{mode}.jsonl" for mode in ("with-reasoning", "answer-only")}
    if any(name in listed for name in pair.values()):
        names.update(pair)
    evidence = f"{target}.records.json"
    if not {evidence, *names.values()} <= listed.keys():
        raise ValueError("training_view_missing")

    # ZIP members are written serially. Keep just one byte per published row on
    # temporary storage, so even a large audit history is decoded only once.
    with ExitStack() as stack:
        files = {mode: stack.enter_context((folder / name).open("rb")) for mode, name in names.items()}
        masks = {mode: stack.enter_context(TemporaryFile()) for mode in names}
        records = iter_json_records(folder / evidence)
        stack.callback(records.close)
        for views, exclude in reviewed_training_views(target, records, recipe,
                trl="trl" in names, paired="answer-only" in names):
            for mode, expected in views.items():
                line = files[mode].readline()
                if not line or json.loads(line) != expected:
                    raise ValueError("training_view_mismatch")
                masks[mode].write(b"0" if exclude else b"1")
            if not exclude and target in {"sft", "multiturn"} and source.get("visual_sft_version") == 1:
                images.update(views["native"].get("images", []))
        if masks["native"].tell() != source["counts"][target] or any(f.read(1) for f in files.values()):
            raise ValueError("training_view_mismatch")
        for mode, name in names.items():
            stream, mask = files[mode], masks[mode]
            stream.seek(0)
            mask.seek(0)
            original, filtered, kept = sha256(), sha256(), 0
            with archive.open(name, "w", force_zip64=True) as member:
                for line in stream:
                    original.update(line)
                    if mask.read(1) == b"1":
                        member.write(line)
                        filtered.update(line)
                        kept += 1
            if original.hexdigest() != listed[name]:
                raise ValueError("artifact_integrity_error")
            output["sha256"][name] = filtered.hexdigest()
            output["file_counts"][name] = kept
    count = output["file_counts"][names["native"]]
    output["counts"][target] = count
    output["excluded_counts"][target] = source["counts"][target] - count


def export_without_grade_b(run):
    source = _guarded_source(run)
    recipe = read_json(run / "recipe.json")
    if digest(recipe) != source.get("recipe_hash"):
        raise ValueError("artifact_integrity_error")
    output = {"schema": "training-subset/v1", "run_id": run.name,
              "source_manifest_sha256": digest(source), "exclude_grade": "B",
              "partial_export": (source.get("production") or {}).get("partial_export", False),
              "counts": {}, "excluded_counts": {}, "file_counts": {}, "sha256": {}}
    delivery = run / "delivery"
    delivery.mkdir(exist_ok=True)
    if is_linked(delivery):
        raise ValueError("archive_integrity_error")
    destination = delivery / _FILENAME
    with FileLock(str(delivery / ".archive.lock")), TemporaryDirectory(dir=delivery) as temporary:
        pending = Path(temporary) / ".archive.pending"
        with ZipFile(pending, "w", ZIP_DEFLATED) as archive:
            images = set()
            for target in source["counts"]:
                _write_target(archive, run / "artifacts", target, source, recipe, output, images)
            if source.get("visual_sft_version") == 1:
                output["visual_sft_version"] = 1
                for name in sorted(images):
                    path = visual_source_path(run / "artifacts", name)
                    archive.write(path, name, compress_type=ZIP_STORED)
                    output["sha256"][name] = source["sha256"][name]
            archive.writestr("manifest.json", json.dumps(output))
        verify_archive(pending, output)
        if _source(run) != source:
            raise ValueError("archive_source_changed")
        receipt = {"path": str(delivery.resolve() / _FILENAME), "sha256": file_hash(pending),
                   "bytes": pending.stat().st_size, "counts": output["counts"],
                   "excluded_counts": output["excluded_counts"]}
        pending.replace(destination)
        return receipt


def download_without_grade_b(run, expected_sha256):
    source = _guarded_source(run)
    path = run / "delivery" / _FILENAME
    if is_linked(path.parent) or is_linked(path):
        raise ValueError("archive_integrity_error")
    payload = verified_archive_bytes(path, expected_sha256)
    with ZipFile(io.BytesIO(payload)) as archive:
        if json.loads(archive.read("manifest.json")).get("source_manifest_sha256") != digest(source):
            raise ValueError("archive_source_changed")
    return payload
