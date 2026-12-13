"""A change of pixels is evidence of an edit, never a verdict on its quality."""
from hashlib import sha256
from math import isfinite

from .experience_evolution import digest, canonical
from .reasoning_bank import verdict_only


def _render_identity(render):
    body = {k: v for k, v in render.items() if k not in {"source", "sha256"}}
    if (digest(body) != render["sha256"]
            or sha256(render["source"].encode()).hexdigest() != body["artifact_sha256"]):
        raise ValueError("visual_revision_render_changed")
    if (not render["method"].strip() or not render["metrics"]
            or any(not name.strip() or type(value) not in (int, float) or not isfinite(value)
                   for name, value in render["metrics"].items())):
        raise ValueError("visual_revision_measurements_incomparable")
    return [{k: v for k, v in frame.items() if k not in {"image_sha256", "pixels_sha256"}}
            for frame in body["views"]]


def render_measurements(render, *, kind, artifact_sha256, image_sha256, sequence):
    """Expose only measurements of the current artifact and the exact reviewed views."""
    _render_identity(render)
    frames = sequence or [{"image_sha256": image_sha256}]
    if (kind != render["kind"] or render["artifact_sha256"] != artifact_sha256
            or len(frames) != len(render["views"]) or any(
                view.get(field) != frame[field] for frame, view in zip(frames, render["views"], strict=True)
                for field in ("image_sha256", "view", "time_ms") if field in frame)):
        raise ValueError("visual_revision_measurements_unbound")
    return {"method": render["method"], "metrics": dict(render["metrics"])}


def visual_revision_episode(kind, before, after, *, feedback, evidence, decision):
    viewpoints = _render_identity(before)
    if (viewpoints != _render_identity(after) or before["kind"] != kind or after["kind"] != kind
            or before["brief"] != after["brief"] or before["renderer_sha256"] != after["renderer_sha256"]):
        raise ValueError("visual_revision_incomparable")
    if decision not in {"improved", "regressed", "uncertain"} or not feedback.strip() or verdict_only(evidence):
        raise ValueError("visual_revision_evidence_required")
    if before["author_receipt_sha256"] == after["author_receipt_sha256"]:
        raise ValueError("visual_revision_same_request")
    if before["method"] != after["method"] or before["metrics"].keys() != after["metrics"].keys():
        raise ValueError("visual_revision_measurements_incomparable")
    changed = [label for label, first, last in zip(viewpoints, before["views"], after["views"], strict=True)
               if first["pixels_sha256"] != last["pixels_sha256"]]
    if not changed or before["artifact_sha256"] == after["artifact_sha256"]:
        decision = "uncertain"
    # Keep complete sources in the observation. Induction uses the proof of change and
    # the concrete critique, without presenting the critic as the original author.
    trail = {"kind": kind, "before": before["sha256"], "after": after["sha256"],
             "changed_views": changed, "decision": decision}
    messages = [{"role": "user", "content": before["brief"]},
                {"role": "assistant", "content": canonical({"views": viewpoints, "method": before["method"],
                                                            "original_measurements": before["metrics"]})},
                {"role": "user", "content": canonical({"visual_coach_feedback": feedback})},
                {"role": "assistant", "content": canonical({"changed_views": changed,
                                                            "revised_measurements": after["metrics"]})}]
    episode = {"id": digest(trail), "target": "agent", "agent_episode_projection_version": 1,
               "visual_revision": trail, "conversation": {"messages": messages},
               "review_observation": {"evidence": evidence}}
    if decision != "uncertain":
        episode["review_observation"]["verdict"] = {
            "keep": decision == "improved", "reason": "Visual change only. " + evidence}
    return episode
