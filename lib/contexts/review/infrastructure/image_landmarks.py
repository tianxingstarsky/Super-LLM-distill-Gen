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


def _curve_samples(masks, horizontal, neutral):
    """Sample aligned panels only where distinct narrow strokes persist across columns."""
    import numpy as np
    if len(masks) < 2 or len(horizontal) < 3:
        return []
    steps = np.diff(horizontal)
    spacing = np.median(steps)
    if spacing < 12 or np.max(abs(steps - spacing)) > .12 * spacing:
        return []
    # Multiple disjoint runs of one color can be text, a key or another curve.
    # Discard the whole column for that color instead of averaging across them.
    top, bottom = horizontal[0], horizontal[-1]
    width = neutral.shape[1]
    present = np.zeros(width, dtype=int)
    traces = {}
    for rgb, mask in masks.items():
        strip = mask[top:bottom + 1]
        thickness = strip.sum(axis=0)
        present += thickness > 0
        first = strip.argmax(axis=0) + top
        last = bottom - strip[::-1].argmax(axis=0)
        y = (first + last) / 2
        # Exclude strokes clipped by the measurement window.
        narrow = ((first > top) & (last < bottom) & (thickness == last - first + 1)
                  & (thickness <= max(3, .15 * spacing)))
        # Test local continuity before selecting the actual measurement column.
        continuous = narrow[1:] & narrow[:-1] & (np.abs(np.diff(y)) <= 2)
        stable = np.convolve(continuous, np.ones(4), mode="valid") == 4
        traces[rgb] = y, np.pad(stable, 2), thickness

    # Short gaps at crossings should not split a panel. Longer gutters should.
    window = max(5, width // 48)
    shared = np.convolve(present >= 2, np.ones(window), mode="same") >= .6 * window
    samples = []
    for start, end in _bands(shared):
        span = end - start
        if span < max(48, .15 * width):
            continue
        if any(neutral[max(0, y - 1):y + 2, start:end].any(axis=0).mean() < .18 for y in horizontal):
            continue
        columns = np.arange(start, end)
        panel = {}
        for rgb, (y, stable, thickness) in traces.items():
            supported = columns[stable[columns]]
            if len(supported) < .55 * span:
                continue
            if np.ptp(np.percentile(y[supported], [5, 95])) < .1 * spacing:
                continue  # flat rules
            panel[rgb] = y, stable & (thickness >= 2)
        if len(panel) < 2:
            continue
        available = columns[np.logical_and.reduce([ok[columns] for _, ok in panel.values()])]
        if not len(available):
            continue
        group = []
        for fraction in (.5, .82, .985):
            target = start + fraction * (span - 1)
            x = int(available[np.argmin(abs(available - target))])
            if abs(x - target) > .06 * span:
                continue
            centers = {rgb: float(y[x]) for rgb, (y, _) in panel.items()}
            nearby = set()
            for center in centers.values():
                i = np.searchsorted(horizontal, center)
                nearby.update(horizontal[i - 1:i + 1])
            group.append({"x": x, "y_by_rgb": centers, "nearby_horizontal_y": sorted(nearby)})
        if len(group) >= 2:
            samples.extend(group)
    return samples


def measure_landmarks(data):
    """Return location candidates only for graphics with clear rules and repeated color marks or strokes."""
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
    marks, levels, masks = {}, {}, {}
    for i in counts.argsort()[::-1][:6]:
        if counts[i] < chroma.size * .001:
            break
        color = int(palette[i])
        mask = np.all(pixels == [color >> 16, color >> 8 & 255, color & 255], axis=2)
        masks[f"#{color:06x}"] = mask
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
    if samples := _curve_samples(masks, horizontal, neutral):
        return {"size": list(image.size), "horizontal_y": horizontal, "curve_samples": samples}
    return None
