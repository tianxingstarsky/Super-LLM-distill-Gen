"""Discover academic regions with the offline PP-DocLayoutV3 worker and PDF text layer."""
from hashlib import sha256
from io import BytesIO
from pathlib import Path

from filelock import FileLock

from ..domain.paper_regions import paper_regions
from .docling.inline_formulas import _detector_boxes
from .docling.inline_geometry import render_inline_page_evidence
from .docling.worker_client import run_docling_worker


def _page_image(source, page_no, path):
    evidence, image = render_inline_page_evidence(source, page_no, dpi=144)
    width, height = evidence["width"], evidence["height"]
    if image is None:
        return width, height, None
    with image, BytesIO() as buffer:
        image.save(buffer, format="PNG")
        raw = buffer.getvalue()
        try:
            with path.open("xb") as stream:
                stream.write(raw)
        except FileExistsError:
            if path.is_symlink() or path.read_bytes() != raw:
                raise ValueError("The PDF page image changed. Select a fresh output directory")
        return width, height, dict(id=page_no, path=str(path), size=list(image.size),
                                   image_sha256=sha256(raw).hexdigest(), page_origin=[0, height],
                                   offset=[0, 0], scale=2, view="page")


def _layout(prepared, layout_python, model_directory):
    if not prepared:
        return {}
    # Share the local-parser lock with full Docling conversions.
    lock = Path(__file__).resolve().parents[4] / ".dataforge" / "local-parser.lock"
    with FileLock(lock):
        response = run_docling_worker(Path(layout_python).resolve(), {
            "service": "inline_layout", "action": "detect",
            "model_directory": str(Path(model_directory).resolve()),
            "images": [{"id": item["id"], "path": item["path"]} for item in prepared],
        })
    labels = {box["label"] for item in response.get("images", ()) for box in item["boxes"]}
    # Reuse the worker's frame, identity, coordinate and image digest validation.
    # Map the original pixels with the exact per-axis scale including PDFium rounding.
    _detector_boxes(response, prepared, labels=labels)
    return {item["id"]: item for item in response["images"]}


def discover_paper(pdf, *, layout_python, model_directory, page_directory):
    """Yield 1-based pages and top-left PDF rectangles. Never read annotated regions."""
    import pdfplumber

    pdf = Path(pdf)
    directory = Path(page_directory).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    source = pdf.read_bytes()
    with pdfplumber.open(BytesIO(source)) as document:
        for start in range(0, len(document.pages), 32):
            pages = document.pages[start:start+32]
            prepared = []
            dimensions = {}
            for page in pages:
                number = page.page_number
                path = directory / f"{pdf.stem}-{number}.png"
                width, height, image = _page_image(source, number, path)
                dimensions[number] = width, height
                if image:
                    prepared.append(image)
            detections = _layout(prepared, layout_python, model_directory)
            for page in pages:
                number = page.page_number
                width, height = dimensions[number]
                regions = []
                if number in detections:
                    glyphs = [((g["x0"], g["top"], g["x1"], g["bottom"]), g["fontname"])
                              for g in page.chars if g["text"].strip()]
                    regions = paper_regions(detections[number], width, height, glyphs)
                if not regions:
                    reason = "no_layout" if number in detections else "unsupported_coordinate_space"
                    regions = [dict(kind="other", label=reason, score=0, bbox=[0, 0, width, height])]
                page.close()
                yield dict(page=number, width=width, height=height, regions=regions)
