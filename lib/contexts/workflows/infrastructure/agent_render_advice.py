"""Run the local tutor on the current frame without exposing earlier verdicts."""
from base64 import b64decode
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlsplit

from lib.prompts.agent_visual_guide import MEASURED_VERSION, VERSION, measured_guidance, visual_guide_messages
from ..domain.visual_revision import render_measurements
from ..domain.agent_visual_guide import (
    svg_text_elements, visual_findings, visual_frame_sequence, visual_guide_tool, visual_subject,
)
from ..domain.dialogue import dialogue_digest
from ..domain.tutor_material import attach_exercise, material
from .tutor_dialogue_records import RecordedDialogue
from .tutor_images import freeze_image, local_file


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


def attach_render_views(messages, directory, primary, frames, sequence):
    """Reviewer and editor see the same pixels in the same order, even at loop closure."""
    if len(frames) != len(sequence):
        raise ValueError("agent_visual_sequence_mismatch")
    messages = attach_exercise(messages, primary)
    if not sequence:
        return messages
    parts = messages[-1]["content"]
    for i, (frame, descriptor) in enumerate(zip(frames, sequence, strict=True)):
        if any(frame.get(key) != value for key, value in descriptor.items() if key != "detail"):
            raise ValueError("agent_visual_sequence_mismatch")
        label = ("采样时刻 %d ms" % descriptor["time_ms"] if "time_ms" in descriptor
                 else "视角 " + descriptor["view"])
        if i == 0:
            parts[0]["text"] += "\n" + label
        else:
            url = _verified_image(directory, frame["image"], descriptor["image_sha256"])
            parts.extend(material(label, url))
        if "detail" in descriptor:
            detail = descriptor["detail"]
            closeup = _verified_image(directory, frame["detail"]["image"], detail["image_sha256"])
            parts.extend(material(label + "，同一画面局部：" + detail["region"], closeup))
    return messages


def visual_study_dialogue(directory, studies):
    """Keep follow-ups with their example. A new view never replaces the opening shot."""
    messages = []
    for study in studies:
        for i, turn in enumerate((study, *study.get("followups", ()))):
            question, answer = turn.get("question"), turn.get("explanation")
            if not all(isinstance(s, str) and s.strip() for s in (question, answer)):
                raise ValueError("agent_visual_study_incomplete")
            picture = None
            if i == 0 or "image" in turn or "image_sha256" in turn:
                picture = _verified_image(directory, turn["image"], turn["image_sha256"])
            if "source" in turn or "source_sha256" in turn:
                # Trusted teaching code is read as text, never executed. Normalize Git checkout line endings.
                source = local_file(Path(directory), turn["source"]).read_text(encoding="utf-8-sig")
                if sha256(source.encode()).hexdigest() != turn["source_sha256"]:
                    raise ValueError("agent_visual_source_mismatch")
                answer += "\n" + source
            messages.extend([{"role": "user", "content": material(question, picture)},
                             {"role": "assistant", "content": answer}])
    return messages


def inspect_agent_render(endpoint, unit, *, directory, image, artifact_sha256, image_sha256, kind, output,
                         studies=(), inspection=None, frames=(), render_snapshot=None):
    """Accept only a host-supplied PNG/JPEG and the two fingerprints from the render job."""
    subject = visual_subject(unit)
    if subject["artifact_sha256"] != artifact_sha256 or kind not in {
            "graphic", "ui", "3d", "character", "svg_motion", "motion_3d"}:
        raise ValueError("agent_render_artifact_mismatch")
    url = _verified_image(directory, image, image_sha256)
    sequence = visual_frame_sequence(frames, kind=kind, artifact_sha256=artifact_sha256, image_sha256=image_sha256)
    if sequence and frames[0]["image"] != image:
        raise ValueError("agent_visual_primary_frame_mismatch")
    measurements = []
    if inspection is not None:
        if inspection.get("sha256") != artifact_sha256 or inspection.get("png_sha256") != image_sha256:
            raise ValueError("agent_render_inspection_mismatch")
        measurements = [{k: label[k] for k in ("text", "box", "contrast", "hiddenCorePixels") if k in label}
                        for label in inspection["labels"]]
    requests = [turn["content"] for turn in unit["messages"] if turn["role"] == "user"]
    # Reference objects leaked into findings when example images shared the
    # review window. Only transferable criteria may follow the author here.
    criteria = [study["criterion"] for study in studies]
    if not all(isinstance(item, str) and item.strip() for item in criteria):
        raise ValueError("agent_visual_criterion_incomplete")
    messages = visual_guide_messages(kind, requests, labels=svg_text_elements(unit["messages"][-1]["content"]),
                                     criteria=criteria, measurements=measurements)
    if render_snapshot is not None:
        readings = render_measurements(render_snapshot, kind=kind, artifact_sha256=artifact_sha256,
                                       image_sha256=image_sha256, sequence=sequence)
        messages[-1]["content"] += measured_guidance(readings)
    messages = attach_render_views(messages, directory, url, frames, sequence)
    if endpoint.http(endpoint.root + "/props").get("modalities", {}).get("vision") is not True:
        raise ValueError("agent_vision_not_confirmed")
    tools = [visual_guide_tool()]
    scope = {**subject, "image_sha256": image_sha256, "kind": kind,
             "prompt_version": MEASURED_VERSION if render_snapshot is not None else VERSION,
             "model": endpoint.model, "request_sha256": dialogue_digest([messages, tools]),
             "study_count": len(criteria)}
    if sequence:
        scope["frames"] = sequence
    if render_snapshot is not None:
        scope["render_sha256"] = render_snapshot["sha256"]
    path = Path(output) / dialogue_digest(scope)
    review = RecordedDialogue(path, endpoint)
    choice = review.submit(1, "reviewer", messages, tools)
    advice = {**scope, "receipt_sha256": review.chain[0], "findings": visual_findings(choice)}
    return {**advice, "sha256": dialogue_digest(advice)}
