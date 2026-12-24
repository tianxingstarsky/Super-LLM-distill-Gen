"""Persisted run/manifest access, independent of generation and model clients.

This is the file-format boundary shared by execution and read-side adapters.
It preserves the existing paths, hashes, lock semantics and error contracts.
"""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import stat

from filelock import FileLock, Timeout

from lib.domain.workflow_quality import canonical
from lib.io_utils import atomic_json

MAX_FILE_BYTES = 50 * 1024 * 1024


def now():
    return datetime.now(timezone.utc).isoformat()


def digest(value):
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


def file_hash(path):
    with Path(path).open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def visual_source_path(run: Path, reference: str) -> Path:
    """Resolve a content-addressed image for a reader or an atomic writer."""
    from lib.contexts.workflows.contracts import valid_visual_reference

    if not valid_visual_reference(reference):
        raise ValueError("invalid_visual_source")
    path = Path(run) / reference
    for entry in (path.parent.parent, path.parent, path):
        try:
            info = entry.lstat()
        except FileNotFoundError:
            continue
        except OSError as error:
            raise ValueError("invalid_visual_source") from error
        if (getattr(info, "st_reparse_tag", 0)
                or (entry == path and (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1))
                or (entry != path and not stat.S_ISDIR(info.st_mode))):
            raise ValueError("invalid_visual_source")
    return path


def read_visual_source(run: Path, reference: str) -> bytes:
    """Verify exactly the bytes used for a request, preview or delivery."""
    from io import BytesIO
    from PIL import Image
    from lib.infrastructure.document_vision import MAX_IMAGE_PIXELS

    path = visual_source_path(run, reference)
    try:
        size = path.stat().st_size
        if size > MAX_FILE_BYTES:
            raise ValueError("invalid_visual_source")
        with path.open("rb") as handle:
            payload = handle.read(size + 1)
        if len(payload) != size or hashlib.sha256(payload).hexdigest() != path.stem:
            raise ValueError("invalid_visual_source")
        expected = {".jpg": "JPEG", ".jpeg": "JPEG", ".png": "PNG", ".webp": "WEBP"}[path.suffix]
        with Image.open(BytesIO(payload), formats=[expected]) as image:
            if image.width * image.height > MAX_IMAGE_PIXELS:
                raise ValueError("invalid_visual_source")
            image.load()
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError, Image.DecompressionBombWarning) as error:
        raise ValueError("invalid_visual_source") from error
    return payload


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def run_path(output, run_id):
    if not re.fullmatch(r"[a-f0-9]{32}", run_id):
        raise ValueError("无效运行 ID")
    return Path(output) / "workflows" / run_id


def list_runs(output):
    result = []
    for path in (Path(output) / "workflows").glob("*/state.json"):
        try:
            result.append(read_json(path))
        except (OSError, ValueError):
            continue
    return sorted(result, key=lambda item: item["created_at"], reverse=True)


def is_active(path):
    try:
        with FileLock(str(Path(path) / ".run.lock"), timeout=0):
            return False
    except Timeout:
        return True


def cancel(output, run_id):
    path = run_path(output, run_id)
    if not (path / "state.json").exists():
        raise ValueError("运行不存在")
    atomic_json(path / "cancel.json", {"requested_at": now()})


def artifact_files(folder):
    """Enumerate flat package files and the one allowed image directory."""
    from lib.workspace import is_linked

    folder = Path(folder)
    if is_linked(folder):
        raise ValueError("artifact_integrity_error")
    for item in folder.iterdir():
        if is_linked(item) or "\\" in item.name or ":" in item.name:
            raise ValueError("artifact_integrity_error")
        if item.name == "images":
            if not item.is_dir():
                raise ValueError("artifact_integrity_error")
            for image in item.iterdir():
                name = f"images/{image.name}"
                yield name, visual_source_path(folder, name)
        elif item.is_file():
            yield item.name, item


def verify_artifacts(path):
    path = Path(path)
    artifacts = path / "artifacts"
    actual = dict(artifact_files(artifacts))
    if "manifest.json" not in actual:
        raise ValueError("incomplete_artifact_manifest")
    manifest = read_json(actual.pop("manifest.json"))
    hashes = manifest.get("sha256")
    if manifest.get("status") != "complete" or not isinstance(hashes, dict) or not hashes:
        raise ValueError("incomplete_artifact_manifest")
    if actual.keys() != hashes.keys():
        raise ValueError("artifact_inventory_mismatch")
    for name, item in actual.items():
        if file_hash(item) != hashes[name]:
            raise ValueError("artifact_integrity_error")
    if "visual_sft_version" in manifest or any(name.startswith("images/") for name in actual):
        from lib.bootstrap.datasets import verify_training_images
        verify_training_images(artifacts, manifest)
    return manifest
