"""Bind the actual source and rendered pixels to a host's render manifest."""
from base64 import b64decode
from hashlib import sha256
from io import BytesIO
from pathlib import Path

from .tutor_images import local_file
from .agent_render_advice import _verified_image
from ..domain.agent_visual_guide import visual_frame_sequence
from ..domain.experience_evolution import digest


def capture_visual_render(directory, source, *, brief, kind, artifact_sha256, renderer_sha256,
                          views, author_receipt_sha256, measurements):
    """Host-supplied paths stay local. Treat source as bytes, never execute it."""
    from PIL import Image

    root = Path(directory)
    content = local_file(root, source).read_bytes()
    if sha256(content).hexdigest() != artifact_sha256:
        raise ValueError("agent_render_artifact_mismatch")
    if not views or not brief.strip():
        raise ValueError("visual_render_incomplete")
    for fingerprint in (renderer_sha256, author_receipt_sha256):
        if len(fingerprint) != 64 or any(c not in "0123456789abcdef" for c in fingerprint):
            raise ValueError("visual_render_receipt_required")
    if len(views) == 1 and kind in {"graphic", "ui"}:
        if views[0]["artifact_sha256"] != artifact_sha256:
            raise ValueError("agent_render_artifact_mismatch")
        sequence = [{"view": "canvas", "image_sha256": views[0]["image_sha256"]}]
    else:
        sequence = visual_frame_sequence(views, kind=kind, artifact_sha256=artifact_sha256,
                                         image_sha256=views[0]["image_sha256"])
    for descriptor, frame in zip(sequence, views, strict=True):
        if "detail" in descriptor:
            raise ValueError("visual_revision_requires_full_frames")
        url = _verified_image(root, frame["image"], descriptor["image_sha256"])
        with Image.open(BytesIO(b64decode(url.split(",", 1)[1]))) as image:
            descriptor["size"] = list(image.size)
            descriptor["pixels_sha256"] = sha256(image.convert("RGBA").tobytes()).hexdigest()
    if (measurements.get("artifact_sha256") != artifact_sha256 or
            measurements.get("image_hashes") != [frame["image_sha256"] for frame in sequence]):
        raise ValueError("visual_revision_measurements_unbound")
    body = {"kind": kind, "brief": brief, "renderer_sha256": renderer_sha256, "views": sequence,
            "method": measurements["method"], "metrics": dict(measurements["metrics"]),
            "artifact_sha256": artifact_sha256, "author_receipt_sha256": author_receipt_sha256}
    return {**body, "sha256": digest(body), "source": content.decode("utf-8")}
