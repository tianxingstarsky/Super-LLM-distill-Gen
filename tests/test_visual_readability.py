"""Readability is an image-level warning, independent of transcription accuracy."""
import json

from PIL import Image, ImageDraw, ImageFilter, ImageFont
import pytest

from lib.contexts.datasets.contracts import visual_readability


def _equation(size=32, color=0):
    image = Image.new("L", (size * 15, size * 3), 255)
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=size)
    draw.text((size, size), "x + y =", fill=color, font=font)
    draw.text((size * 8, 0), "432", fill=color, font=font)
    draw.line((size * 7, size * 1.5, size * 11, size * 1.5), fill=color, width=2)
    draw.text((size * 8, size * 1.7), "123", fill=color, font=font)
    return image


def test_stacked_equation_is_measured_without_changing_input_or_inventing_a_render_size():
    image = _equation()
    before = image.tobytes()
    report = visual_readability(image)
    assert report["status"] == "clear" and not report["issues"]
    assert report["glyph_height_source"] == "estimated"
    assert 10 <= report["glyph_height"] <= 32
    assert report["rendered_size"] is None
    assert report["effective_glyph_height"] == report["glyph_height"]
    assert json.loads(json.dumps(report, allow_nan=False)) == report
    assert image.tobytes() == before


def test_review_small_ink_at_either_resolution_without_credit_for_enlargement():
    tiny = _equation(size=10)
    screen = visual_readability(tiny, rendered_size=(600, 120))
    assert "glyph_too_small" in screen["issues"]
    assert screen["effective_glyph_height"] == screen["glyph_height"]
    screen = visual_readability(_equation(), glyph_height=24, rendered_size=(120, 24))
    assert screen["glyph_height_source"] == "provided" and screen["effective_glyph_height"] == 6
    assert screen["status"] == "review" and "rendered_glyph_too_small" in screen["issues"]
    narrow = visual_readability(_equation(), glyph_height=24, rendered_size=(60, 96))
    assert "rendered_glyph_too_narrow" in narrow["issues"]


def test_single_line_title_keeps_bold_stems_and_still_requires_legible_pixels():
    font = ImageFont.load_default(size=46)
    left, top, right, bottom = font.getbbox("Abstract", stroke_width=1)
    title = Image.new("L", (right - left + 4, bottom - top + 4), 255)
    ImageDraw.Draw(title).text((2 - left, 2 - top), "Abstract", font=font, fill=0, stroke_width=1)
    reading = visual_readability(title, text_only=True)
    assert reading["status"] == "clear" and 20 <= reading["glyph_height"] <= title.height
    tiny = title.resize((32, 7), Image.Resampling.LANCZOS)
    assert visual_readability(tiny, text_only=True)["status"] == "review"
    assert "rendered_glyph_too_small" in visual_readability(title, text_only=True, rendered_size=tiny.size)["issues"]
    assert "blurred" in visual_readability(title.filter(ImageFilter.GaussianBlur(2)), text_only=True)["issues"]


def test_blurred_or_upscaled_ink_requires_review_even_after_sharpening():
    source = _equation()
    blur = source.filter(ImageFilter.GaussianBlur(2))
    sharpened = blur.filter(ImageFilter.UnsharpMask(radius=2, percent=200))
    enlarged = source.resize((120, 24), Image.Resampling.LANCZOS).resize(source.size, Image.Resampling.BICUBIC)
    for degraded in (blur, sharpened, enlarged):
        report = visual_readability(degraded, glyph_height=24)
        assert report["status"] == "review" and "blurred" in report["issues"]


def test_background_and_low_contrast_do_not_pass_with_caller_supplied_height():
    transparent = _equation().convert("RGBA")
    transparent.putalpha(0)
    for empty in (transparent, Image.new("L", (90, 30), 0)):
        report = visual_readability(empty, glyph_height=24)
        assert report["status"] == "review" and "blank_or_sparse" in report["issues"]
    faint = visual_readability(_equation(color=215), glyph_height=24)
    assert faint["status"] == "review" and "low_contrast" in faint["issues"]


@pytest.mark.parametrize("options", [
    dict(rendered_size=(0, 200)), dict(rendered_size=(100, True)),
    dict(glyph_height=float("nan")), dict(glyph_height=-1),
])
def test_invalid_measurements_rejected(options):
    with pytest.raises(ValueError):
        visual_readability(_equation(), **options)
