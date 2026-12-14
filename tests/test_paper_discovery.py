"""Coverage and evidence regressions for automatic paper layout."""
from hashlib import sha256
from pathlib import Path

from PIL import Image
import pytest

from lib.contexts.documents.domain.paper_regions import paper_regions
from lib.contexts.documents.infrastructure import paper_discovery


def _box(label, *coordinates):
    return {"label": label, "score": .9, "coordinate": list(coordinates)}


def test_display_tag_below_baseline_stays_with_formula_and_inline_math_stays_in_prose():
    layout = {"size": [1191, 1684], "boxes": [
        _box("display_formula", 156, 914, 558, 992),
        _box("formula_number", 552, 988, 580, 1012),
        _box("text", 611, 914, 1055, 1016),
        _box("inline_formula", 654, 934, 737, 953),
    ]}
    formula, paragraph = paper_regions(layout, 595.276, 841.89, [])
    assert formula["kind"] == "equation" and formula["number"]
    assert 290 < formula["bbox"][2] < paragraph["bbox"][0]
    assert formula["bbox"][3] > 506 and paragraph["kind"] == "paragraph"


def test_duplicate_line_only_becomes_contained_after_snapping_and_code_is_not_math():
    layout = {"size": [200, 200], "boxes": [
        _box("text", 0, 0, 100, 60),
        _box("text", 0, 44, 100, 63),
        _box("display_formula", 112, 0, 200, 40),
        _box("display_formula", 112, 80, 200, 100),
    ]}
    glyphs = [((5, 7, 13, 16), "Times"), ((5, 49, 13, 58), "Times"),
              ((120, 10, 130, 20), "YFCFET+NimbusMonL-Regu"), ((120, 85, 130, 95), "CMMI10")]
    rows = paper_regions(layout, 200, 200, glyphs)
    assert [(row["kind"], row["label"]) for row in rows] == [
        ("paragraph", "text"), ("other", "nested_duplicate"),
        ("other", "monospaced_display"), ("equation", "display_formula")]


def test_page_discovery_keeps_empty_pages_and_rejects_changed_frames(tmp_path, monkeypatch):
    pdf = tmp_path / "two.pdf"
    Image.new("RGB", (200, 300), "white").save(
        pdf, resolution=144, save_all=True, append_images=[Image.new("RGB", (200, 300), "gray")])

    def detect(_, request):
        pages = []
        for item in request["images"]:
            png = Path(item["path"])
            with Image.open(png) as image:
                pages.append(dict(id=item["id"], image_sha256=sha256(png.read_bytes()).hexdigest(),
                                  size=list(image.size), boxes=[_box("table", 10, 20, 190, 120)] if not pages else []))
        return dict(protocol=1, network_disabled=True, images=pages)

    monkeypatch.setattr(paper_discovery, "run_docling_worker", detect)
    config = dict(layout_python=tmp_path, model_directory=tmp_path, page_directory=tmp_path)
    page, empty = paper_discovery.discover_paper(pdf, **config)
    assert page["page"] == 1 and page["regions"][0]["bbox"] == [3.5, 8., 96.5, 62.]
    assert empty["page"] == 2 and empty["regions"][0]["label"] == "no_layout"
    (tmp_path / "two-2.png").write_bytes(b"another source")
    with pytest.raises(ValueError, match="changed"):
        list(paper_discovery.discover_paper(pdf, **config))
