"""Check raw pixel evidence without OCR, external pictures, or a model."""
from io import BytesIO
import json

from PIL import Image, ImageDraw
import pytest

from lib.contexts.review.infrastructure.image_landmarks import measure_landmarks


@pytest.fixture(scope="session", autouse=True)
def mock_llm_server():
    """These geometry checks are entirely local."""
    yield


def _plot(*, flat=False, duplicate=False, grid=True):
    image = Image.new("RGB", (720, 320), "white")
    draw = ImageDraw.Draw(image)
    for start in (20, 400):
        if grid:
            for y in (20, 80, 140, 200, 260):
                draw.line((start, y, start + 280, y), fill="gray")
        for color, first, last in (("#9e42bf", 60, 160), ("#db8717", 128, 221)):
            if flat:
                last = first
            if start == 400:
                first, last = last, first
            draw.line((start, first, start + 280, last), fill=color, width=4)
            if duplicate:
                draw.line((start, first + 22, start + 280, last + 22), fill=color, width=4)
    data = BytesIO()
    image.save(data, "PNG")
    return data.getvalue()


def test_two_continuous_panels_report_same_column_stroke_centers():
    result = json.loads(json.dumps(measure_landmarks(_plot())))
    assert set(result) == {"size", "horizontal_y", "curve_samples"}
    assert result["size"] == [720, 320]
    assert result["horizontal_y"] == [20, 80, 140, 200, 260]
    samples = result["curve_samples"]
    assert all(20 <= p["x"] <= 300 or 400 <= p["x"] <= 680 for p in samples)
    for start in (20, 400):
        panel = [p for p in samples if start <= p["x"] <= start + 280]
        assert 2 <= len(panel) <= 3
        assert panel[-1]["x"] >= start + 260
        for point in panel:
            fraction = (point["x"] - start) / 280
            if start == 400:
                fraction = 1 - fraction
            assert point["y_by_rgb"] == pytest.approx(
                {"#9e42bf": 60 + 100 * fraction, "#db8717": 128 + 93 * fraction}, abs=1)
            for y in point["y_by_rgb"].values():
                assert max(g for g in result["horizontal_y"] if g <= y) in point["nearby_horizontal_y"]
                assert min(g for g in result["horizontal_y"] if g >= y) in point["nearby_horizontal_y"]


@pytest.mark.parametrize("options", [{"flat": True}, {"grid": False}, {"duplicate": True}])
def test_rules_missing_grid_and_ambiguous_bands_have_no_curve_readout(options):
    assert measure_landmarks(_plot(**options)) is None
