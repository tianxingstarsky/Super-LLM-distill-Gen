"""Run the local tutor on the current frame without exposing earlier verdicts."""
from base64 import b64decode
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlsplit

from lib.prompts.agent_visual_guide import VERSION, visual_guide_messages
from ..domain.agent_visual_guide import svg_text_elements, visual_findings, visual_guide_tool, visual_subject
from ..domain.dialogue import dialogue_digest
from .tutor_dialogue_records import RecordedDialogue
from .tutor_images import freeze_image


def _verified_image(directory, image, expected):
    url = freeze_image(Path(directory), image)
    if sha256(b64decode(url.split(",", 1)[1])).hexdigest() != expected:
        raise ValueError("agent_render_image_mismatch")
    return url


def bound_author_image(client, directory, image, payload):
    """Never silently turn a visual review into an ungrounded text-only handoff."""
    server = getattr(client, "base_url", "") or getattr(getattr(client, "client", None), "base_url", "")
    if (urlsplit(str(server)).hostname not in {"localhost", "127.0.0.1", "::1"}
            or client.model != payload["visual_model"]):
        raise ValueError("agent_visual_author_mismatch")
    if directory is None or not image:
        raise ValueError("agent_visual_frame_required")
    return _verified_image(directory, image, payload["visual_image_sha256"])


def inspect_agent_render(endpoint, unit, *, directory, image, artifact_sha256, image_sha256, kind, output):
    """Accept only a host-supplied PNG/JPEG and the two fingerprints from the render job."""
    subject = visual_subject(unit)
    if subject["artifact_sha256"] != artifact_sha256 or kind not in {"graphic", "ui", "3d"}:
        raise ValueError("agent_render_artifact_mismatch")
    url = _verified_image(directory, image, image_sha256)
    if endpoint.http(endpoint.root + "/props").get("modalities", {}).get("vision") is not True:
        raise ValueError("agent_vision_not_confirmed")
    requests = [turn["content"] for turn in unit["messages"] if turn["role"] == "user"]
    messages = visual_guide_messages(kind, requests, labels=svg_text_elements(unit["messages"][-1]["content"]))
    tools = [visual_guide_tool()]
    scope = {**subject, "image_sha256": image_sha256, "kind": kind, "prompt_version": VERSION,
             "model": endpoint.model, "request_sha256": dialogue_digest([messages, tools])}
    path = Path(output) / dialogue_digest(scope)
    review = RecordedDialogue(path, endpoint, image=url)
    choice = review.submit(1, "reviewer", messages, tools)
    advice = {**scope, "receipt_sha256": review.chain[0], "findings": visual_findings(choice)}
    return {**advice, "sha256": dialogue_digest(advice)}
