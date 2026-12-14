"""Inspect the local Qwen4 reader. No request, restart or configuration write.

Strata 0.1.77, revision 84b1e8307f54, terminal/tools/vision/own:
image_prep.cpp, image_resize.cpp, own_reader.cpp. The Qwen3VL merger uses
16 px patches in 2x2 groups. Other model families must select their own profile.
"""
from dataclasses import dataclass
from hashlib import sha256
from math import ceil, floor
from pathlib import Path
import struct
import tempfile

from lib.contexts.datasets.contracts import visual_readability

ALIGN = 32


@dataclass(frozen=True)
class StrataVision:
    max_tokens: int
    min_tokens: int = 8

    def __post_init__(self):
        if not 0 < self.min_tokens <= self.max_tokens <= 16384:
            raise ValueError("Check the local Strata vision token limits")

    def canvas(self, size):
        # Match smart_resize: std::round on positive inputs, then float32
        # floor/ceil against the original area, not the rounded dimensions.
        import numpy as np

        w, h = size
        nx, ny = (max(1, floor(v / ALIGN + .5)) for v in size)
        area = nx * ny
        if area > self.max_tokens or area < self.min_tokens:
            cap = self.max_tokens if area > self.max_tokens else self.min_tokens
            rounding = floor if area > cap else ceil
            source_px = np.float32(w) * np.float32(h)
            limit_px = np.float32(cap * ALIGN**2)
            beta = np.sqrt(source_px / limit_px if area > cap else limit_px / source_px)
            scaled = (np.float32(v) / beta if area > cap else np.float32(v) * beta for v in size)
            nx, ny = (max(1, rounding(v / np.float32(ALIGN))) for v in scaled)
        return nx * ALIGN, ny * ALIGN

    def preview(self, image):
        """Reconstruct pre-normalization pixels and the non-padding rectangle."""
        from PIL import Image

        canvas = self.canvas(image.size)
        ratio = min(limit / d for limit, d in zip(canvas, image.size))
        size = tuple(min(limit, ceil(d * ratio)) for limit, d in zip(canvas, image.size))
        left, top = ((limit - d) // 2 for limit, d in zip(canvas, size))
        rgb = image.convert("RGB").resize(size, Image.Resampling.BICUBIC)
        padded = Image.new("RGB", canvas, "black")
        padded.paste(rgb, (left, top))
        return padded, (left, top, left + size[0], top + size[1])

    def inspect(self, image, *, page_box=None, text_only=False):
        """Measure ink in the requested region, excluding letterbox padding."""
        return self.measure_preview(*self.preview(image), page_box=page_box, text_only=text_only)

    def measure_preview(self, canvas, box, *, page_box=None, text_only=False):
        x, y, r, b = box
        if page_box:
            x0, top, x1, bottom = page_box
            box = (x + floor((r-x)*x0), y + floor((b-y)*top),
                   x + ceil((r-x)*x1), y + ceil((b-y)*bottom))
        score = visual_readability(canvas.crop(box), text_only=text_only)
        return dict(score, profile="strata-qwen4/1", max_tokens=self.max_tokens, min_tokens=self.min_tokens,
                    grid=[d // ALIGN for d in canvas.size], canvas=list(canvas.size), content=[r-x, b-y],
                    region=list(box), rgb_sha256=sha256(canvas.tobytes()).hexdigest())


def local_reader(port, model, override=None):
    """Match the vision child of this specific listener, never an unrelated engine."""
    if "qwen4" not in model.lower():
        if override is not None:
            raise ValueError("The Strata image profile only supports Qwen4")
        return None
    if override is not None:
        return StrataVision(override)
    import psutil

    try:
        owners = {c.pid for c in psutil.net_connections(kind="tcp")
                  if c.status == psutil.CONN_LISTEN and c.laddr.port == port and c.pid}
        if len(owners) != 1:
            return None
        children = psutil.Process(owners.pop()).children()
        readers = [p for p in children if p.name().lower() in ("strata-vision", "strata-vision.exe")]
        if len(readers) != 1:
            return None
        args = readers[0].cmdline()
    except (OSError, psutil.Error):
        return None

    def number(flag, default):
        return int(args[args.index(flag) + 1]) if flag in args else default

    return StrataVision(number("--max-tokens", 4096) or 4096, number("--min-tokens", 8) or 8)


def observed_grid(image_sha, expected, *, root=None):
    """Read only the SVE1 header keyed by these image bytes. Never read embeddings."""
    root = Path(root) if root is not None else Path(tempfile.gettempdir())
    paths = list(root.glob(f"strata-vision-*/{image_sha[:32]}.sve"))
    if len(paths) != 1:
        return {"status": "unobserved"}
    try:
        with paths[0].open("rb") as stream:
            header = stream.read(20)
        magic, tokens, nx, ny, width = struct.unpack("<4s4I", header)
        if (magic != b"SVE1" or not width or not tokens or nx * ny != tokens
                or paths[0].stat().st_size != 20 + 4 * tokens * width):
            return {"status": "invalid"}
    except (OSError, struct.error):
        return {"status": "unobserved"}
    return {"status": "matched" if [nx, ny] == expected else "mismatch",
            "tokens": tokens, "grid": [nx, ny], "embedding_width": width}
