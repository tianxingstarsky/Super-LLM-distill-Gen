"""Read-only, per-window history cursors and receipts for the desktop monitor."""
from __future__ import annotations

from .workflow_monitor_data import detail, history, request_preview


def delivery_receipt(application, run):
    """Use the existing background verifier; never package a dataset on a dashboard refresh."""
    if run["active"] or run["status"] not in {"completed", "needs_attention", "failed", "cancelled"}:
        return None
    try:
        report = application.reports.overview(run["id"])
        if report["indexing"]:
            return {"pending": True}
        if not report["finalized"]:
            return None
        counts = {key: n for key, n in report["manifest"]["counts"].items() if n}
        return dict(counts=counts, total=sum(counts.values()), partial=report["partial_export"],
                    identity=report["manifest_sha256"])
    except (ValueError, OSError, KeyError, AttributeError, TypeError):
        return None


def request_channels(application, run_id, request, cache):
    """Reconstruct the beginning of a long stream from its own append-only cursor.

    A rolling suffix can start inside a JSON field. Decode the joined channels
    through the same preview projection as a short response. Retain only visible
    requests. The full request reader remains available past this window's cap.
    """
    limit = 262144
    rid = request["id"]
    key = (run_id, rid)
    parts = cache.setdefault(key, dict(text="", reasoning="", offset=0))
    stamp = (request["updated_at"], request["status"])
    if parts.get("stamp") == stamp and parts.get("ready"):
        return {**parts["view"], "status": request["status"], "updated_at": request["updated_at"]}
    try:
        for _ in range(4):
            page = application.read_stream_delta(run_id, rid, stage=request["stage"], offset=parts["offset"])
            if page["id"] != rid or page["offset"] != parts["offset"] or page["legacy"]:
                return request
            for event in page["events"]:
                field = event["channel"]
                if field in {"text", "reasoning"} and len(parts[field]) < limit:
                    # One long thought must not prevent a later answer from arriving.
                    parts[field] += event["text"][:limit - len(parts[field])]
            if page["done"] or page["next_offset"] == parts["offset"]:
                parts["offset"] = page["next_offset"]
                break
            parts["offset"] = page["next_offset"]
        # Incomplete envelopes and long channels are not raw text for the monitor.
        raw = {**request, **{k: parts[k][:limit] for k in ("text", "reasoning")}}
        for channel in ("text", "reasoning"):
            raw[channel + "_chars"] = len(raw[channel])
        view = request_preview(raw, preview_chars=limit)
        for channel in ("text", "reasoning"):
            size = channel + "_chars"
            view[size] = max(request[size], len(parts[channel]))
            if len(parts[channel]) < request[size] and not request[channel + "_truncated"] and request[channel]:
                # The current slot can have a complete answer before its older thought
                # has finished replaying. It has already passed the public-field filter.
                view[channel] = request[channel]
                view[channel + "_truncated"] = False
            else:
                view[channel + "_truncated"] = view[size] > len(raw[channel])
        view["truncated"] = view["text_truncated"] or view["reasoning_truncated"] or page["truncated"]
        parts.update(stamp=stamp, view=view, ready=page["done"])
        return view
    except (ValueError, OSError, KeyError, TypeError):
        return request


def read_pane(application, state, pane, action, item_id=None):
    """Resolve only visible task IDs, previously offered message IDs and server-issued cursors."""
    run_id = pane["run"]["id"]
    readers = state.setdefault("readers", {})
    cursor = readers.setdefault(run_id, {"stack": []})
    if action == "message":
        sample = pane.get("sample") or {}
        offered = set(sample.get("ids", {}).values())
        for turn in sample.get("turns", ()):
            offered.update(turn["ids"].values())
        if not item_id or item_id not in offered and item_id not in cursor.get("ids", ()):
            return None
        return {"item": detail(application, run_id, item_id)}
    stack = cursor["stack"].copy()
    if action == "history":
        stack.clear()
    elif action == "older" and cursor.get("before"):
        stack.append(cursor["before"])
    elif action == "newer" and stack:
        stack.pop()
    else:
        return None
    page = history(application, run_id, before=stack[-1] if stack else None)
    if page.get("unavailable"):
        return None
    cursor.update(stack=stack, before=page["before"], ids=[r["id"] for r in page["rows"]])
    return {"page": dict(rows=page["rows"], older=bool(page["before"]), depth=len(stack))}
