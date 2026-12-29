"""Show actual model deltas for an open node or a single monitored request."""
from __future__ import annotations

from pathlib import Path

import streamlit as st
import streamlit.components.v1 as components

from .workflow_monitor_refresh import monitor_refresh


_output = components.declare_component(
    "workflow_stream", path=str(Path(__file__).resolve().parents[2] / "components" / "workflow_stream"))
_FIELDS = ("id", "stage", "unit", "role", "status", "text", "reasoning", "updated_at",
           "started_at", "attempt", "run_attempt", "text_chars", "reasoning_chars", "truncated",
           "structured_buffering", "reasoning_repeats")


def stream_spec(rows: list[dict], run_id: str, stage: str, language: str, *,
                selected_id=None, ack_serial=None, delta=None, follow_latest=True,
                delta_enabled=False, reader_height=None) -> dict:
    """Send only this node's received output, never arbitrary journal metadata."""
    selected = [{key: row[key] for key in _FIELDS if key in row}
                for row in rows if row.get("stage") == stage][:32]
    selected.sort(key=lambda row: (row.get("started_at") or row.get("updated_at", ""), row["id"]))
    if delta is not None or delta_enabled:
        for row in selected:
            row["text"] = row["reasoning"] = ""
            if row["id"] == selected_id and delta is not None:
                row["truncated"] = delta.get("truncated", False)
    spec = {"context": f"{run_id}:{stage}", "rows": selected,
            "language": "en" if language == "en" else "zh", "labels": {},
            "selected_id": selected_id, "ack_serial": ack_serial, "delta": delta,
            "follow_latest": follow_latest}
    if type(reader_height) is int and 160 <= reader_height <= 600:
        spec["reader_height"] = reader_height
    return spec


def accept_selection(event, context, request_ids, previous_serial):
    """Treat iframe selections as untrusted; a late event cannot select another node."""
    if (not isinstance(event, dict) or event.get("context") != context
            or "receipt" in event
            or not isinstance(event.get("serial"), str) or not 1 <= len(event["serial"]) <= 128
            or event["serial"] == previous_serial or type(event.get("follow_latest")) is not bool
            or type(event.get("reset", False)) is not bool):
        return None
    request_id = event.get("request_id")
    if request_id is not None and not isinstance(request_id, str):
        return None
    if request_id not in request_ids and not (request_id is None and event["follow_latest"]):
        return None
    return {"id": request_id, "follow": event["follow_latest"], "serial": event["serial"],
            "reset": event.get("reset", False)}


def accept_receipt(event, context, selected_id, selection_serial, offer):
    """Advance only after this view has consumed the exact bounded page offered."""
    if (not isinstance(event, dict) or event.get("receipt") is not True
            or event.get("context") != context or event.get("request_id") != selected_id
            or event.get("selection_serial") != selection_serial
            or not isinstance(event.get("serial"), str) or not 1 <= len(event["serial"]) <= 128
            or not isinstance(offer, dict) or offer.get("id") != selected_id
            or type(event.get("next_offset")) is not int
            or event["next_offset"] != offer.get("next_offset")
            or event["next_offset"] <= offer.get("offset", 0)):
        return None
    return event["next_offset"]


@st.fragment(run_every=0.5)
def render_stream_output(application, run_id: str, stage: str, *, reader_height=None) -> None:
    # Only this small fragment refreshes rapidly. The component keeps its text
    # nodes and appends the received suffix; it never replays a finished answer.
    # A queued fragment tick can outlive the page that mounted it. Leaving the
    # workflow or its task view must stop disk reads before the next app render.
    route = st.session_state.get("nav")
    if route is not None and route not in {
        "任务管理", "工作管理", "自动工作流", "数据生成", "人工问答增强"
    }:
        return
    if (route in {"任务管理", "工作管理"}
            and st.session_state.get(f"task-view:{st.session_state.get('ws', 'default')}")
            not in {None, "数据工作流"}):
        return
    if not st.session_state.get(f"canvas-open:live-canvas:{run_id}"):
        return
    # A fast fragment may still have the previous node's arguments while its
    # parent commits a new selection. Do not read or acknowledge that old view.
    selected_stage = st.session_state.get(f"workflow-stage:{run_id}")
    if selected_stage is not None and selected_stage != stage:
        return
    reader = getattr(application, "read_streams", None)
    if reader is None:
        st.caption("该节点暂无模型输出，运行信息见节点日志。")
        return
    try:
        requests = reader(run_id, stage=stage)
        requests = [row for row in requests if row.get("stage") == stage]
        if not requests:
            # Local-only stages and old runs may have no model journal. Do not
            # mount an empty reader or discard any preserved reading cursor.
            st.caption("该节点暂无模型输出，运行信息见节点日志。")
            return
        _render_stream_reader(application, run_id, stage, f"{run_id}:{stage}",
                              requests=requests, reader_height=reader_height)
    except (OSError, ValueError, KeyError, TypeError):
        st.caption("实时输出暂时无法读取；已完成的样本断点仍会保留。")


def render_diagnostic_link(application, *, navigate=None):
    """Expose a diagnostic journal without registering it as a training task."""
    import re
    english = st.session_state.get("ui_language") == "en"
    run_id = st.query_params.get("diagnostic", "")
    if re.fullmatch("[a-f0-9]{32}", run_id):
        try:
            state = application.state(run_id)
        except (OSError, ValueError, TypeError, KeyError):
            return False
        if st.button("Back to monitor" if english else "返回工作监看"):
            del st.query_params["diagnostic"]
            st.rerun()
        st.subheader(state.get("name") or ("Diagnostics" if english else "诊断任务"))
        _diagnostic_stream(application, run_id, state.get("stage", "review"))
        return True
    _diagnostic_links(application, navigate)
    return False


@st.fragment(run_every=3)
def _diagnostic_links(application, navigate):
    english = st.session_state.get("ui_language") == "en"
    try:
        runs = list(application.task_runs())
        if not runs:
            return
        live = [r for r in runs if r["status"] == "running" and application.is_active(r["id"])]
        label = ("Live diagnostics" if english else "查看实时诊断") if live else (
            "Last diagnostic" if english else "最近诊断")
        for run in live or [max(runs, key=lambda r: r.get("updated_at", ""))]:
            if st.button(f'{label} · {run["name"]}', key="diagnostic-" + run["id"]):
                if navigate:
                    navigate("工作监看")
                st.query_params["diagnostic"] = run["id"]
                st.rerun()
    except (OSError, ValueError, TypeError, KeyError):
        st.caption("Diagnostics unavailable" if english else "诊断记录暂不可用")


@st.fragment(run_every=0.5)
def _diagnostic_stream(application, run_id, stage):
    english = st.session_state.get("ui_language") == "en"
    try:
        requests = application.read_streams(run_id, stage=stage)
        if requests:
            _render_stream_reader(application, run_id, stage, "diagnostic:" + run_id,
                                  requests=requests, reader_height=600)
        else:
            st.caption("Waiting for the first request" if english else "等待首个请求")
    except (OSError, ValueError, KeyError):
        st.info("Waiting for the diagnostic log" if english else "等待诊断日志")


@st.fragment
def render_monitor_request(application, run_id: str, stage: str, request_id: str) -> None:
    """Read one journal directly, even if newer requests have filled the node's preview."""
    workspace = st.session_state.get("ws", "default")
    if (st.session_state.get("nav") != "工作监看"
            or st.session_state.get(f"monitor-pane:{workspace}", "request") != "request"
            or st.session_state.get(f"monitor-detail:{workspace}") != (run_id, stage, request_id)):
        return
    context = f"monitor:{workspace}:{run_id}:{stage}:{request_id}"
    try:
        _render_stream_reader(application, run_id, stage, context, fixed_id=request_id, reader_height=600)
    except (OSError, ValueError, KeyError, TypeError) as error:
        english = st.session_state.get("ui_language") == "en"
        if isinstance(error, FileNotFoundError) or str(error) == "model_stream_request_not_found":
            st.info("This request is no longer available. Return to the monitor to select another request."
                    if english else "这条请求的记录已不可用。请返回工作监看，选择其他请求。")
        else:
            st.warning("Unable to read this request right now. Check the task records."
                       if english else "暂时无法读取这条请求，请检查任务记录。")
            monitor_refresh(context, 2000)


def _render_stream_reader(application, run_id: str, stage: str, context: str, *,
                          requests=None, fixed_id=None, reader_height=None) -> None:
    """Keep one unacknowledged page per reader. Only the node reader can switch requests."""
    view_key = f"workflow-token-view:{context}"
    cursor_key = f"workflow-token-cursor:{context}"
    offer_key = f"workflow-token-offer:{context}"
    view = st.session_state.get(view_key, {"follow": fixed_id is None, "id": fixed_id, "serial": None})
    selected_id = fixed_id
    if fixed_id is None:
        if view["follow"]:
            active = [row for row in requests if row.get("status") == "active"]
            selected_id = max(active or requests,
                              key=lambda row: (row.get("started_at") or row.get("updated_at", ""), row["id"]))["id"]
        elif any(row["id"] == view["id"] for row in requests):
            selected_id = view["id"]
    delta = None
    read_delta = getattr(application, "read_stream_delta", None)
    if selected_id is not None and read_delta:
        cursor = st.session_state.get(cursor_key, {})
        offset = cursor.get("offset", 0) if cursor.get("id") == selected_id else 0
        offer = st.session_state.get(offer_key)
        if offer and offer.get("id") == selected_id and offer.get("offset") == offset:
            delta = offer
        else:
            delta = read_delta(run_id, selected_id, stage=stage, offset=offset)
        if delta["id"] != selected_id or delta["stage"] != stage:
            raise ValueError("invalid_stream_delta")
        # A late-mounted iframe can miss a render. Resend until it confirms consumption.
        if delta["next_offset"] > offset:
            st.session_state[offer_key] = delta
        else:
            st.session_state.pop(offer_key, None)
    else:
        st.session_state.pop(offer_key, None)
    if fixed_id is not None:
        if delta is None:
            raise ValueError("model_stream_request_not_found")
        requests = [delta]
    spec = stream_spec(requests, run_id, stage, st.session_state.get("ui_language", "zh"),
                       selected_id=selected_id, ack_serial=view["serial"], delta=delta,
                       follow_latest=view["follow"], delta_enabled=read_delta is not None,
                       reader_height=reader_height)
    spec["context"] = context
    if fixed_id is not None:
        spec["monitor_request"] = True
    event = _output(spec=spec, key=f"workflow-token-output:{context}", default=None)
    consumed = accept_receipt(event, context, selected_id, view["serial"], st.session_state.get(offer_key))
    if consumed is not None:
        st.session_state[cursor_key] = {"id": selected_id, "offset": consumed}
        st.session_state.pop(offer_key, None)
    accepted = accept_selection(event, context, {row["id"] for row in requests}, view["serial"])
    # A remounted iframe requests a replay from byte zero. It cannot unpin a monitor.
    if accepted and (fixed_id is None or (accepted["reset"] and not accepted["follow"] and accepted["id"] == fixed_id)):
        st.session_state[view_key] = accepted
        st.session_state.pop(cursor_key, None)
        st.session_state.pop(offer_key, None)
        delta = None  # The new reader still needs its first page.
    if fixed_id is not None and (delta is None or not delta["done"] or offer_key in st.session_state):
        monitor_refresh(context, 500)
