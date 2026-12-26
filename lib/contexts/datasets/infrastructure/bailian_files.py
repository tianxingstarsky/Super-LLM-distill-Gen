"""Stream Model Studio uploads into an unpublished directory owned by the caller."""
from collections.abc import Callable
from contextlib import ExitStack
from io import BytesIO
import json
from pathlib import Path
from shutil import copyfileobj
from tempfile import TemporaryFile
from zipfile import ZIP_FILECOUNT_LIMIT, ZipFile, ZipInfo

from PIL import Image, ImageOps

from lib.contexts.workflows.contracts import valid_visual_reference
from lib.infrastructure.document_vision import MAX_IMAGE_PIXELS


# Console uploads: https://help.aliyun.com/zh/model-studio/text-generation-tuning-data-upload-rules
_LIMITS = {"text": 200_000_000, "dpo": 200_000_000, "cpt": 300_000_000,
           "vision": 2_000_000_000, "tools": 2_000_000_000}
_ZIPPED = {"vision", "tools"}
_IMAGE_BYTES = 10_000_000
_EDGE = 1024
_FORMATS = {".png": "PNG", ".jpg": "JPEG", ".jpeg": "JPEG", ".webp": "WEBP"}


def _upload_image(reference, read_image):
    """Keep compliant bytes verbatim. The reader authenticates the original digest."""
    try:
        raw = read_image(reference)
    except (FileNotFoundError, KeyError) as error:
        raise ValueError("bailian_invalid_image") from error
    fmt = _FORMATS[Path(reference).suffix]
    try:
        with Image.open(BytesIO(raw), formats=[fmt]) as image:
            if image.width * image.height > MAX_IMAGE_PIXELS:
                raise ValueError("image_pixel_limit")
            image.load()
            resize = max(image.size) > _EDGE
            if not resize and len(raw) <= _IMAGE_BYTES:
                for frame in range(1, getattr(image, "n_frames", 1)):
                    image.seek(frame)
                    image.load()
                return raw, False
            if getattr(image, "is_animated", False):
                raise ValueError("cannot_flatten_animation")
            ImageOps.exif_transpose(image, in_place=True)
            image.thumbnail((_EDGE, _EDGE), Image.Resampling.LANCZOS)
            output = BytesIO()
            options = {"JPEG": {"quality": 95, "subsampling": 0}, "WEBP": {"lossless": True}}
            image.save(output, format=fmt, **options.get(fmt, {}))
    except (OSError, SyntaxError, TypeError, EOFError, ValueError, Image.DecompressionBombError,
            Image.DecompressionBombWarning) as error:
        raise ValueError("bailian_invalid_image") from error
    if output.tell() > _IMAGE_BYTES:
        raise ValueError("bailian_image_too_large")
    return output.getvalue(), resize


def _encode(item):
    if not isinstance(item, dict):
        raise ValueError("bailian_invalid_projection")
    kind, record, refs = item.get("kind"), item.get("record"), item.get("images")
    if (not isinstance(kind, str) or kind not in _LIMITS or not isinstance(record, dict) or not record
            or not isinstance(refs, list) or not all(valid_visual_reference(ref) for ref in refs)):
        raise ValueError("bailian_invalid_projection")
    if bool(refs) != (kind == "vision"):
        raise ValueError("bailian_image_binding_mismatch")
    if kind in _ZIPPED:
        messages = record.get("messages")
        if (not isinstance(messages, list) or not messages
                or any(not isinstance(m, dict) or not isinstance(m.get("content"), list)
                       or any(not isinstance(block, dict) for block in m["content"]) for m in messages)):
            raise ValueError("bailian_invalid_projection")
        names = [block["image"] for message in messages for block in message["content"] if "image" in block]
        if names != [Path(ref).name for ref in refs]:
            raise ValueError("bailian_image_binding_mismatch")
    try:
        line = json.dumps(record, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        return kind, (line + "\n").encode("utf-8"), list(dict.fromkeys(refs))
    except (ValueError, TypeError, RecursionError) as error:
        raise ValueError("bailian_invalid_projection") from error


def _member_size(name, size):
    # ZIP_STORED on a seekable file, ASCII names, no extra fields or ZIP64.
    # Each member has a 30-byte local header and a 46-byte central directory entry.
    return 30 + 46 + 2 * len(name) + size


def _initial_size(kind):
    return 22 + _member_size("data.jsonl", 0) if kind in _ZIPPED else 0


class _Part:
    def __init__(self, directory, kind, number):
        stem = kind if number == 1 else f"{kind}-{number:04d}"
        self.kind = kind
        self.path = directory / (stem + (".zip" if kind in _ZIPPED else ".jsonl"))
        self.size = _initial_size(kind)
        self.rows = self.resized = 0
        self.images = set()
        self.archive = None
        with ExitStack() as resources:
            if kind in _ZIPPED:
                self.archive = resources.enter_context(ZipFile(self.path, "x", allowZip64=False))
                self.data = resources.enter_context(TemporaryFile(dir=directory))
            else:
                self.data = resources.enter_context(self.path.open("xb"))
            self.resources = resources.pop_all()

    def append(self, line, new_images, size):
        for ref, (payload, resized) in new_images.items():
            self.archive.writestr(ZipInfo(Path(ref).name), payload)
            self.images.add(ref)
            self.resized += resized
        self.data.write(line)
        self.rows += 1
        self.size = size

    def finish(self):
        with self.resources:
            if self.archive:
                self.data.seek(0)
                with self.archive.open("data.jsonl", "w") as member:
                    copyfileobj(self.data, member, length=1024 * 1024)
        if self.path.stat().st_size != self.size:
            raise OSError("bailian_file_size_mismatch")
        return {"name": self.path.name, "kind": self.kind, "rows": self.rows,
                "images": len(self.images), "resized": self.resized}


class BailianFiles:
    """Validate a whole source sample before writing any of its projections."""

    def __init__(self, output_dir: Path, read_image: Callable[[str], bytes], *, rows_per_file: int | None = None):
        self._directory = output_dir
        self._read_image = read_image
        self._rows_per_file = rows_per_file
        self._parts = {}
        self._numbers = {}
        self.files = []

    def __enter__(self):
        self._directory.mkdir(parents=True, exist_ok=True)
        return self

    def __exit__(self, exc_type, exc, traceback):
        with ExitStack() as cleanup:
            for part in self._parts.values():
                cleanup.callback(part.resources.close)
            if exc_type is None:
                for part in self._parts.values():
                    self.files.append(part.finish())
        self._parts.clear()

    def _plan(self, items):
        # Model rotations for this sample only. Share existing name sets read-only
        # so that a late invalid record leaves all previously written parts intact.
        positions = {kind: (part.size, part.rows, part.images, set()) for kind, part in self._parts.items()}
        copies = {}
        for item in items:
            kind, line, refs = _encode(item)
            size, rows, existing, added = positions.get(kind, (_initial_size(kind), 0, set(), set()))
            for rotate in (False, True):
                if rotate:
                    size, rows, existing, added = _initial_size(kind), 0, set(), set()
                if self._rows_per_file is not None and rows >= self._rows_per_file:
                    continue
                new = {}
                size += len(line)
                for ref in refs:
                    if ref in existing or ref in added:
                        continue
                    if ref not in copies:
                        copies[ref] = _upload_image(ref, self._read_image)
                    new[ref] = copies[ref]
                    size += _member_size(Path(ref).name, len(new[ref][0]))
                if size <= _LIMITS[kind] and len(existing) + len(added) + len(new) < ZIP_FILECOUNT_LIMIT:
                    added.update(new)
                    positions[kind] = size, rows + 1, existing, added
                    yield kind, rotate, line, new, size
                    break
            else:
                raise ValueError("bailian_record_too_large")

    def add(self, items: list[dict]):
        if not isinstance(items, list) or not items:
            raise ValueError("bailian_invalid_projection")
        planned = list(self._plan(items))
        for kind, rotate, line, new, size in planned:
            if rotate:
                self.files.append(self._parts.pop(kind).finish())
            if kind not in self._parts:
                number = self._numbers.get(kind, 0) + 1
                self._parts[kind] = _Part(self._directory, kind, number)
                self._numbers[kind] = number
            self._parts[kind].append(line, new, size)
