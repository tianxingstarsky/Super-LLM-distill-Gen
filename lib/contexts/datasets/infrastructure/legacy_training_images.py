"""Bind legacy, learner-visible image transcriptions to their pinned originals."""
from __future__ import annotations

import hashlib
from io import BytesIO
from pathlib import Path
import re
from typing import NamedTuple

from lib.infrastructure.workflow_store import MAX_FILE_BYTES, digest
from lib.workspace import is_linked

_IMAGE_FILE = re.compile(r"[0-9]{4,}\.(?:png|jpe?g|webp)")
_HASH = re.compile(r"[0-9a-f]{64}")


def may_have_legacy_images(manifest, target):
    return (target in {"sft", "multiturn"} and "visual_sft_version" not in manifest
            and bool(manifest.get("recipe_hash")) and any(
                isinstance(s, dict) and _IMAGE_FILE.fullmatch(str(s.get("file")))
                for s in manifest.get("sources") or ()))


class LegacyImage(NamedTuple):
    file: str
    size: int
    source_sha256: str
    raster_sha256: str
    text_sha256: str

    def attach(self, row):
        """Only alter the freshly projected portable row, after native validation."""
        user = next(m for m in row["messages"] if m["role"] == "user")
        user["content"] = "<image>\n" + user["content"]
        suffix = Path(self.file).suffix.replace(".jpeg", ".jpg")
        row["images"] = [f"images/{self.source_sha256}{suffix}"]
        row.setdefault("metadata", {})["image_provenance"] = {
            "kind": "legacy_transcription", "visual_reviewed": False,
            "source_sha256": self.source_sha256, "raster_sha256": self.raster_sha256,
            "text_sha256": self.text_sha256,
        }

    def read(self, run):
        from PIL import Image
        from lib.infrastructure.document_vision import _image

        path = run / "inputs" / self.file
        try:
            if (any(is_linked(p) for p in (run, path.parent, path)) or not path.is_file()
                    or path.stat().st_nlink != 1 or path.stat().st_size != self.size):
                raise ValueError("invalid_visual_source")
            with path.open("rb") as stream:
                raw = stream.read(self.size + 1)
            if len(raw) != self.size or hashlib.sha256(raw).hexdigest() != self.source_sha256:
                raise ValueError("invalid_visual_source")
            expected = {".jpg": "JPEG", ".jpeg": "JPEG", ".png": "PNG", ".webp": "WEBP"}[path.suffix]
            with Image.open(BytesIO(raw), formats=[expected]) as image:
                image.verify()
            # A transcription records the normalized RGB PNG, not the input bytes.
            if _image(raw, "image:1")["image_sha256"] != self.raster_sha256:
                raise ValueError("training_image_binding_mismatch")
        except (OSError, SyntaxError, Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
            raise ValueError("invalid_visual_source") from exc
        return raw


def _same_image_source(row, context, source):
    name = source.get("name")
    location = context.get("source_location")
    return (isinstance(name, str) and name and isinstance(location, dict)
            and location.get("record") == "image:1" and location.get("file") == name
            and row.get("source_location") == location
            and _IMAGE_FILE.fullmatch(str(source.get("file")))
            and type(source.get("bytes")) is int and 0 < source["bytes"] <= MAX_FILE_BYTES
            and _HASH.fullmatch(source["sha256"])
            and all(item.get("source_id") == source["sha256"] and item.get("source_name") == name
                    for item in (row, context)))


def legacy_image_binding(row, native, source):
    """A filename or an image source ID alone cannot establish a visual prompt."""
    context = row.get("source_context")
    if (not source or not isinstance(context, dict) or not _same_image_source(row, context, source)
            or native.get("images") or row.get("images") or context.get("images")):
        return None
    reading = context.get("document_reading")
    if (not isinstance(reading, dict) or reading.get("mode") != "vision"
            or reading.get("evidence_level") != "model_transcribed_visual_source"
            or not _HASH.fullmatch(str(reading.get("image_sha256")))):
        return None
    provided = row.get("provided_source_context")
    text = context.get("text")
    user = next((m for m in native["messages"] if m.get("role") == "user"), None)
    if (not isinstance(provided, dict) or provided.get("visibility") != "learner_visible"
            or not isinstance(text, str) or not text.strip() or digest(text) != provided.get("text_sha256")
            or not user or text not in user["content"]):
        return None
    return LegacyImage(source["file"], source["bytes"], source["sha256"],
                       reading["image_sha256"], provided["text_sha256"])
