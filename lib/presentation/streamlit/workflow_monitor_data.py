"""Small, read-only views of the workspace, live requests and one saved candidate."""
from __future__ import annotations

import json
import re

from lib.domain.workflow_quality import SECRET
from lib.domain.workflow_targets import STAGES


_READ_ERRORS = (OSError, ValueError, TypeError, KeyError, AttributeError)
_PRIVATE = re.compile(
    r"""(?ix)\b(?:sk-[\w-]{12,}|hf_[\w-]{12,}|bearer\s+\S+|"""
    r"""(?:api[_-]?key|authorization|password|secret|(?:access[_-]?)?token|system(?:_prompt)?|"""
    r"""developer|author_session|headers|request_options)["'\s]*[:=]|role["'\s]*:\s*["']?(?:system|developer))"""
)


def _safe(value):
    if not isinstance(value, str):
        return ""
    if SECRET.search(value) or _PRIVATE.search(value):
        return ""
    return value.strip()


def _message(value):
    """Extract visible response fields without forwarding the model's JSON envelope."""
    if not isinstance(value, str):
        return ""
    text = value.strip()
    if text.startswith("```json"):
        text = text[7:].removesuffix("```").strip()
    if not text.startswith(("{", "[{")):
        return _safe(text)
    try:
        payload = json.loads(text)
    except (ValueError, RecursionError):
        return ""  # An unfinished object can still contain private metadata.
    if not isinstance(payload, dict) or payload.get("role") in ("system", "developer"):
        return ""
    for body in (payload, payload.get("data"), payload.get("review")):
        if not isinstance(body, dict) or body.get("role") in ("system", "developer"):
            continue
        for field in ("answer", "final_answer", "formal_answer", "content", "user_message",
                      "question", "reason", "replacement", "text"):
            if visible := _safe(body.get(field)):
                return visible
    return ""


def _current_stage(run):
    stages = run.get("stages", {})
    for status in ("running", "failed", "cancelled"):
        for key, stage in stages.items():
            if stage.get("status") == status:
                return key
    for event in reversed(run.get("events", [])):
        if event.get("stage") in stages:
            return event["stage"]
    return next((key for key in reversed(stages) if stages[key].get("status") == "completed"), "")


def inventory(application) -> list[dict]:
    """Inspect only potentially running jobs for a live worker, leaving history cheap."""
    from .task_management_page import _stage_progress

    try:
        runs = application.task_runs()
    except _READ_ERRORS:
        return []
    cards = []
    for run in runs or ():
        if not isinstance(run, dict) or not run.get("id"):
            continue
        run_id, status = run["id"], run.get("status", "")
        active = False
        if status in ("running", "queued"):
            try:
                active = bool(application.is_active(run_id))
                if status == "running" and not active:
                    status = "interrupted"
            except _READ_ERRORS:
                status = "unavailable"
        try:
            stage = _current_stage(run)
            label = run.get("stages", {}).get(stage, {}).get("label")
            done, total = _stage_progress(run)
            calls = sum(row["calls"] for row in (run.get("usage") or {}).values()
                        if isinstance(row, dict) and type(row.get("calls")) is int)
            cards.append(dict(id=run_id, name=_safe(run.get("name")) or run_id[:8],
                              status=status, active=active, targets=list(run.get("targets") or []),
                              updated_at=run.get("updated_at") or run.get("created_at") or "",
                              calls=calls, done=done, total=total, stage=stage,
                              stage_label=_safe(label) or STAGES.get(stage, stage)))
        except _READ_ERRORS:
            continue  # One malformed historical task must not hide the active runs.
    return sorted(cards, key=lambda row: (row["active"], row["updated_at"]), reverse=True)


def streams(application, run_id) -> list[dict]:
    """Keep concurrent requests distinct even when their transport unit labels coincide."""
    try:
        requests = application.read_streams(run_id)
    except _READ_ERRORS:
        return []
    rows = []
    for request in requests or ():
        if not isinstance(request, dict) or not request.get("id"):
            continue
        unit = request.get("candidate_unit_id") or request.get("unit")
        rows.append(dict(id=request["id"], unit=_safe(unit) or request["id"][:8],
                         stage=request.get("stage", ""), role=request.get("role", ""),
                         status=request.get("status", ""), updated_at=request.get("updated_at", ""),
                         text=_message(request.get("text"))[-1200:],
                         reasoning=_safe(request.get("reasoning"))[-1200:]))
    return sorted(rows, key=lambda row: row["status"] != "active")


def _question(application, run_id, turn):
    # The list page retains the beginning of long reading passages. Only the
    # selected question needs a detail read to recover its final paragraph.
    if turn.get("truncated") and turn.get("id") and (
            not turn.get("revision") or len(turn.get("question", "")) >= 1600):
        try:
            page = application.conversation(run_id, item_id=turn["id"])
            turn = next((item for item in page["items"] if item["id"] == turn["id"]), turn)
        except _READ_ERRORS:
            pass
    text = _message(turn.get("question") if turn.get("revision") else turn.get("text")).replace("\r\n", "\n")
    prompt = re.split(r"\n\n(?:用户消息|问题|User message|Question)[：:]\s*\n", text, flags=re.I)
    if len(prompt) > 1:
        return prompt[-1].strip()[:1000]
    if len(text) > 1000 and "\n\n" in text:
        return text.rsplit("\n\n", 1)[-1].strip()[-1000:]
    return text[:1000]


def summary(application, run_id) -> dict:
    """Use one candidate and target, excluding unattached streams and other reviewers."""
    preview = dict(question="", answer="", reasoning="", review="", grade="", score=None,
                   decision="", unit="", stage="", tool="")
    try:
        page = application.conversation(run_id, limit=80)
        recent = [item for item in reversed(page["items"]) if item.get("unit_id") and not item.get("stream_id")]
    except _READ_ERRORS:
        return preview
    verdict = next((item for item in recent if item.get("kind") == "verdict"), {})
    candidate = verdict or next((item for item in recent if item.get("kind") in ("assistant", "user")), None)
    if not candidate:
        return preview
    unit = candidate["unit_id"]
    stage = candidate.get("target") or candidate.get("stage", "")
    turns = [row for row in recent if row["unit_id"] == unit and row.get("stage") == stage]
    user = next((row for row in turns if row.get("kind") == "user"), {})
    author = next((row for row in turns if row.get("revision") or row.get("kind") == "assistant"), {})
    if author.get("revision"):
        user = author
    tool = verdict.get("tool") or next((row["tool"] for row in turns if row.get("tool")), "")
    preview.update(unit=_safe(unit), stage=stage, tool=_safe(tool)[:1000], revised=bool(author.get("revision")),
                   question=_question(application, run_id, user),
                   answer=_message(author.get("content") or author.get("text"))[:1000],
                   reasoning=_safe(author.get("reasoning"))[:1000],
                   review=_message(verdict.get("reason") or verdict.get("text"))[:1000],
                   grade=_safe(verdict.get("grade")), score=verdict.get("score"),
                   decision=_safe(verdict.get("decision") or verdict.get("review_decision")))
    return preview


def publication_info(application, run_id):
    """Only the sealed conversation artifacts can populate the monitor's final tab."""
    from .workflow_conversation_view import delivery_summary

    info = dict(name=run_id[:8], counts={}, status="unverified", partial=False)
    try:
        state = application.state(run_id)
        info["name"] = _safe(state.get("name")) or info["name"]
        active = application.is_active(run_id)
        delivery = delivery_summary(application, run_id, state, active)
        if not delivery:
            return {**info, "status": "running" if active else "unpublished"}
        if delivery["verified"]:
            counts = {target: delivery["counts"][target] for target in ("sft", "multiturn", "cot", "gsm8k", "agent")
                      if delivery["counts"].get(target, 0) > 0}
            return {**info, "status": "ready" if counts else "empty", "counts": counts,
                    "legacy": bool(counts) and "training_question_version" not in application.recipe(run_id),
                    "partial": delivery["partial"]}
    except _READ_ERRORS:
        pass
    return info


def published_record(application, run_id, publication, selection):
    """Read one indexed training row. Never substitute a draft when no release exists."""
    counts = publication["counts"]
    if not counts:
        return publication
    target = selection.get("target")
    if target not in counts:
        target = next(iter(counts))
    offset = min(max(selection.get("offset", 0), 0), counts[target] - 1)
    record = application.artifact_preview(run_id, target, limit=1, offset=offset)[0]
    if target == "agent":
        # The Agent browser decorates its preview with verification evidence.
        # Exclude that sidecar from both the reader and its JSONL view.
        from lib.contexts.workflows.contracts import training_record
        record = training_record("agent", record)
    return {**publication, "target": target, "offset": offset, "record": record}
