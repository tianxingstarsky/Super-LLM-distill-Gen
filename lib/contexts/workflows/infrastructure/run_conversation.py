"""Read-only, paged conversation from the run's own receipts and live previews.

The stream journal keeps a bounded tail. Committed checkpoints outlive that
tail and identify the actual author, tool and review. Neither provider requests
nor system prompts are conversation turns.
"""
from __future__ import annotations

from bisect import bisect_left
from collections import deque
from datetime import datetime, timezone
from functools import lru_cache
import json
import math
import os
from pathlib import Path
import re
import stat

from lib.infrastructure import workflow_stream_journal as journal
from lib.infrastructure.workflow_live_artifacts import _open
from lib.infrastructure.workflow_store import digest
from ..contracts import MAX_VISUAL_IMAGES, valid_visual_reference
from ..domain.targets import STAGES, TARGETS


_KEY = re.compile(r"[0-9a-f]{64}")
_PRIVATE = re.compile(r"api[_-]?key|authorization|password|secret|(?:access[_-]?)?token|"
                      r"headers|system(?:_prompt)?|author_session|request_options|reasoning_content", re.I)
_TOKEN = re.compile(r"""(?ix)\b(?:sk-[\w-]{12,}|hf_[\w-]{12,}|bearer\s+[^\s",}]+|
                     (?:api[_-]?key|authorization|password|secret|access[_-]?token)["'\s]*[:=]["'\s]*[^\s"',}]+)""")
_MAX_FILE = 16 * 1024 * 1024
_EVENTS = {
    "stage_batch_started": "开始生成", "stage_completed": "阶段完成",
    "production_window_reviewed": "本组评审结束", "production_round_completed": "本轮结束",
    "run_finished": "运行结束", "run_cancelled": "运行已取消", "run_failed": "运行失败",
    "lead_lesson_proposed": "已提出新经验", "lead_learning_deferred": "暂缓整理经验",
    "knowledge_agent_tool_completed": "知识工具返回", "reasoning_agent_progress": "核查进度",
    "director_plan_repair": "修订任务计划", "director_batch_quarantined": "本组已隔离",
    "item_retry": "重试", "question_dispatched": "已分发问题", "qa_learning_goal_routed": "已分配学习目标",
}
_ACTION = {"release": "放行", "repair": "返修", "reject": "拒绝", "replace": "替换",
           "accept": "接受", "accepted": "已接受", "rejected": "已拒绝", "not_assessed": "未完成评审"}


def _iso(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat(timespec="microseconds")


def _string(value):
    return value if isinstance(value, str) else ""


def _opening_images(row):
    """Expose only content-addressed references from the candidate, never a model response."""
    images = row.get("images")
    if (isinstance(images, list) and 0 < len(images) <= MAX_VISUAL_IMAGES
            and all(valid_visual_reference(ref) for ref in images)):
        return {"images": images.copy()}
    return {}


def _visible(value):
    if isinstance(value, dict):
        if value.get("role") in ("system", "developer"):
            return {}
        return {k: _visible(v) for k, v in value.items() if not _PRIVATE.fullmatch(k)}
    if isinstance(value, list):
        return [_visible(v) for v in value]
    return value


def _format(value):
    if isinstance(value, str):
        if value.lstrip().startswith(("{", "[")):
            try:
                parsed = json.loads(value)
                filtered = _visible(parsed)
                if filtered != parsed:
                    value = filtered
            except (ValueError, RecursionError):
                pass
    if not isinstance(value, str):
        value = json.dumps(_visible(value), ensure_ascii=False, indent=2)
    return _TOKEN.sub("[已隐藏凭据]", value)


def _item(key, at, kind, speaker, stage, text, *, unit="", detail="", status="completed", **extra):
    return dict(id=key, at=at, kind=kind, speaker=speaker, stage=stage, unit_id=unit,
                status=status, text=_format(text), detail=_format(detail), **extra)


def _channels(message, details=None):
    """Tool arguments and assistant.content can both be emitted during one turn."""
    reasoning = _string(message.get("reasoning_content")) or _string((details or {}).get("reasoning_content"))
    return {"content": _format(_string(message.get("content"))), "reasoning": _format(reasoning),
            "channel": "tool_call" if message.get("tool_calls") else "content"}


def _order(item):
    return item["at"], item.get("order_key", item["id"])


def _signature(path, *, folder=False):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    valid = stat.S_ISDIR(info.st_mode) if folder else stat.S_ISREG(info.st_mode) and info.st_nlink == 1
    if journal._linked(info) or not valid:
        raise ValueError("invalid_conversation_storage")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def _read(path):
    try:
        value = json.loads(journal._read_file(path, _MAX_FILE))
    except (FileNotFoundError, ValueError, RecursionError):
        return {}
    return value if isinstance(value, dict) else {}


def _lines(path):
    handle, _ = _open(path)
    with handle:
        while raw := handle.readline(_MAX_FILE + 1):
            if len(raw) > _MAX_FILE:
                while raw and not raw.endswith(b"\n"):
                    raw = handle.readline(65536)
                continue
            if not raw.endswith(b"\n"):
                break
            try:
                row = json.loads(raw)
            except (ValueError, RecursionError):
                continue
            if isinstance(row, dict):
                yield handle.tell() - len(raw), row


@lru_cache(maxsize=8)
def _events(run, signatures, end, limit, item_id):
    """The event log is append-only. Ignore transport bookkeeping and partial lines."""
    rows = deque(maxlen=limit + 1)
    if not signatures[0]:
        return ()
    lessons = set()
    for offset, event in _lines(run / "events.jsonl"):
        kind, at = event.get("kind"), _string(event.get("at"))
        key = f"event-{offset}"
        if not at or (at, key) >= end or (item_id and item_id != key):
            continue
        stage = _string(event.get("stage"))
        if kind == "lead_lessons":
            request = _string(event.get("request"))
            if not _KEY.fullmatch(request) or request in lessons:
                continue
            lessons.add(request)
            receipt = _read(run / "lead-learning" / f"{request}.json") if signatures[1] else {}
            status = event.get("status", "")
            text = "未选用经验" if status == "abstained" else "选择经验"
            details = {k: receipt.get(k, event.get(k)) for k in ("route", "sources", "example", "review", "reason")}
            rows.append(_item(key, at, "lesson", "主编", stage, text,
                              detail=details, status=status))
        elif kind in _EVENTS:
            details = {k: event[k] for k in ("tool", "batch", "round", "outputs", "target", "candidates",
                       "arithmetic_alerts", "role", "pending_rules", "pending_claims", "result_sha256",
                       "learning_goal", "route", "proposal", "source", "error", "issue") if k in event}
            tool = event.get("tool")
            title = _EVENTS[kind]
            if tool:
                title += " · " + _string(tool)
            elif "outputs" in details:
                title += f" · {details['outputs']} 条"
            rows.append(_item(key, at, "tool" if tool else "event", "工具" if tool else "工作流", stage,
                              title, unit=_string(event.get("unit_id")), detail=details or "", event=kind))
    return tuple(rows)


def _speaker(stage, role=""):
    return {"question": "样本用户", "judge": "评审员", "jev": "评审员"}.get(role) or {
        "director": "指导员", "review": "主编", "jev": "评审员"}.get(stage, "回答者")


def _tool_item(key, at, stage, assistant, calls):
    first = calls[0]
    function = first["function"]
    name = _string(function.get("name"))
    arguments = function.get("arguments", {})
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except (ValueError, RecursionError):
            pass
    args = arguments if isinstance(arguments, dict) else {}
    action = _string(args.get("action"))
    speaker, kind = _speaker(stage), "tool_call"
    if name in ("replace_passage", "revise_reading"):
        speaker, kind = "原作者", "repair"
    elif name in ("edit_passage", "delegate_revision"):
        kind = "repair"
    elif name in ("submit_guided_review", "admit", "reject"):
        kind = "review"
    reason = _string(args.get("reason")) or _string(args.get("reasoning"))
    if not reason and isinstance(args.get("correction"), list):
        reason = "\n".join(_string(x.get("guidance")) for x in args["correction"] if isinstance(x, dict))
    if not reason and isinstance(args.get("correction"), dict):
        reason = " ".join(_string(x) for x in args["correction"].get("guidance", []))
    body = _string(assistant.get("content")) or reason or next((_string(args.get(k)) for k in
            ("replacement", "query", "code", "judgment", "answer") if _string(args.get(k))), "")
    text = " · ".join(filter(None, (_ACTION.get(action, action) or name, body)))
    details = {"工具": name, "调用": first.get("id"), "参数": arguments}
    if len(calls) > 1:
        details["其他调用"] = [{"调用": call.get("id"), "工具": call["function"].get("name"),
                              "参数": _format(call["function"].get("arguments"))} for call in calls[1:]]
    return _item(key, at, kind, speaker, stage, text, detail=details, tool=name, **_channels(assistant))


class _Archive:
    """Join by checkpoint or tool-call identity, never by the proximity of concurrent calls."""

    def __init__(self, overview=False):
        self.overview = overview
        self.items = {}
        self.tools = {}
        self.replies = {}
        self.candidates = {}
        self.calls = {}
        self.finals = {}
        self.times = {}
        self.inputs = {}
        self.author_calls = {}
        self.user_calls = set()
        self.request_reasoning = {}

    def candidate(self, row, at, stage):
        unit = _string(row.get("id"))
        if not unit:
            return
        draft = (row.get("reviewed_first_draft") or {}).get("record") or row
        target = (row.get("guided_review") or {}).get("target") or stage
        if target == "review":
            target = "multiturn" if row.get("turn_reviews") else "sft"
        for record in (draft, row):
            if record.get("messages"):
                self.candidates[digest(record["messages"])] = record.get("id")
        review = row.get("review_repair") or row.get("package_review")
        if self.overview and target == "multiturn" and row.get("messages"):
            self._overview_dialogue(row, draft, at, unit, reviewed=isinstance(review, dict))
        else:
            self.dialogue(draft, at, target)
            if draft is not row:
                self._revision(draft, row, at, target, unit)
        if not isinstance(review, dict):
            return
        observation = row.get("review_observation") or {}
        verdict = review.get("verdict") or observation.get("verdict") or {}
        decision = _string(observation.get("action")) or _string(review.get("status"))
        reason = _format(_string(verdict.get("reason")) or _string(review.get("reason"))
                         or _string(observation.get("error")) or _string(row.get("reason")))
        score = review.get("score")
        scores = {k: v for k, v in (verdict.get("scores") or {}).items()
                  if type(v) in (float, int) and math.isfinite(v)}
        key = f"verdict-{target}-{unit}"
        self.items[key] = _item(key, at, "verdict", "主编", "review",
            reason or _ACTION.get(decision, decision), unit=unit, target=target, reason=reason,
            grade=_string(review.get("grade")), status=_string(row.get("status")), decision=decision,
            review_decision=_string(review.get("status")), review_status=_string(review.get("review_status")),
            score=score if type(score) in (float, int) and math.isfinite(score) else None, scores=scores,
            detail={k: review[k] for k in ("attempts", "assessment", "verdict") if k in review},
            **_channels({}, observation.get("response_details")))
        for attempt in (row.get("guided_review") or {}).get("attempts", []):
            self.exchange(attempt.get("observation", {}), digest(attempt.get("payload", {}).get("messages")))
        self.exchange(observation, final=key if verdict else None)

    def _overview_dialogue(self, row, draft, at, unit, *, reviewed):
        """Keep the reused SFT opening and the edits in their saved dialogue order."""
        original = draft.get("messages") or []
        # A whole JSONL batch can share one timestamp. Page each dialogue next to
        # its verdict so a wall of verdicts cannot push all questions off the page.
        group = f"verdict-multiturn-{unit}" if reviewed else f"dialogue-multiturn-{unit}"
        turn = 0
        for index, message in enumerate(row["messages"]):
            role = message.get("role")
            if role == "user":
                turn += 1
            elif role != "assistant" or message.get("tool_calls") or not turn:
                continue
            key = f"dialogue-multiturn-{unit}-{index:06d}"
            old = original[index] if index < len(original) else {}
            changed = role == "assistant" and draft is not row and any(
                old.get(field) != message.get(field) for field in ("content", "reasoning_content"))
            self.items[key] = _item(key, at, role, "样本用户" if role == "user" else "回答者",
                                    "multiturn", _string(message.get("content")), unit=unit,
                                    turn_index=turn, revision=changed, order_key=f"{group}/{index:06d}",
                                    **(_opening_images(row) if role == "user" and turn == 1 else {}),
                                    **(_channels(message) if role == "assistant" else {}))

    def _revision(self, draft, row, at, target, unit):
        """A repaired answer may have a new ID but reuse the original call receipt."""
        original = draft.get("messages") or []
        question = ""
        turn = 0
        for i, message in enumerate(row.get("messages") or []):
            if message.get("role") == "user":
                turn += 1
                question = _string(message.get("content"))
            if message.get("role") != "assistant" or message.get("tool_calls"):
                continue
            old = original[i] if i < len(original) else {}
            if unit == draft.get("id") and all(old.get(k) == message.get(k)
                                                for k in ("content", "reasoning_content")):
                continue
            content = _string(message.get("content"))
            if content:
                key = f"candidate-{target}-{unit}-revision-{i:06d}"
                self.items[key] = _item(key, at, "repair", "修订稿", target, content,
                                        unit=unit, revision=True, question=_format(question),
                                        **(_opening_images(row) if turn == 1 and target == "sft" else {}),
                                        **_channels(message))

    def exchange(self, observation, identity=None, final=None):
        details = observation.get("response_details") or {}
        lead = details.get("leader_turns") or []
        turns = [*(details.get("reading_basis_history") or []), *lead]
        last = next((m for m in reversed(lead) if m.get("role") == "assistant"), None)
        for turn in turns:
            if turn.get("role") == "tool":
                self.replies[turn.get("tool_call_id")] = turn.get("content")
            elif turn.get("role") == "assistant":
                for call in turn.get("tool_calls", []):
                    if identity:
                        self.calls[call["id"]] = identity
                    if final and turn is last and call["function"]["name"] in ("submit_guided_review", "admit", "reject"):
                        self.finals[call["id"]] = final

    def dialogue(self, row, at, target):
        messages = row.get("messages") or []
        if not messages and isinstance(row.get("question"), str) and isinstance(row.get("answer"), str):
            messages = [{"role": "user", "content": row["question"]}, {"role": "assistant", "content": row["answer"]}]
        turns = {t.get("end_message_index"): t.get("reasoning_call") for t in row.get("turn_reviews", [])}
        unit = _string(row.get("id"))
        native = row.get("native_generation") or {}
        composition = (native.get("reading_composition") or {}).get("turns") or []
        simulation = (row.get("sft_followup") or row.get("reading_session") or {}).get("user_simulation") or []
        actors = {entry.get("turn"): (entry.get("call") or {}).get("sha256") for entry in simulation}
        user_turn = 0
        for turn in composition:
            if turn.get("response_sha256"):
                self.author_calls[turn["response_sha256"]] = unit
        # Practice examples may precede the real author conversation. Only
        # return tool receipts paired with a committed turn in this run.
        for turn in (native.get("author_session") or {}).get("messages", []):
            if turn.get("role") == "tool":
                self.replies[turn.get("tool_call_id")] = turn.get("content")
        for i, message in enumerate(messages):
            if message.get("role") not in ("user", "assistant", "tool"):
                continue
            if message["role"] == "user":
                user_turn += 1
            if row.get("sft_followup") and i < 2:
                continue  # An explicitly reused opening belongs to the original SFT candidate.
            role = message["role"]
            index = i + 1 if role == "user" else i
            call = turns.get(index) or (row.get("reasoning_call") if index == len(messages) - 1 else {}) or {}
            source = call.get("sha256")
            key = f"{target}-{source}" if source else f"candidate-{target}-{unit}-{i:06d}"
            if role == "user" and actors.get(user_turn):
                source = actors[user_turn]
                key = f"{target}-{source}"
                self.user_calls.add(key)
            elif role != "assistant" and (source or composition):
                key = f"0-{key}-{role}-{i:06d}"
            if source:
                self.inputs[key] = source
            elif composition and role == "user":
                self.inputs[key] = composition[0].get("response_sha256")
            content = _string(message.get("content"))
            if message.get("tool_calls"):
                item = _tool_item(key, at, target, message, message["tool_calls"])
                item["unit_id"] = unit
            elif content:
                item = _item(key, at, role, {"user": "样本用户", "assistant": "回答者", "tool": "工具"}[role],
                             target, content, unit=unit, **(_channels(message) if role == "assistant" else {}))
            else:
                continue
            if role == "user" and user_turn == 1 and target in ("sft", "multiturn"):
                item.update(_opening_images(row))
            self.items[key] = item

    def checkpoint(self, path, at):
        stage = path.parent.name
        key = f"{stage}-{path.stem}"
        saved = _read(path)
        if "data" not in saved or saved.get("sha256") != digest(saved["data"]):
            return
        self.times[path.stem] = at
        record = saved["data"]
        if isinstance(record, list):
            for row in record:
                if isinstance(row, dict) and row.get("messages"):
                    self.candidate(row, at, stage)
            return
        if not isinstance(record, dict):
            return
        if record.get("id") and record.get("review_repair"):
            self.candidate(record, at, stage)
        elif record.get("passage_edit") and record.get("record"):
            edited = record["record"]
            self.candidates[digest(edited.get("messages"))] = edited["id"]
            change = record["passage_edit"].get("change") or {}
            if change:
                tool = "edit_passage" if record["passage_edit"].get("editor") == "lead" else "replace_passage"
                self.items[key] = _item(key, at, "tool", "工具", stage, "已应用替换",
                    unit=edited["id"], detail=change, tool=tool)
        elif (record.get("response_details") or {}).get("leader_turns"):
            self.exchange(record)
        elif isinstance(record.get("assistant"), dict) or record.get("role") == "assistant":
            assistant = record.get("assistant", record)
            if calls := assistant.get("tool_calls"):
                self.items[key] = _tool_item(key, at, stage, assistant, calls)
                if not self.items[key]["reasoning"]:
                    self.items[key].update(_channels(assistant, record.get("response_details")))
                fingerprint = digest(assistant)
                self.times[fingerprint] = at
                self.items[key]["unit_id"] = self.author_calls.get(fingerprint, "")
                for call in calls:
                    self.tools[call["id"]] = key
            elif text := _string(assistant.get("content")):
                self.items[key] = _item(key, at, "assistant", _speaker(stage), stage, text,
                                        **_channels(assistant, record.get("response_details")))
        elif (record.get("model_json_response_version") and stage == "multiturn"
              and not (record.get("response_details") or {}).get("author_session")):
            self.request_reasoning[key] = _string((record.get("response_details") or {}).get("reasoning_content"))
        elif record.get("model_json_response_version") and (record.get("response_details") or {}).get("author_session"):
            answer = _string(record.get("data", {}).get("answer"))
            if answer and key not in self.items:
                self.items[key] = _item(key, at, "assistant", _speaker(stage), stage, answer,
                                        **_channels({"content": answer}, record["response_details"]))

    def finish(self):
        for key in self.user_calls.intersection(self.items):
            if reasoning := self.request_reasoning.get(key):
                self.items[key]["reasoning"] = _format(reasoning)
        for key, source in self.inputs.items():
            if source in self.times and key in self.items:
                self.items[key]["at"] = self.times[source]
        for call_id, key in self.tools.items():
            item = self.items.get(key)
            if not item:
                continue
            item["unit_id"] = self.candidates.get(self.calls.get(call_id)) or item["unit_id"]
            if call_id in self.replies:
                item["detail"] += "\n\n工具回执\n" + _format(self.replies[call_id])
            if self.finals.get(call_id) in self.items:
                final = self.items[self.finals[call_id]]
                final["detail"] += "\n\n" + item["detail"]
                final.update({field: item[field] for field in ("tool", "reasoning", "content", "channel")})
                item["superseded"] = True
        return self.items


@lru_cache(maxsize=8)
def _catalog(directories):
    # A directory's mtime changes when an atomic checkpoint is added/replaced.
    # Keep only names and timestamps, never the full set of raw candidates.
    entries = []
    for directory, _ in directories:
        with os.scandir(directory) as paths:
            for entry in paths:
                if entry.name.endswith(".json") and _KEY.fullmatch(entry.name[:-5]):
                    try:
                        entries.append((entry.stat(follow_symlinks=False).st_mtime, directory / entry.name))
                    except FileNotFoundError:
                        continue
    return sorted(entries, reverse=True)


def _bound(item, full=False):
    row = dict(item)
    row["truncated"] = False
    for field in ("text", "detail", "reason", "reasoning", "content", "question"):
        cap = 262144 if full else 1600
        if len(row.get(field, "")) > cap:
            if field == "reasoning":
                row["incomplete_reasoning"] = True
                row.setdefault("reasoning_chars", len(row[field]))
            tail = field in ("text", "reasoning") and row["status"] == "active"
            row[field] = row[field][-cap:] if tail else row[field][:cap]
            row["truncated"] = True
    return row


@lru_cache(maxsize=6)
def _archive(directories, fallback, end, limit, item_id, overview):
    """Keep a bounded window of projected messages between one-second polls."""
    archive = _Archive(overview)
    for path, identity in fallback:
        at = _iso(identity[-1] / 1e9)
        # Older imported runs can have rows but no per-request checkpoint tree.
        for _, row in _lines(path):
            archive.candidate(row, at, path.stem)
            if item_id and item_id in archive.items:
                break
            if len(archive.items) > 2 * limit + 16:
                archive.items = {k: v for k, v in archive.items.items() if _order(v) < end}
                archive.items = dict(sorted(archive.items.items(), key=lambda kv: _order(kv[1]))[-limit-1:])
    catalog = _catalog(directories)
    # Include surrounding receipts for calls lying across the page boundary.
    pivot = 0 if end[0] == "~" else bisect_left(catalog, -datetime.fromisoformat(end[0]).timestamp(),
                                               key=lambda entry: -entry[0])
    start = max(0, pivot - 32)
    if item_id and item_id not in archive.items:
        # Direct lookup of a deep page must not build an archive of every
        # newer candidate. Locate the owner first, then join nearby receipts.
        for i, (modified, path) in enumerate(catalog):
            if item_id == f"{path.parent.name}-{path.stem}":
                break
            if item_id.startswith(("verdict-", "candidate-", "dialogue-", "0-")):
                probe = _Archive(overview)
                probe.checkpoint(path, _iso(modified))
                if item_id in probe.items:
                    break
        else:
            return {}
        pivot, start = i, max(0, i - 32)
    for i in range(start, len(catalog)):
        modified, path = catalog[i]
        at = _iso(modified)
        archive.checkpoint(path, at)
        if i >= pivot + 32 and i % 16 == 0:
            if item_id and item_id in archive.items:
                break
            if not item_id and sum(_order(row) < end for row in archive.items.values()) > limit * 2:
                break
    return {key: _bound(item, bool(item_id)) for key, item in archive.finish().items()
            if not item_id or key == item_id}


def _saved(run, end, limit, item_id, overview):
    if item_id and item_id.startswith(("event-", "stream-", "task")):
        return {}
    base = run / "checkpoints"
    directories = []
    if _signature(base, folder=True):
        for stage in STAGES:
            if stage not in ("ingest", "cpt") and (info := _signature(base / stage, folder=True)):
                directories.append((base / stage, info))
    fallback = []
    results = run / "stage-results"
    stages = {d.name for d, _ in directories}
    if _signature(results, folder=True):
        for stage in TARGETS:
            path = results / f"{stage}.jsonl"
            if stage != "cpt" and stage not in stages and (info := _signature(path)):
                fallback.append((path, info))
    return dict(_archive(tuple(directories), tuple(fallback), end, limit, item_id, overview))


def _streams(run, items, active, attempt, item_id):
    if not _signature(run / "streams", folder=True):
        return
    for path in (run / "streams").iterdir():
        if not journal._NAME.fullmatch(path.name):
            continue
        try:
            row = journal._read(path)
        except FileNotFoundError:
            continue  # Atomic promotion can race the browser poll.
        stage, checkpoint = row["stage"], row.get("checkpoint")
        status = row["status"]
        if status == "active" and (not active or row["run_attempt"] != attempt):
            status = "completed" if journal._committed(run, row) else "interrupted"
        key = f"{stage}-{checkpoint}" if checkpoint and status != "interrupted" else f"stream-{row['id']}"
        candidate = row.get("candidate_unit_id")
        unit = candidate or (row["unit"] if _KEY.fullmatch(row["unit"]) else "")
        target = {"candidate_unit_id": candidate} if candidate else {}
        if key in items:
            item = items[key]
            items[key] = {**item, "unit_id": unit or item["unit_id"], **target}
            if item["kind"] == "user" and not item.get("reasoning"):
                items[key]["reasoning"] = _format(row["reasoning"])
                items[key]["reasoning_chars"] = row["reasoning_chars"]
            continue
        if item_id and item_id != key:
            continue
        content, reasoning = row["text"], row["reasoning"]
        if item_id and row["truncated"] and row.get("delta_version"):
            offset, parts = 0, {"text": [], "reasoning": []}
            while True:
                page = journal.read_stream_delta(run, row["id"], active=active, run_attempt=attempt,
                                                 stage=stage, offset=offset)
                for event in page["events"]:
                    parts[event["channel"]].append(event["text"])
                if page["done"] or offset == page["next_offset"]:
                    break
                offset = page["next_offset"]
            content = "".join(parts["text"]) or content
            reasoning = "".join(parts["reasoning"]) or reasoning
        if status == "active" and row.get("structured_buffering"):
            target["structured_buffering"] = True
        elif not content:
            suffix = f" · 已收到 {row['reasoning_chars']} 个推理字符" if row["reasoning_chars"] else ""
            content = {"active": "正在生成", "completed": "未记录可见正文", "interrupted": "已中断"}[status] + suffix
        items[key] = _item(key, row["updated_at"], "user" if row["role"] == "question" else "assistant",
            _speaker(stage, row["role"]), stage, content, unit=unit, status=status,
            channel="text", reasoning=_format(reasoning), content="",
            text_chars=row["text_chars"], reasoning_chars=row["reasoning_chars"], stream_id=row["id"], **target)


def read_run_conversation(run: Path, *, limit=40, before=None, active=False, item_id=None, overview=False) -> dict:
    """Return oldest-to-newest turns in a reverse page. Cursors never address files."""
    run = Path(run)
    if not _signature(run, folder=True) or not _signature(run / "state.json"):
        raise ValueError("control_run_not_found")
    end = ("~", "") if not before else (before.partition("|")[0], before.partition("|")[2])
    limit = min(max(1, int(limit)), 80)
    if item_id and item_id.startswith("dialogue-"):
        overview = True
    items = _saved(run, end, limit, item_id, overview)
    if overview:
        items = {key: item for key, item in items.items() if item.get("unit_id") and
                 (item["kind"] in ("user", "assistant", "verdict") or item.get("revision"))}
    else:
        state = _read(run / "state.json")
        signatures = _signature(run / "events.jsonl"), _signature(run / "lead-learning", folder=True)
        for event in _events(run, signatures, end, limit, item_id):
            items[event["id"]] = event
        goal = (state.get("production_lead") or {}).get("goal") or {}
        task = _string(goal.get("objective")) or _string(_read(run / "recipe.json").get("brief"))
        if task:
            items["task"] = _item("task", state.get("created_at", ""), "task", "任务目标", "", task)
        _streams(run, items, active, state.get("attempt", 0), item_id)
    rows = sorted((item for key, item in items.items() if not item.get("superseded")
                   and (not item_id or key == item_id) and _order(item) < end), key=_order)
    more = len(rows) > limit
    page = []
    for row in rows[-limit:]:
        item = _bound(row, bool(item_id))
        item["truncated"] |= row.get("truncated", False)
        page.append(item)
    return {"items": page, "has_more": more, "before": "|".join(_order(page[0])) if more else None}
