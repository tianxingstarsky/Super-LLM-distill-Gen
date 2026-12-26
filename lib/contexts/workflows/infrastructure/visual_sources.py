"""Freeze image bytes per run while sharing only verified document rasters."""
from __future__ import annotations

import base64
import hashlib
from pathlib import Path
import tempfile

from ..domain.visual_sources import MAX_VISUAL_IMAGES, valid_visual_reference
from lib.infrastructure.workflow_store import digest, read_json, read_visual_source, run_path, visual_source_path


def _write_image(directory: Path, reference: str, payload: bytes) -> None:
    target = visual_source_path(directory, reference)
    if hashlib.sha256(payload).hexdigest() != target.stem:
        raise ValueError("document_source_image_changed")
    if target.exists():
        if read_visual_source(directory, reference) != payload:
            raise ValueError("document_source_image_changed")
        return
    target.parent.mkdir(exist_ok=True)
    handle = tempfile.NamedTemporaryFile(dir=target.parent, delete=False)
    pending = Path(handle.name)
    try:
        with handle:
            handle.write(payload)
        pending.replace(target)
    finally:
        pending.unlink(missing_ok=True)


def cache_visual_raster(library: Path, part: dict) -> None:
    """Keep the exact bounded PNG shown to the transcriber outside parts.jsonl."""
    reference = f"images/{part['image_sha256']}.png"
    payload = base64.b64decode(part["image"].removeprefix("data:image/png;base64,"), validate=True)
    _write_image(library, reference, payload)


def pin_visual_source(run: Path, library: Path, source: Path, source_sha256: str, part: dict) -> str:
    from lib.infrastructure import document_vision

    if source.suffix in document_vision.IMAGE_EXTENSIONS:
        from io import BytesIO
        from PIL import Image

        # The parser's resized RGB thumbnail can have a different byte digest.
        payload = source.read_bytes()
        try:
            with Image.open(BytesIO(payload), formats=["JPEG", "PNG", "WEBP"]) as original:
                suffix = {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp"}[original.format]
        except OSError as error:
            raise ValueError("invalid_document_image") from error
        reference = f"images/{source_sha256}{suffix}"
    else:
        image_sha256 = part["document_reading"]["image_sha256"]
        reference = f"images/{image_sha256}.png"
        if not visual_source_path(library, reference).exists():
            # Text-only consumers may already have cached a complete reading.
            # Reconstruct its raster from the pinned input without a model call.
            raster = document_vision.visual_part(source, part["location"])
            if not raster or raster["image_sha256"] != image_sha256:
                raise ValueError("document_source_image_changed")
            cache_visual_raster(library, raster)
        payload = read_visual_source(library, reference)
    _write_image(run, reference, payload)
    return reference


def _repair_images(inputs):
    for item in inputs:
        images = item["record"].get("images")
        if item["target"] not in {"sft", "multiturn", "dpo"} or images is None:
            continue
        if (not isinstance(images, list) or not 1 <= len(images) <= MAX_VISUAL_IMAGES
                or not all(map(valid_visual_reference, images))):
            raise ValueError("invalid_visual_source")
        context = item.get("checkpoint_context") or item["revision_context"]
        yield context, images


def inherit_visual_parser(output: Path, recipe: dict) -> None:
    """Keep the parent's vision binding as provenance without scheduling another read."""
    parents = {}
    selected = None
    for context, _ in _repair_images(recipe["repair_inputs"]):
        parent_id = context["parent_run_id"]
        if parent_id not in parents:
            folder = run_path(output, parent_id)
            parent = read_json(folder / "recipe.json")
            identity = digest(parent)
            if (read_json(folder / "state.json").get("recipe_hash") != identity
                    or parent.get("visual_sft_version") != 1):
                raise ValueError("visual_repair_parent_changed")
            parser = parent["document_parser"]
            pin = parent["endpoint_pins"]["ingest"]["vision"]
            if parser.get("mode") != "vision" or parser["binding"] != parent["node_models"]["ingest"]["vision"]:
                raise ValueError("visual_repair_parent_changed")
            if selected and selected != (parser, pin):
                raise ValueError("visual_repair_incompatible_parents")
            selected = parser, pin
            parents[parent_id] = identity
        if "recipe_sha256" in context and context["recipe_sha256"] != parents[parent_id]:
            raise ValueError("visual_repair_parent_changed")
    if selected:
        parser, pin = selected
        recipe["visual_sft_version"] = 1
        recipe["document_parser"] = parser
        recipe["node_models"].setdefault("ingest", {})["vision"] = parser["binding"]
        recipe.setdefault("endpoint_pins", {}).setdefault("ingest", {})["vision"] = pin


def copy_visual_repair_sources(run: Path, inputs: list[dict]) -> None:
    """Copy selected assets only after every parent record has been authenticated."""
    copied = set()
    for context, images in _repair_images(inputs):
        parent = run_path(run.parent.parent, context["parent_run_id"])
        for reference in images:
            if (parent, reference) not in copied:
                _write_image(run, reference, read_visual_source(parent, reference))
                copied.add((parent, reference))


def load_visual_sources(run: Path, images: list[str]) -> list[str]:
    """Resolve a node's image list only when building its outgoing request."""
    if not isinstance(images, list) or len(images) > MAX_VISUAL_IMAGES:
        raise ValueError("invalid_document_images")
    result = []
    for reference in images:
        payload = read_visual_source(run, reference)
        subtype = Path(reference).suffix[1:]
        mime = "image/jpeg" if subtype == "jpg" else "image/" + subtype
        result.append(f"data:{mime};base64," + base64.b64encode(payload).decode("ascii"))
    return result
