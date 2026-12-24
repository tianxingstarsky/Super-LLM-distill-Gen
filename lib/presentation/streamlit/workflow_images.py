"""Bounded question images for the desktop readers. Never embed a record's URL or path."""
from __future__ import annotations

from base64 import b64encode
from io import BytesIO

from PIL import Image, ImageOps

from lib.contexts.workflows.contracts import MAX_VISUAL_IMAGES, valid_visual_reference


def _thumbnail(payload: bytes, edge: int) -> bytes:
    with Image.open(BytesIO(payload), formats=["PNG", "JPEG", "WEBP"]) as image:
        image.thumbnail((edge, edge), Image.Resampling.LANCZOS)
        oriented = ImageOps.exif_transpose(image).convert("RGBA")
        preview = Image.new("RGB", oriented.size, "white")
        preview.paste(oriented, mask=oriented.getchannel("A"))
        output = BytesIO()
        preview.save(output, format="JPEG", quality=88)
        return output.getvalue()


def _question_images(application, run_id, row, *, published, edge):
    references = row.get("images")
    if not isinstance(references, list) or not references:
        return
    if len(references) > MAX_VISUAL_IMAGES:
        yield None
        return
    for reference in references:
        try:
            if not valid_visual_reference(reference):
                raise ValueError("invalid_visual_source")
            # Final records may only display images from the verified delivery.
            read = application.artifact_image if published else application.visual_source
            yield _thumbnail(read(run_id, reference), edge)
        except (OSError, ValueError, TypeError, KeyError, Image.DecompressionBombError):
            yield None


def question_previews(application, run_id, row, *, published=False, edge=384):
    """Read only this question's images, preserving positions when an image fails."""
    previews = ["data:image/jpeg;base64," + b64encode(image).decode("ascii") if image else None
                for image in _question_images(application, run_id, row, published=published, edge=edge)]
    return {"image_previews": previews} if previews else {}


def render_published_images(widgets, application, run_id, target, row):
    """Use Streamlit's image viewer for the package and dataset previews."""
    if target not in ("sft", "multiturn"):
        return
    for image in _question_images(application, run_id, row, published=True, edge=1024):
        if image:
            widgets.image(image, width=300)
        else:
            widgets.caption("配图缺失或校验失败，请检查本次任务的图片文件。")
