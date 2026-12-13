"""Visual advice is tied to a particular recorded delivery, never an executed action."""
from hashlib import sha256
import json
from xml.etree import ElementTree

from jsonschema import Draft202012Validator

from .agent_trajectory_optimization import recorded_agent_issue
from .authored_submission import strict_tool_schema
from .dialogue import dialogue_digest


def visual_frame_sequence(frames, *, kind, artifact_sha256, image_sha256):
    """Bind an ordered set of views or time samples. Never put host paths into a receipt."""
    if not frames:
        return []
    timed = kind in {"svg_motion", "motion_3d"}
    if len(frames) < 2 or not timed and kind not in {"3d", "character"}:
        raise ValueError("agent_visual_sequence_required")
    sequence = []
    seen = set()
    for frame in frames:
        if frame["artifact_sha256"] != artifact_sha256:
            raise ValueError("agent_render_artifact_mismatch")
        item = {"image_sha256": frame["image_sha256"]}
        if timed:
            t = frame.get("time_ms")
            if type(t) is not int or t < 0 or (sequence and t <= sequence[-1]["time_ms"]):
                raise ValueError("agent_visual_time_order")
            item["time_ms"] = t
        else:
            view = frame.get("view")
            if not isinstance(view, str) or not view or view != view.strip() or view.casefold() in seen:
                raise ValueError("agent_visual_view_required")
            item["view"] = view
            seen.add(item["view"].casefold())
        if "detail" in frame:
            detail = frame["detail"]
            if detail["artifact_sha256"] != artifact_sha256:
                raise ValueError("agent_render_artifact_mismatch")
            if not isinstance(detail.get("region"), str) or not detail["region"].strip():
                raise ValueError("agent_visual_region_required")
            item["detail"] = {"region": detail["region"], "image_sha256": detail["image_sha256"]}
        sequence.append(item)
    if sequence[0]["image_sha256"] != image_sha256:
        raise ValueError("agent_visual_primary_frame_mismatch")
    return sequence


def visual_subject(unit):
    if issue := recorded_agent_issue(unit):
        raise ValueError(issue)
    return {"messages_sha256": dialogue_digest(unit["messages"]),
            "artifact_sha256": sha256(unit["messages"][-1]["content"].encode()).hexdigest()}


def svg_text_elements(artifact):
    """An element's presence does not imply legibility in the render."""
    if not artifact.lstrip().startswith("<svg") or "<!DOCTYPE" in artifact:
        return []
    try:
        root = ElementTree.fromstring(artifact)
    except ElementTree.ParseError:
        return []
    if root.tag not in ("svg", "{http://www.w3.org/2000/svg}svg"):
        return []
    return [{"text": "".join(node.itertext()), **{name: node.get(name) for name in
            ("x", "y", "font-size", "fill") if node.get(name) is not None}}
            for node in root.iter() if node.tag in ("text", "{http://www.w3.org/2000/svg}text")]


def _object(properties):
    return {"type": "object", "properties": properties, "additionalProperties": False, "required": list(properties)}


_TEXT = {"type": "string", "minLength": 1}
_REPORT = _object({
    "preserve": {"type": "array", "items": _TEXT},
    "defects": {"type": "array", "items": _object({key: _TEXT for key in (
        "location", "observed", "impact", "change", "recheck")})},
    "unverified": {"type": "array", "items": _TEXT},
})


def visual_guide_tool():
    return {"type": "function", "function": {"name": "submit_visual_advice", "strict": True,
            "description": "Submit observations for the supplied views or frames only.",
            "parameters": strict_tool_schema(_REPORT)}}


def visual_findings(choice):
    calls = choice["message"].get("tool_calls") or []
    if (choice.get("finish_reason") not in ("stop", "tool_calls") or len(calls) != 1
            or calls[0]["function"]["name"] != "submit_visual_advice"):
        raise ValueError("agent_visual_submission_required")
    report = json.loads(calls[0]["function"]["arguments"])
    if not Draft202012Validator(_REPORT).is_valid(report) or not any(report.values()):
        raise ValueError("agent_visual_incomplete_report")
    fields = report["preserve"] + report["unverified"] + [s for item in report["defects"] for s in item.values()]
    if not all(s.strip() for s in fields):
        raise ValueError("agent_visual_empty_observation")
    return report


def bound_visual_findings(unit, index, advice):
    """Keep hindsight out of earlier assistant calls and reject a stale work product."""
    if (index != len(unit["messages"]) - 1 or not isinstance(advice, dict)
            or not all(isinstance(advice.get(k), str) and advice[k] for k in
                       ("model", "image_sha256", "receipt_sha256", "request_sha256"))
            or any(advice.get(k) != v for k, v in visual_subject(unit).items())
            or advice.get("sha256") != dialogue_digest({k: v for k, v in advice.items() if k != "sha256"})
            or not Draft202012Validator(_REPORT).is_valid(advice.get("findings"))):
        raise ValueError("agent_visual_advice_unbound")
    return advice["findings"]
