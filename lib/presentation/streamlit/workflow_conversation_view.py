"""Watch a single workflow and leave notes outside the learner conversation."""
from __future__ import annotations

from functools import partial
from pathlib import Path
import re
from time import monotonic

import streamlit as st
import streamlit.components.v1 as components

from lib.domain.workflow_delivery import delivery_manifest_matches, has_deliverable_results

from .workflow_monitor_data import active_watchers, production_progress, supervision
from .workflow_monitor_refresh import monitor_refresh
from .workflow_images import question_previews


_panel = components.declare_component(
    "workflow_conversation", path=str(Path(__file__).resolve().parents[2] / "components" / "workflow_conversation"))


def delivery_summary(application, run_id, state, active):
    """A grade is not a write receipt. Only a verified package can settle the inventory."""
    if active or not has_deliverable_results(state):
        return None
    try:
        manifest = application.package_contents(run_id)["manifest"]
        if (manifest["run_id"] != run_id or manifest.get("recipe_hash") != state.get("recipe_hash")
                or not delivery_manifest_matches(state, manifest)):
            return {"verified": False}
        return {"verified": True, "counts": manifest["counts"],
                "partial": bool((manifest.get("production") or {}).get("partial_export"))}
    except (ValueError, OSError, KeyError, TypeError):
        return {"verified": False}


def _visible(run_id, monitor):
    workspace = st.session_state.get("ws", "default")
    if monitor:
        detail = st.session_state.get(f"monitor-detail:{workspace}")
        return (st.session_state.get("nav") == "工作监看" and
                bool(detail) and detail[0] == run_id and
                st.session_state.get(f"monitor-pane:{workspace}") == "process")
    return (st.session_state.get("nav") != "工作监看"
            and st.session_state.get(f"workflow-result-view:{run_id}") == "工作对话")


def _on_action(application, run_id, widget_key, view_key, monitor):
    event = st.session_state.get(widget_key)
    view = st.session_state.get(view_key)
    if not view or not isinstance(event, dict) or event.get("run") != run_id:
        return
    if not _visible(run_id, monitor):
        return
    serial = event.get("serial")
    if (not isinstance(serial, str) or not re.fullmatch("[0-9a-f]{32}", serial)
            or serial == view.get("ack", {}).get("serial")):
        return
    view["ack"] = {"serial": serial, "ok": False}
    view.pop("full", None)
    try:
        action = event.get("action")
        if action == "older" and view.get("before"):
            view["pages"].append(view["before"])
        elif action == "newer" and view["pages"]:
            view["pages"].pop()
        elif action == "latest":
            view["pages"].clear()
        elif action == "detail" and event.get("id") in view.get("ids", []):
            rows = application.conversation(run_id, item_id=event["id"])["items"]
            item = next(row for row in rows if row["id"] == event["id"])
            view["full"] = {**item, **question_previews(application, run_id, item, edge=768)}
        elif action == "note":
            # Never accept a model or supervisor identity from the iframe.
            application.advise(run_id, request_id=serial, speaker="user", text=event.get("text"),
                               reply_to=event.get("reply_to", ""), unit_id=event.get("unit_id", ""))
            view.pop("supervision_until", None)
        else:
            return
        view["ack"]["ok"] = True
    except (ValueError, OSError, TypeError, StopIteration, KeyError):
        # Keep the draft in the component and do not silently re-send it on a timer.
        return


def _live_deltas(application, run_id, view):
    """Only advance live request cursors. Old requests are read from the committed timeline."""
    offsets = view.get("offsets", {})
    deltas = {}
    for row in view["page"]["items"]:
        request = row.get("stream_id")
        if not request or row["status"] != "active":
            continue
        try:
            batch = application.read_stream_delta(run_id, request, stage=row["stage"],
                                                  offset=offsets.get(request, 0))
        except (OSError, ValueError):
            continue  # The journal may have been rotated since the snapshot.
        if not batch["legacy"] and batch["id"] == request:
            deltas[request] = batch
    view["offsets"] = {key: batch["next_offset"] for key, batch in deltas.items()}
    return deltas


def _resume_monitor(view):
    view.pop("page_until", None)
    view.pop("supervision_until", None)


def render_workflow_conversation(application, run_id, *, monitor=False):
    """Only the visible reader polls. The iframe retains drafts, scroll and open details."""
    fragment = st.fragment(run_every=None if monitor else 0.85)(_render_conversation)
    fragment(application, run_id, monitor=monitor)


def _render_conversation(application, run_id, *, monitor):
    if not _visible(run_id, monitor):
        return
    ws = st.session_state.get("ws", "default")
    if st.session_state.get("nav") == "任务管理" and (
            st.session_state.get(f"task-center-run:{ws}", run_id) != run_id
            or st.session_state.get(f"task-view:{ws}", "数据工作流") != "数据工作流"):
        return
    lang = st.session_state.get("ui_language", "zh")
    widget_key = ("monitor:" if monitor else "") + f"conversation:{ws}:{run_id}"
    view_key = widget_key + ":view"
    view = st.session_state.setdefault(view_key, {"pages": []})
    cursor = view["pages"][-1] if view["pages"] else None
    try:
        state = application.state(run_id)
        active = application.is_active(run_id)
        current = (state.get("attempt"), state.get("updated_at"), active, cursor)
        if view.get("cursor") != current or (active and (not monitor or monotonic() >= view.get("page_until", 0))):
            if "accepts" not in view:
                recipe = application.recipe(run_id)
                view["accepts"] = bool((recipe.get("production_lead") or {}).get("discussion"))
            page = application.conversation(run_id, before=cursor)
            view.update(cursor=current, page=page, before=page.get("before"),
                        ids=[row["id"] for row in page["items"]],
                        delivery=delivery_summary(application, run_id, state, active))
            if monitor:
                view["page_until"] = monotonic() + 2
        # External readers can work on a finished run without changing its state.
        activity, notes = supervision(application, run_id, cache=view if monitor else None, active=active)
    except (ValueError, OSError, TypeError, KeyError):
        st.warning("Workflow records unavailable. Check the run files." if lang == "en" else
                   "暂时无法读取工作对话，请检查任务记录。")
        if monitor:
            monitor_refresh(widget_key, 2000)
        return
    stages = [{"id": key, "name": stage.get("label", key), "status": stage.get("status"),
               "done": stage.get("done"), "total": stage.get("total")}
              for key, stage in state.get("stages", {}).items() if stage.get("status") not in {"skipped", "pending"}]
    spec = dict(run=run_id, name=state.get("name"), status=state.get("status"), active=active,
                production=production_progress(state),
                language=lang, monitor=monitor, attempt=state.get("attempt"), stages=stages,
                activity=activity, notes=notes, watchers=active_watchers(activity, active=active),
                deltas=_live_deltas(application, run_id, view) if active and not cursor else {},
                rows=view["page"]["items"], newer=bool(cursor), older=bool(view.get("before")),
                delivery=view["delivery"], accepts=view["accepts"], ack=view.get("ack"), full=view.get("full"),
                calls=sum(s.get("calls", 0) for s in state.get("usage", {}).values()))
    _panel(spec=spec, key=widget_key, default=None,
           on_change=partial(_on_action, application, run_id, widget_key, view_key, monitor))
    if monitor:
        monitor_refresh(widget_key, 850 if active else 8000, on_resume=partial(_resume_monitor, view))
