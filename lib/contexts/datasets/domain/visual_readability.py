"""Screen a decoded text crop for review. These signals cannot certify a transcript."""
import math


def _runs(mask):
    import numpy as np

    return np.flatnonzero(np.diff(np.pad(mask, (1, 1)))).reshape(-1, 2)


def _glyph_height(ink, *, text_only):
    """Estimate typical ink height from occupied column groups within each text band."""
    import numpy as np

    # A bold stem often spans most of a one-line heading. Removing it as a
    # table border leaves only serifs and spuriously tiny glyphs.
    if not text_only:
        ink[ink.mean(axis=1) > .5, :] = False
        ink[:, ink.mean(axis=0) > .5] = False
    heights = []
    for top, bottom in _runs(ink.any(axis=1)):
        band = ink[top:bottom]
        for left, right in _runs(band.any(axis=0)):
            # Stacked numerator and denominator can share x coordinates, but
            # measuring the full stack as one glyph hides very small letters.
            rows = _runs(band[:, left:right].any(axis=1))
            heights.append((rows[:, 1] - rows[:, 0]).max())
    return float(np.median(heights)) if heights else None


def _percentile(histogram, fraction):
    """Use a fixed-size luminance histogram even for high-DPI pages."""
    counts = histogram.cumsum()
    return int(counts.searchsorted(fraction * counts[-1]))


def visual_readability(image, *, rendered_size=None, glyph_height=None, text_only=False):
    """Return an advisory screen for a PIL image, in source and effective input pixels.

    Source glyph height is the typical visible letter height, not font points or
    the height of the whole formula. Enlarging pixels never restores lost detail.
    Use text_only for isolated prose or headings without table rules.
    """
    import numpy as np
    from PIL import Image

    if not isinstance(image, Image.Image) or min(image.size) <= 0:
        raise ValueError("Expected a non-empty PIL image")
    if rendered_size is not None and (
            not isinstance(rendered_size, (tuple, list)) or len(rendered_size) != 2
            or any(type(n) is not int or n <= 0 for n in rendered_size)):
        raise ValueError("Expected positive integer input width and height in pixels")
    if glyph_height is not None and (
            type(glyph_height) not in (int, float) or not math.isfinite(glyph_height) or glyph_height <= 0):
        raise ValueError("Expected positive finite glyph height in pixels")
    if "A" in image.getbands() or "transparency" in image.info:
        image = Image.alpha_composite(Image.new("RGBA", image.size, "white"), image.convert("RGBA"))
    gray = image.convert("L")
    histogram = np.asarray(gray.histogram())
    low, high = (_percentile(histogram, p) for p in (.001, .999))
    contrast = high - low
    issues = []
    strength = 0.0
    source = "provided" if glyph_height is not None else "unknown"
    if contrast == 0:
        issues.append("blank_or_sparse")
    else:
        pixels = np.asarray(gray, dtype=np.int16)
        if glyph_height is None:
            ink = pixels < (low + high) / 2
            glyph_height = _glyph_height(~ink if ink.mean() > .5 else ink, text_only=text_only)
            if glyph_height is not None:
                source = "estimated"
        if contrast < 64:
            issues.append("low_contrast")
        # Measure many edge transitions relative to foreground contrast. White margins
        # and individual high-contrast pixels should not dominate the blur check.
        gradient = sum(np.bincount(np.abs(np.diff(pixels, axis=axis)).ravel(), minlength=256)
                       for axis in (0, 1))
        gradient[:16] = 0
        strength = min(1.0, _percentile(gradient, .90) / contrast)
        if strength < .45:
            issues.append("blurred")
        if glyph_height is None:
            issues.append("glyph_height_unknown")
    scale = min(1.0, rendered_size[1] / image.height) if rendered_size else 1.0
    effective = glyph_height * scale if glyph_height is not None else None
    if glyph_height is not None and glyph_height < 10:
        issues.append("glyph_too_small")
    elif effective is not None and effective < 10:
        issues.append("rendered_glyph_too_small")
    elif glyph_height is not None and rendered_size and glyph_height * rendered_size[0] / image.width < 10:
        issues.append("rendered_glyph_too_narrow")
    return {"status": "review" if issues else "clear", "issues": issues,
            "size": list(image.size), "rendered_size": list(rendered_size) if rendered_size else None,
            "glyph_height": glyph_height, "glyph_height_source": source, "effective_glyph_height": effective,
            "contrast": contrast, "edge_strength": round(strength, 4)}
