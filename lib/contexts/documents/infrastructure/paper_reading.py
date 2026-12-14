"""Programmatic reading of a bounded region, independent of any model output."""
from io import BytesIO
from pathlib import Path
from contextlib import closing, contextmanager, ExitStack
from hashlib import sha256
from math import sqrt

from .docling.math_regions import extract_pdf_page_glyphs, inspect_math_region
from ..domain.equation_layout import equation_marks


def read_paper_region(pdf, page, bbox, kind, *, text_evidence=False):
    with page_reader() as read:
        return read(pdf, page, bbox, kind, text_evidence=text_evidence)


@contextmanager
def page_reader():
    """Reuse only the current page's two independent text views, scoped to a scan."""
    import pdfplumber

    current, glyphs, source = None, None, None
    with ExitStack() as resources:
        def read(pdf, page, bbox, kind, *, text_evidence=False):
            nonlocal current, glyphs, source
            path = Path(pdf)
            stat = path.stat()
            identity = path, stat.st_size, stat.st_mtime_ns, page
            if current != identity:
                resources.close()
                raw = path.read_bytes()
                glyphs = extract_pdf_page_glyphs(raw, page)
                source = None
                if glyphs["status"] != "unsupported_coordinate_space":
                    doc = resources.enter_context(pdfplumber.open(BytesIO(raw), pages=[page]))
                    source = doc.pages[0]
                current = identity
            return _extract_region(glyphs, source, page, bbox, kind, text_evidence)
        yield read


def _extract_region(glyphs, source, page, bbox, kind, text_evidence):
    if not isinstance(bbox, (list, tuple)) or len(bbox) != 4 or any(type(n) not in (int, float) for n in bbox):
        raise ValueError("Use four PDF coordinates measured from the top left")
    x0, y0, x1, y1 = bbox
    if not (0 <= x0 < x1 <= glyphs["width"] and 0 <= y0 < y1 <= glyphs["height"]):
        raise ValueError("PDF region outside the requested page")
    native = inspect_math_region(glyphs, dict(l=x0, t=y0, r=x1, b=y1, coord_origin="TOPLEFT"))
    reading = dict(pdf_sha256=glyphs["source_sha256"], page=page, bbox=list(bbox),
                   page_size=[glyphs["width"], glyphs["height"]],
                   extractor="pdfium+pdfplumber/1", text="", layout="", marks={})
    if native["status"] == "unsupported_coordinate_space":
        return dict(reading, status=native["status"])
    reading["text"] = native["source_text_in_character_order"] or ""
    if source is not None:
        region = source.within_bbox(tuple(bbox))
        # Keep blanks between columns. PDFium's character stream is useful for
        # identifiers but can destroy precisely those spatial relationships.
        reading["layout"] = region.extract_text(layout=True, x_density=4, y_density=8).strip("\n")
        if text_evidence and kind == "paragraph":
            reading["spaced_text"] = region.extract_text(x_tolerance=1, y_tolerance=2)
            reading["contains_math"] = native["contains_math"] or native["review_required"]
        sizes = sorted(g["size"] for g in region.chars if g["text"].strip() and g["size"] > 0)
        if sizes:
            reading["small_type_pt"] = round(sizes[len(sizes) // 10], 3)
        if kind == "equation":
            reading["marks"] = equation_marks([g for g in region.chars if g["text"].strip()])
        if kind == "table":
            grid = region.extract_table()
            if grid:
                reading["cells"] = grid
            if text_evidence:
                reading["table_glyphs"] = [
                    {k: c[k] for k in ("text", "x0", "x1", "top", "bottom", "fontname")}
                    for c in region.chars if c["text"].strip()
                ]
    present = reading["text"].strip() or reading["layout"].strip()
    return dict(reading, status="extracted" if present else "no_text_layer")


def paper_text_pages(pdf):
    """Supply complete word spellings without joining line breaks or reading labels."""
    import pypdfium2 as pdfium

    with closing(pdfium.PdfDocument(pdf)) as document:
        for i in range(len(document)):
            with closing(document[i]) as page, closing(page.get_textpage()) as text:
                yield text.get_text_bounded()


def render_paper_region(pdf, program, max_pixels):
    """Sample the original PDF again, without expanding the source rectangle."""
    import pypdfium2 as pdfium

    raw = Path(pdf).read_bytes()
    if sha256(raw).hexdigest() != program["pdf_sha256"]:
        raise ValueError("PDF changed since extraction")
    x0, y0, x1, y1 = program["bbox"]
    scale = min(8, sqrt(max_pixels / ((x1 - x0) * (y1 - y0))))
    # PDFium first renders the full page. Bound that intermediate allocation too.
    with closing(pdfium.PdfDocument(raw)) as document, closing(document[program["page"] - 1]) as page:
        width, height = page.get_size()
        scale = min(scale, sqrt(32_000_000 / (width * height)))
        crop = (x0, height - y1, width - x1, y0)
        with closing(page.render(scale=scale, crop=crop)) as bitmap, bitmap.to_pil() as image:
            return image.convert("RGB")
