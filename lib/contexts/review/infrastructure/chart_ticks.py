"""Optional offline OCR of numeric ticks. Supply measurements, never a verdict."""
from functools import lru_cache
from pathlib import Path
import logging
import re
from threading import Lock

_LOCK = Lock()
_WEIGHTS = {"Det": "PP-OCRv6_det_small.onnx", "Rec": "PP-OCRv6_rec_small.onnx",
            "Cls": "ch_ppocr_mobile_v2.0_cls_mobile.onnx"}


@lru_cache(maxsize=1)
def _reader():
    try:
        import rapidocr
        import onnxruntime  # noqa: F401
    except ImportError:
        return None
    folder = Path(rapidocr.__file__).parent / "models"
    paths = {f"{role}.model_path": str(folder / name) for role, name in _WEIGHTS.items()}
    if not all(Path(name).is_file() for name in paths.values()):
        return None
    return rapidocr.RapidOCR(params={**paths, "Global.log_level": "error",
        "EngineConfig.onnxruntime.intra_op_num_threads": 2, "EngineConfig.onnxruntime.inter_op_num_threads": 1})


def observe_axes(pixels, measurements):
    # OCR is optional: never interrupt the original image request or fetch weights.
    try:
        with _LOCK:
            reader = _reader()
            if reader is None:
                return None
            result = reader(pixels[:, :, ::-1].copy())  # RGB to BGR
    except Exception as exc:
        logging.getLogger(__name__).warning("Optional tick reader unavailable (%s)", type(exc).__name__)
        return None
    if not result.txts:
        return None
    ticks = [(text, *map(float, box.mean(axis=0)))
             for text, box, confidence in zip(result.txts, result.boxes, result.scores)
             if confidence >= .9 and re.fullmatch(r"[+-]?[0-9]{1,10}(?:[.][0-9]+)?", text)]
    return align_axes(ticks, measurements)


def align_axes(ticks, measurements):
    """Match label centers against grid lines and markers in one image coordinate system."""
    width, height = measurements["size"]
    rows = measurements["horizontal_y"]
    series = measurements["centers_xy_by_rgb"]
    left = min(x for marks in series.values() for x, _ in marks)
    # No interpolation on ambiguous axes or inconsistent readings.
    y_ticks = {}
    for y in rows:
        labels = [(label, x) for label, x, cy in ticks if x < left and abs(cy - y) <= .015 * height]
        if len(labels) == 1:
            y_ticks[y] = labels[0]
    if len(y_ticks) < 2 or max(x for _, x in y_ticks.values()) - min(x for _, x in y_ticks.values()) > .04 * width:
        return None
    top, bottom = min(y_ticks), max(y_ticks)
    upper, lower = float(y_ticks[top][0]), float(y_ticks[bottom][0])
    if upper <= lower:
        return None
    def linear(y):
        return round(lower + (bottom - y) * (upper - lower) / (bottom - top), 5)
    if any(abs(linear(y) - float(label)) > (upper - lower) * .01 for y, (label, _) in y_ticks.items()):
        return None
    aligned = {}
    for color, points in series.items():
        samples = []
        for x, y in points:
            # A legend swatch normally has no corresponding tick below it.
            labels = [label for label, cx, cy in ticks if rows[-1] < cy < rows[-1] + .12 * height
                      and abs(cx - x) <= .012 * width]
            if len(labels) == 1:
                # A marker center inside a stroke's vertical extent does not
                # establish a strict ordering at this rendering resolution.
                bands = measurements.get("reference_y_bands", {})
                overlaps = [rgb for rgb, lines in bands.items() if rgb != color
                            and any(low <= y <= high for low, high in lines)]
                samples.append({"tick": labels[0], "x": x, "y": y, "value": linear(y),
                                **({"within_stroke": overlaps} if overlaps else {})})
        if len(samples) >= 3 and len({s["tick"] for s in samples}) == len(samples):
            aligned[color] = samples
    if not aligned:
        return None
    return {"y_ticks": [{"y": y, "label": label} for y, (label, _) in y_ticks.items()],
            "series_if_linear": aligned,
            "horizontal_if_linear": {key: [linear(y) for y in lines]
                                     for key, lines in measurements.get("horizontal_y_by_rgb", {}).items()}}
