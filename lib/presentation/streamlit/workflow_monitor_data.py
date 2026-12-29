"""Read-only task cards, paged workflow history and on-demand message details."""
from __future__ import annotations

import json
import re
from time import monotonic

from lib.domain.workflow_quality import SECRET
from lib.domain.workflow_targets import STAGES
from lib.domain.workflow_production import delivery_goals
from .task_catalog import ATTENTION_LABELS, catalog_runs, group_name, stage_progress, status_label
from .workflow_images import question_previews


_READ_ERRORS = (OSError, ValueError, TypeError, KeyError, AttributeError)
_STREAM_PREVIEW = 1200
_CARD_PREVIEW = 1000
_OPERATIONS = {
    "workflow.start": ("启动工作流", "Start workflow"),
    "workflow.resume": ("恢复工作流", "Resume workflow"),
    "runs.execute": ("执行工作流", "Run workflow"),
    "runs.cancel": ("提交停止请求", "Request stop"),
    "runs.supervise": ("核对运行进度", "Check progress"),
    "runs.inspect": ("检查任务状态", "Inspect task"),
    "runs.live": ("查看在制样本", "Inspect drafts"),
    "runs.discussion": ("查看讨论", "Read discussion"),
    "runs.events": ("查看运行记录", "Read events"),
    "runs.streams": ("查看模型输出", "Read model output"),
    "runs.stream_delta": ("查看新增输出", "Read stream updates"),
    "runs.preview": ("查看交付样本", "Preview samples"),
    "runs.quality": ("检查交付清单", "Inspect package"),
}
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


def active_watchers(activity, *, active):
    """A live delegated watch is distinct from a worker, a past read or an unanswered note."""
    if not active:
        return []
    return list(dict.fromkeys(
        op["actor"] for op in activity
        if op.get("parent_actor") and op.get("actor")
        and op.get("action") == "runs.supervise" and op.get("status") == "running"
    ))


def supervision(application, run_id, *, cache=None, active=False):
    """Read operations even if a run's production counters have not changed."""
    if (cache is not None and cache.get("supervision_active") == active
            and monotonic() < cache.get("supervision_until", 0)):
        return cache["supervision"]
    activity = []
    try:
        for op in application.activity(run_id):
            if op["action"] in _OPERATIONS:
                zh, en = _OPERATIONS[op["action"]]
                activity.append(dict(op, label=zh, label_en=en))
    except _READ_ERRORS:
        pass
    try:
        notes = application.discussion(run_id)
    except _READ_ERRORS:
        notes = []
    if cache is not None:
        cache.update(supervision=(activity, notes), supervision_active=active,
                     supervision_until=monotonic() + (2 if active else 8))
    return activity, notes


def _message(value, *, reasoning=False, stage=""):
    """Extract visible response fields without forwarding the model's JSON envelope."""
    if not isinstance(value, str):
        return ""
    text = value.strip()
    if text.startswith("```json"):
        text = text[7:].removesuffix("```").strip()
    if not re.match(r"^(?:\{|\[\s*\{)", text):
        return _safe(text)
    try:
        payload = json.loads(text)
    except (ValueError, RecursionError):
        return ""  # An unfinished object can still contain private metadata.
    if not isinstance(payload, dict) or payload.get("role") in ("system", "developer"):
        return ""
    fields = ("reasoning", "reasoning_content") if reasoning else (
        "answer", "final_answer", "formal_answer", "content", "user_message",
        "question", "reason", "replacement", "text")
    for body in (payload, payload.get("data"), payload.get("review")):
        if not isinstance(body, dict) or body.get("role") in ("system", "developer"):
            continue
        for field in fields:
            if visible := _safe(body.get(field)):
                return visible
        if not reasoning and stage == "director" and isinstance(body.get("tasks"), list):
            # A completed plan contains both public questions and private author instructions.
            return "\n".join(question for task in body["tasks"] if isinstance(task, dict)
                             and task.get("role") not in ("system", "developer")
                             and (question := _safe(task.get("question"))))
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


def _recent_yield(production, goals):
    """Count committed receipts only. Each goal already includes its pooled targets."""
    histories = production.get("yield_history")
    if not isinstance(histories, dict):
        return {}
    rounds, accepted = None, 0
    for goal in goals:
        history = histories.get(goal)
        if not isinstance(history, list) or not history:
            return {}
        window = history[-6:]
        if any(not isinstance(row, dict) or type(row.get("round")) is not int
               or type(row.get("eligible")) is not int or row["eligible"] < 0 for row in window):
            return {}
        sequence = [row["round"] for row in window]
        if rounds is None:
            rounds = list(range(sequence[-1] - len(window) + 1, sequence[-1] + 1))
        if sequence != rounds:
            return {}
        accepted += sum(row["eligible"] for row in window)
    return {"recent": {"rounds": len(rounds), "eligible": accepted}}


def production_progress(run):
    """Read the committed goal counters, not the current round's grade or package."""
    production = run.get("production")
    if not isinstance(production, dict):
        return None
    goals = production.get("goals")
    if not isinstance(goals, dict) or not goals:
        return None
    # Adaptive SFT already pools single- and multi-turn records in its goal.
    # Never infer totals from the candidate count or sum recovered rounds again.
    eligible = target = 0
    for item in goals.values():
        if not isinstance(item, dict):
            return None
        limit, count = item.get("goal"), item.get("eligible", 0)
        if type(limit) is not int or limit <= 0 or type(count) is not int or count < 0:
            return None
        target += limit
        eligible += count
    progress = dict(eligible=eligible, target=target)
    for key in ("round", "attempted"):
        value = production.get(key)
        if type(value) is int and value >= 0:
            progress[key] = value
    queue = run.get("round_recovery")
    pending = queue.get("pending") if isinstance(queue, dict) else None
    if (run.get("status") == "running" and isinstance(pending, list) and pending
            and type(pending[0]) is int and pending[0] > 0):
        progress["recovering"] = pending[0]
    else:
        progress.update(_recent_yield(production, goals))
    return progress


def inventory(application, *, run_id="") -> list[dict]:
    """Inspect only potentially running jobs for a live worker, leaving history cheap."""
    try:
        runs = catalog_runs(application, run_id=run_id)
    except _READ_ERRORS:
        return []
    cards = []
    for run in runs or ():
        if not isinstance(run, dict) or not run.get("id"):
            continue
        run_id, status = run["id"], run.get("status", "")
        active = bool(run.get("active"))
        try:
            stage = _current_stage(run)
            label = run.get("stages", {}).get(stage, {}).get("label")
            done, total = stage_progress(run)
            calls = sum(row["calls"] for row in (run.get("usage") or {}).values()
                        if isinstance(row, dict) and type(row.get("calls")) is int)
            tool = next((e for e in reversed(run.get("events", [])) if e.get("tool")), {})
            sources = run.get("source_names") or []
            source = _safe(sources[0]).replace("\\", "/").rsplit("/", 1)[-1] if sources else ""
            cards.append(dict(id=run_id, name=_safe(run.get("name")) or run_id[:8],
                              task_group=_safe(group_name(run)) or run_id[:8],
                              status_label=status_label(run),
                              attention_kind=run.get("attention_kind") if run.get("attention_kind") in ATTENTION_LABELS else "",
                              source=source + (f" +{len(sources)-1}" if len(sources) > 1 else ""),
                              tool=_safe(tool.get("tool")), tool_at=tool.get("at", ""),
                              inputs_blocked=bool(run.get("inputs_blocked")),
                              accepts=bool(run.get("accepts_discussion") and (active or status == "queued")),
                              status=status, active=active, targets=delivery_goals(run),
                              production=production_progress(run),
                              updated_at=run.get("updated_at") or run.get("created_at") or "",
                              calls=calls, done=done, total=total, stage=stage,
                              stage_label=_safe(label) or STAGES.get(stage, stage)))
        except _READ_ERRORS:
            continue  # One malformed historical task must not hide the active runs.
    return sorted(cards, key=lambda row: (row["active"], row["updated_at"]), reverse=True)


def request_preview(request, *, preview_chars=_STREAM_PREVIEW) -> dict:
    """Project complete channels before slicing. An orphaned JSON tail is unsafe to display."""
    unit = request.get("candidate_unit_id") or request.get("unit")
    row = dict(id=request["id"], unit=_safe(unit) or request["id"][:8],
               candidate_unit_id=_safe(request.get("candidate_unit_id")),
               started_at=request.get("started_at", ""),
               stage=request.get("stage", ""), role=request.get("role", ""),
               status=request.get("status", ""), updated_at=request.get("updated_at", ""),
               delta_truncated=bool(request.get("delta_truncated")))
    if type(request.get("reasoning_repeats")) is int and request["reasoning_repeats"] >= 3:
        row["reasoning_repeats"] = request["reasoning_repeats"]
    limit = max(1, int(preview_chars))
    for field in ("text", "reasoning"):
        raw = request.get(field) or ""
        count = request.get(field + "_chars")
        missing = count > len(raw) if count is not None else bool(request.get("truncated"))
        visible = "" if missing else _message(raw, reasoning=field == "reasoning", stage=row["stage"])
        row[field] = visible[-limit:]
        row[field + "_chars"] = count if count is not None else len(raw)
        row[field + "_truncated"] = missing or len(visible) > limit
    row["truncated"] = row["text_truncated"] or row["reasoning_truncated"]
    if (request.get("structured_buffering") is True and row["status"] == "active"
            and not (row["text_chars"] or row["reasoning_chars"])):
        row["structured_buffering"] = True
    return row


def streams(application, run_id, *, preview_chars=_STREAM_PREVIEW) -> list[dict]:
    """Keep concurrent requests distinct even when their transport unit labels coincide."""
    try:
        requests = application.read_streams(run_id)
    except _READ_ERRORS:
        return []
    rows = [request_preview(request, preview_chars=preview_chars) for request in requests or ()
            if isinstance(request, dict) and request.get("id")]
    return sorted(rows, key=lambda row: row["status"] != "active")


def _conversation_row(item, *, full=False):
    """Share the same public fields between a list row and its expanded version."""
    row = {key: _safe(item.get(key)) for key in (
        "id", "kind", "stage", "unit_id", "at", "speaker", "status", "tool")}
    if item.get("stream_id"):
        row["stream_id"] = item["stream_id"]
    if item.get("revision"):
        row.update(revision=True, question=_message(item.get("question")))
    if isinstance(item.get("images"), list) and item["images"]:
        row["image_count"] = len(item["images"])
    field = "text"
    if row["kind"] == "verdict":
        row.update(target=_safe(item.get("target")), grade=_safe(item.get("grade")),
                   decision=_safe(item.get("decision") or item.get("review_decision")),
                   score=item.get("score"), scores=item.get("scores") or {})
        if item.get("reason"):
            field = "reason"
    elif item.get("channel") == "tool_call" or item.get("content"):
        # Tool labels and arguments can appear together in the formatted text.
        # Only the assistant's own visible content belongs in this channel.
        field = "content"
    row["text"] = _message(item.get(field), stage=row["stage"]) if item.get("text_chars") != 0 else ""
    row["reasoning"] = _message(item.get("reasoning"), reasoning=True)
    # The conversation API can truncate a private detail while all the visible
    # fields fit. Count only displayed channels against its page/detail limits.
    limit = 262144 if full else 1600
    clipped = []
    for channel, source in (("text", field), ("reasoning", "reasoning"), ("question", "question")):
        raw = item.get(source) or ""
        count = item.get(channel + "_chars", 0)
        # Stream counts include private JSON fields removed by the conversation
        # reader. A parsed full envelope can therefore be shorter than its count.
        unpacked = full and raw.lstrip().startswith("{") and row.get(channel)
        if (item.get("truncated") and len(raw) >= limit or count > len(raw) and not unpacked
                or channel == "reasoning" and item.get("incomplete_reasoning")):
            clipped.append(channel)
            if row.get("stream_id") and (row["status"] == "active" or count > 12000):
                row[channel] = ""  # Recover the prefix by ID before exposing a partial response.
    row.update(truncated=bool(clipped), truncated_fields=clipped)
    return row


def history(application, run_id, *, before=None) -> dict:
    """Fetch one page in chronological order, preserving the application's opaque cursor."""
    try:
        page = application.conversation(run_id, limit=40, before=before)
        return {"rows": [_conversation_row(item) for item in page["items"]], "before": page.get("before")}
    except _READ_ERRORS:
        return {"rows": [], "before": None, "unavailable": True}


def detail(application, run_id, item_id) -> dict | None:
    """Read exactly one selected message. A rotated request may no longer exist."""
    if not isinstance(item_id, str) or not item_id:
        return None
    try:
        page = application.conversation(run_id, item_id=item_id)
        item = next((row for row in page["items"] if row["id"] == item_id), None)
        if item:
            return {**_conversation_row(item, full=True), **question_previews(application, run_id, item)}
        return None
    except _READ_ERRORS:
        return None


def _question(application, run_id, turn):
    # The list page retains the beginning of long reading passages. Only the
    # selected question needs a detail read to recover its final paragraph.
    field = "question" if turn.get("revision") else "text"
    if field in turn["truncated_fields"]:
        turn = detail(application, run_id, turn["id"]) or turn
    text = turn.get(field, "").replace("\r\n", "\n")
    prompt = re.split(r"\n\n(?:用户消息|问题|User message|Question)[：:]\s*\n", text, flags=re.I)
    if len(prompt) > 1:
        return prompt[-1].strip()[:_CARD_PREVIEW]
    if len(text) > _CARD_PREVIEW and "\n\n" in text:
        return text.rsplit("\n\n", 1)[-1].strip()[-_CARD_PREVIEW:]
    return text[:_CARD_PREVIEW]


def _preview_field(preview, key, source, field, value=None):
    text = source.get(field, "")
    preview[key] = text[:_CARD_PREVIEW] if value is None else value
    clipped = field in source["truncated_fields"] or preview[key] != text
    if source["id"] and (text or clipped):
        preview["ids"][key] = source["id"]
    if clipped:
        preview["truncated_fields"].append(key)
        preview["truncated"] = True


def _turn_preview(application, run_id, user, author):
    images = question_previews(application, run_id, user)
    user, author = _conversation_row(user), _conversation_row(author)
    turn = dict(ids={}, truncated=False, truncated_fields=[], revised=bool(author.get("revision")))
    _preview_field(turn, "question", user, "question" if user.get("revision") else "text",
                   _question(application, run_id, user))
    _preview_field(turn, "answer", author, "text")
    _preview_field(turn, "reasoning", author, "reasoning")
    return {**turn, **images}


def summary(application, run_id) -> dict:
    """Keep each saved turn together and attach the verdict once to its own candidate."""
    preview = dict(question="", answer="", reasoning="", review="", review_reasoning="",
                   grade="", score=None, scores={}, decision="", unit="", stage="", tool="",
                   ids={}, turns=[], truncated=False, truncated_fields=[])
    try:
        page = application.conversation(run_id, limit=80, overview=True)
        recent = [item for item in reversed(page["items"]) if item.get("unit_id") and not item.get("stream_id")]
    except _READ_ERRORS:
        return preview
    verdict = next((item for item in recent if item.get("kind") == "verdict"), {})
    candidate = verdict or next((item for item in recent if item.get("kind") in ("assistant", "user")), None)
    if not candidate:
        return preview
    unit = candidate["unit_id"]
    stage = candidate.get("target") or candidate.get("stage", "")
    rows = [row for row in recent if row["unit_id"] == unit and row.get("stage") == stage]
    grouped = {}
    for row in reversed(rows):
        if index := row.get("turn_index"):
            grouped.setdefault(index, {})[row["kind"]] = row
    if grouped:
        turns = [_turn_preview(application, run_id, pair.get("user", {}), pair.get("assistant", {}))
                 for pair in grouped.values()]
        # Keep the last-turn shortcuts for existing readers. The review is sample-wide.
        preview.update(turns[-1], turns=turns, ids=turns[-1]["ids"].copy(),
                       truncated_fields=turns[-1]["truncated_fields"].copy())
    else:
        author = next((row for row in rows if row.get("revision") or row.get("kind") == "assistant"), {})
        user = author if author.get("revision") else next((row for row in rows if row.get("kind") == "user"), {})
        preview.update(_turn_preview(application, run_id, user, author))
    tool = verdict.get("tool") or next((row["tool"] for row in rows if row.get("tool")), "")
    review = _conversation_row(verdict)
    preview.update(unit=_safe(unit), stage=stage, tool=_safe(tool)[:_CARD_PREVIEW])
    for key in ("grade", "score", "scores", "decision"):
        if key in review:
            preview[key] = review[key]
            if review["id"] and (review[key] or review[key] == 0):
                preview["ids"][key] = review["id"]
    _preview_field(preview, "review", review, "text")
    _preview_field(preview, "review_reasoning", review, "reasoning")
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
    images = question_previews(application, run_id, record, published=True, edge=1280) if target in (
        "sft", "multiturn") else {}
    return {**publication, "target": target, "offset": offset, "record": record, **images}
