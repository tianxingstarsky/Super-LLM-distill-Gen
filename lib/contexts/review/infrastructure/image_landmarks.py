"""Optional pixel measurements for a reader. No OCR, chart labels or quality decisions."""
from io import BytesIO


def _bands(mask):
    import numpy as np
    edges = np.flatnonzero(np.diff(np.r_[False, mask, False]))
    return zip(edges[::2], edges[1::2])


def _guides(mask, *, bands=False):
    # Group adjacent pixels on thick rules. Ignore small local decorations.
    import numpy as np
    support = mask.mean(axis=1)
    coverage = np.stack([part.mean(axis=1) > .16 for part in np.array_split(mask, 16, axis=1)])
    hits = (support >= .18) & (coverage.mean(axis=0) >= .5)
    return [[int(s), int(e - 1)] if bands else round(float(s + np.argmax(support[s:e]))) for s, e in _bands(hits)
            if e - s < .025 * mask.shape[0]]


def _markers(mask):
    """Locate thick spots along a thinner stroke by box occupancy at several scales."""
    import numpy as np
    integral = np.pad(mask, ((1, 0), (1, 0))).cumsum(0, dtype=np.int32).cumsum(1, dtype=np.int32)
    for k in (8, 5, 4, 3):
        width = max(3, min(mask.shape) * k // 128)
        areas = (integral[width:, width:] + integral[:-width, :-width]
                 - integral[:-width, width:] - integral[width:, :-width])
        peaks = areas >= .85 * width ** 2
        centers = []
        for x, right in _bands(peaks.any(axis=0)):
            if right - x > width * 2:
                continue
            ys, xs = np.nonzero(peaks[:, x:right])
            if np.ptp(ys) <= width * 2:
                half = (width - 1) / 2
                centers.append([round(float(xs.mean() + x + half), 1), round(float(ys.mean() + half), 1)])
        if 3 <= len(centers) <= 32 and centers[-1][0] - centers[0][0] > mask.shape[1] * .3:
            # A dashed rule can contribute many centers at the same height.
            if len(centers) > 8 and np.ptp(np.percentile([p[1] for p in centers], [10, 90])) < width:
                continue
            return centers
    return []


def measure_landmarks(data):
    """Return location candidates only for graphics with clear rules and repeated color marks."""
    import numpy as np
    from PIL import Image
    with Image.open(BytesIO(data)) as image:
        if min(image.size) < 80 or image.width * image.height > 24_000_000:
            return None
        image.thumbnail((1400, 1400))
        pixels = np.asarray(image.convert("RGB"))
    chroma = np.ptp(pixels, axis=2)
    neutral = (chroma < 16) & (pixels[:, :, 0] < 240)
    horizontal = _guides(neutral)
    if not 2 <= len(horizontal) <= 24:
        return None
    # Count flat colors. Photographs rarely have large repeated solid fills.
    colored = pixels[chroma > 48]
    if not colored.size or len(colored) > .45 * chroma.size:
        return None
    colors = (colored.astype(np.int32) @ np.array([65536, 256, 1], dtype=np.int32))
    palette, counts = np.unique(colors, return_counts=True)
    marks, levels = {}, {}
    for i in counts.argsort()[::-1][:6]:
        if counts[i] < chroma.size * .001:
            break
        color = int(palette[i])
        mask = np.all(pixels == [color >> 16, color >> 8 & 255, color & 255], axis=2)
        # Dashed baselines can coincide with a marker. Report their center,
        # not the first colored row (the upper edge of the stroke).
        if lines := _guides(mask, bands=True):
            levels[f"#{color:06x}"] = lines
        if centers := _markers(mask):
            marks[f"#{color:06x}"] = centers
    if marks:
        result = {"size": list(image.size), "horizontal_y": horizontal, "centers_xy_by_rgb": marks}
        if levels:
            result["horizontal_y_by_rgb"] = {color: [(a + b) / 2 for a, b in lines] for color, lines in levels.items()}
            result["reference_y_bands"] = levels
        from .chart_ticks import observe_axes
        if estimate := observe_axes(pixels, result):
            result["axis_ocr"] = estimate
        elif len(horizontal) == 4:
            # A dimensionless ruler. Only a reader who identifies the two
            # interior rules and a linear axis may convert gaps into values.
            top, bottom = horizontal[1:3]
            result["gaps_up_from_lower_interior_line"] = {
                color: [round((bottom - y) / (bottom - top), 3) for _, y in points]
                for color, points in marks.items()}
        return result
    return None
