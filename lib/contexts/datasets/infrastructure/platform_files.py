"""Write cloud JSONL shards or a self-contained, unpackable local trainer directory."""
from __future__ import annotations

from base64 import b64encode
from collections import Counter
from contextlib import ExitStack
from io import BytesIO
import json
from pathlib import Path
from shutil import copyfileobj
from tempfile import SpooledTemporaryFile, TemporaryFile
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from PIL import Image

from lib.contexts.workflows.contracts import valid_visual_reference
from lib.infrastructure.document_vision import MAX_IMAGE_PIXELS
from ..domain.llamafactory import dataset_info
from .bailian_files import BailianFiles

_CLOUD_LIMIT = {"ark": 1_999_999_999, "vertex": 1_000_000_000}
_KINDS = {"text", "vision", "tools", "dpo", "cpt"}
_MIME = {".jpg": "jpeg", ".jpeg": "jpeg", ".png": "png", ".webp": "webp"}


def platform_files(target, folder, image, *, rows_per_file: int | None = None, has_images=False):
    if target == "jsonl":
        writer = _TrainerZip if has_images else _CloudFiles
        return writer(folder, target, image, rows_per_file)
    if target == "bailian":
        return BailianFiles(folder, image, rows_per_file=rows_per_file)
    if target in _CLOUD_LIMIT:
        return _CloudFiles(folder, target, image, rows_per_file)
    if target in ("llamafactory", "ms-swift", "trl"):
        return _TrainerZip(folder, target, image, rows_per_file)
    raise ValueError("invalid_training_export_options")


def _encode(record):
    return (json.dumps(record, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n").encode()


def _valid_table(target, kind):
    if kind == "vision_dpo":
        return target == "trl"
    return kind == "records" if target == "jsonl" else kind in _KINDS


def _image(reference, read, *, ark=False):
    if not valid_visual_reference(reference):
        raise ValueError("platform_invalid_image_reference")
    raw = read(reference)
    if ark and len(raw) > 10_000_000:
        raise ValueError("ark_image_too_large")
    mime = _MIME[Path(reference).suffix]
    try:
        with Image.open(BytesIO(raw), formats=[mime.upper()]) as picture:
            if picture.width * picture.height > MAX_IMAGE_PIXELS:
                raise ValueError("image_pixel_limit")
            if ark and max(picture.size) >= 200 * min(picture.size):
                raise ValueError("image_aspect_ratio")
            picture.verify()
    except (OSError, SyntaxError, TypeError, EOFError, ValueError, Image.DecompressionBombError,
            Image.DecompressionBombWarning) as exc:
        raise ValueError("platform_invalid_image") from exc
    if ark:
        return f"data:image/{mime};base64," + b64encode(raw).decode("ascii")
    return raw


def _inline_images(item, read, cache):
    """Resolve image blocks only. A literal path in chat text stays literal."""
    record, refs = item["record"], item["images"]
    if not refs:
        return record
    messages = []
    seen = []
    for message in record["messages"]:
        if not isinstance(message.get("content"), list):
            messages.append(message)
            continue
        blocks = []
        for block in message["content"]:
            if block["type"] == "image_url":
                ref = block["image_url"]["url"]
                if ref not in cache:
                    cache[ref] = _image(ref, read, ark=True)
                seen.append(ref)
                block = {"type": "image_url", "image_url": {"url": cache[ref]}}
            blocks.append(block)
        messages.append({**message, "content": blocks})
    if seen != refs:
        raise ValueError("platform_image_binding_mismatch")
    return {**record, "messages": messages}


class _CloudFiles:
    """Stage all turns of one conversation before publishing its first row."""
    def __init__(self, folder, target, image, rows_per_file):
        self.folder, self.target, self.read = folder, target, image
        self.limit = _CLOUD_LIMIT.get(target, float("inf"))
        self.rows_per_file = rows_per_file
        self.parts = {}
        self.numbers = Counter()
        self.files = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        for stream, _ in self.parts.values():
            stream.close()

    def _part(self, kind, size):
        if kind in self.parts:
            stream, info = self.parts[kind]
            room = self.rows_per_file is None or info["rows"] < self.rows_per_file
            if room and stream.tell() + size <= self.limit:
                return stream, info
            stream.close()
        self.numbers[kind] += 1
        n = self.numbers[kind]
        suffix = "" if n == 1 else f"-{n:04d}"
        stem = "records" if self.target == "jsonl" else f"{self.target}-{kind}"
        name = f"{stem}{suffix}.jsonl"
        info = {"name": name, "kind": kind, "rows": 0, "images": 0, "resized": 0}
        self.files.append(info)
        self.parts[kind] = ((self.folder / name).open("xb"), info)
        return self.parts[kind]

    def add(self, items):
        with SpooledTemporaryFile(max_size=8 << 20, dir=self.folder) as stage:
            plan, cache = [], {}
            for item in items:
                kind = item["kind"]
                if not _valid_table(self.target, kind) or (item["images"] and self.target != "ark"):
                    raise ValueError("platform_invalid_projection")
                line = _encode(_inline_images(item, self.read, cache))
                if len(line) > self.limit:
                    raise ValueError("platform_record_too_large")
                plan.append((kind, len(line), len(item["images"])))
                stage.write(line)
            stage.seek(0)
            for kind, size, image_count in plan:
                stream, info = self._part(kind, size)
                stream.write(stage.read(size))
                info["rows"] += 1
                info["images"] += image_count


class _TrainerZip:
    """Each ZIP has its own images and a separate JSONL member per trainer objective."""
    def __init__(self, folder, target, image, rows_per_file):
        self.folder, self.target, self.read = folder, target, image
        self.rows_per_file = rows_per_file
        self.files = []
        self.counts = Counter()
        self.tables = {}
        self.media = set()
        self.resources = ExitStack()
        self.archive = None

    def __enter__(self):
        return self

    def add(self, items):
        # Local trainers keep a whole dialogue together. Validate all dependencies first.
        item, = items
        refs, kind = item["images"], item["kind"]
        if not _valid_table(self.target, kind) or item["record"].get("images", []) != refs:
            raise ValueError("platform_image_binding_mismatch")
        line = _encode(item["record"])
        assets = {ref: _image(ref, self.read) for ref in dict.fromkeys(refs) if ref not in self.media}
        if self.archive is None:
            suffix = f"-{len(self.files) + 1:04d}" if self.files else ""
            stem = "records" if self.target == "jsonl" else self.target
            self.name = f"{stem}{suffix}.zip"
            self.archive = self.resources.enter_context(ZipFile(self.folder / self.name, "x"))
        if kind not in self.tables:
            self.tables[kind] = self.resources.enter_context(TemporaryFile(dir=self.folder))
        for ref, raw in assets.items():
            self.archive.writestr(ZipInfo(ref), raw)
            self.media.add(ref)
        self.tables[kind].write(line)
        self.counts[kind] += 1
        if self.rows_per_file is not None and sum(self.counts.values()) >= self.rows_per_file:
            self._finish()

    def __exit__(self, exc_type, exc, traceback):
        if exc_type is None and self.archive is not None:
            self._finish()
        else:
            self.resources.close()

    def _finish(self):
        with self.resources:
            names = {kind: f"{kind}.jsonl" for kind in self.tables}
            for kind, table in self.tables.items():
                table.seek(0)
                member = ZipInfo(names[kind])
                member.compress_type = ZIP_DEFLATED
                with self.archive.open(member, "w", force_zip64=True) as out:
                    copyfileobj(table, out, length=1024 * 1024)
            if self.target == "llamafactory":
                self.archive.writestr(ZipInfo("dataset_info.json"), _encode(dataset_info(names)))
        self.files.append({"name": self.name, "kind": "trainer", "rows": sum(self.counts.values()),
                           "counts": dict(self.counts), "images": len(self.media), "resized": 0})
        self.archive = None
        self.counts.clear()
        self.tables.clear()
        self.media.clear()
