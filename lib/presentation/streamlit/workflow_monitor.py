"""One desktop monitor per workspace. Poll only visible previews and keep inspection separate."""
from __future__ import annotations

from collections import Counter
from functools import partial
from pathlib import Path
import re
from time import monotonic, time

import streamlit as st
import streamlit.components.v1 as components

from .task_catalog import status_key
from .workflow_monitor_data import active_watchers, inventory, streams, summary, supervision
from .workflow_monitor_reader import delivery_receipt, read_pane, request_channels
from .workflow_monitor_refresh import monitor_refresh


_board = components.declare_component(
    "workflow_monitor", path=str(Path(__file__).resolve().parents[2] / "components" / "workflow_monitor"))
_ROUTE = "工作监看"


def _selection():
    return dict(page=0, filter="all", query="", pins=[], order=[])


def _grid_state(ws):
    watch = st.query_params.get("watch")
    watch = watch if isinstance(watch, str) and re.fullmatch("[a-f0-9]{32}", watch) else ""
    key = "monitor-grid:" + ws
    state = st.session_state.get(key)
    if not state or state.get("watch") != watch:
        st.session_state.pop("monitor-detail:" + ws, None)
        state = dict(layout=4, tasks=_selection(), requests=_selection(), watch=watch,
                     group="", cache={}, paused=False, scope="")
        st.session_state[key] = state
    return state


def visible_page(rows, selection, layout):
    """Keep each live window in place across token updates, with new work ahead of history."""
    counts = dict(all=len(rows), active=0, watching=0, attention=0, completed=0, errors=0, cancelled=0, other=0)
    by_id = {}
    query = selection["query"].strip().casefold()
    for row in rows:
        category = status_key(row)
        counts[category] += 1
        watched = bool(row.get("watchers"))
        counts["watching"] += watched
        if selection["filter"] == "watching" and not watched:
            continue
        if selection["filter"] not in {"all", "watching", category}:
            continue
        if query and not any(query in str(row.get(k, "")).casefold()
                             for k in ("name", "source", "id", "stage_label", "stage", "unit", "role", "targets", "watchers")):
            continue
        by_id[row["id"]] = row
    # A running request changes its update time on every chunk. Retain its position.
    live = {key for key, row in by_id.items() if status_key(row) == "active"}
    prior = dict.fromkeys(key for key in selection["order"] if key in live)
    selection["order"] = list(prior) + [key for key in by_id if key in live and key not in prior]
    order = dict.fromkeys([key for key in selection["pins"] if key in by_id] + selection["order"] + list(by_id))
    pages = max(1, (len(order) + layout - 1) // layout)
    selection["page"] = min(pages - 1, max(0, selection["page"]))
    start = selection["page"] * layout
    return [by_id[k] for k in list(order)[start:start + layout]], counts, len(order), pages


def _preview(application, row, cache):
    run_id = row["id"]
    version = (row["updated_at"], row["status"], row["calls"])
    saved = cache.setdefault(run_id, {})
    if not row["active"] and saved.get("version") == version:
        return saved["preview"]
    requests = streams(application, run_id, preview_chars=12000)
    active = [r for r in requests if r["status"] == "active"]
    preview = {"requests": len(requests), "streaming": len(active)}
    if row["active"]:
        # Poll the grade at work boundaries, not on each new token.
        last = next((r["id"] for r in requests if r["status"] != "active"), None)
        signal = (row["stage"], row["calls"], last)
        if saved.get("signal") != signal:
            saved.update(signal=signal, sample=summary(application, run_id))
        preview["sample"] = saved["sample"]
        if requests:
            # Prefer a worker with visible output. Stay with it across parallel token updates.
            emitting = [r for r in active if r["text"] or r["reasoning"] or r["truncated"]]
            choices = emitting or active
            current = next((r for r in choices if r["id"] == saved.get("request_id")), None)
            preview["request"] = current or (choices or requests)[0]
            saved["request_id"] = preview["request"]["id"]
            if active and not emitting:
                # Buffered responses can finish between polls. Keep the prior request
                # readable during the next wait unless it is already the displayed draft.
                previous = next((r for r in requests if r["status"] == "completed"), None)
                if previous and previous["stage"] != preview["sample"].get("stage"):
                    preview["previous"] = previous
    else:
        preview["sample"] = summary(application, run_id)
        if requests and not any(preview["sample"].get(k) for k in ("question", "answer", "review")):
            preview["request"] = requests[0]
        saved.update(version=version, preview=preview)
        saved.pop("receipt_until", None)
    return preview


def _buffered_progress(application, panes, state):
    """One engine status read per board, never attribute shared counts to a sample."""
    for pane in panes:
        request = pane.get("request") or {}
        if request.get("status") != "active" or not request.get("structured_buffering"):
            continue
        key = (pane["run"]["id"], request["stage"], request["role"])
        if key != state.get("engine_key") or monotonic() >= state.get("engine_until", 0):
            try:
                value = application.engine_progress(*key)
            except (OSError, KeyError, ValueError, TypeError, AttributeError):
                value = None
            state.update(engine_key=key, engine_until=monotonic() + 2, engine=value)
        return state.get("engine")
    return None


def _snapshot(application, state):
    # Reading the whole workspace every token poll can starve the live panes
    # on a busy disk. Only the inventory is sampled at the task-list cadence.
    cache = state["cache"]
    watch = state["watch"]
    if monotonic() >= state.get("inventory_until", 0):
        inventory_rows = inventory(application, run_id=watch)
        groups = Counter(r["task_group"] for r in inventory_rows) if not watch else {}
        state["groups"] = list(groups.items())
        group = state["group"]
        if group and group not in groups:
            state.update(group="", tasks=_selection(), scope="")
            group = ""
        state["inventory"] = [r for r in inventory_rows if not group or r["task_group"] == group]
        # Include active tasks on other pages in the filter, without opening historical journals.
        for run in state["inventory"]:
            if run["active"]:
                ops, _ = supervision(application, run["id"], cache=cache.setdefault(run["id"], {}), active=True)
                run["watchers"] = active_watchers(ops, active=True)
        state["inventory_until"] = monotonic() + 2
    runs = state["inventory"]
    scope = state.get("scope")
    parent = next((run for run in runs if run["id"] == scope), None)
    if not parent:
        state["scope"] = ""
    choice = state["requests" if parent else "tasks"]
    rows = streams(application, parent["id"], preview_chars=12000) if parent else runs
    visible, counts, matches, pages = visible_page(rows, choice, state["layout"])
    if not parent:
        ids = {row["id"] for row in visible} | {row["id"] for row in runs if row["active"]}
        for key in set(cache) - ids:
            del cache[key]
    panes = []
    channels = state.setdefault("channels", {})
    visible_streams = set()
    for row in visible:
        if parent:
            panes.append({"run": parent, "id": row["id"], "request": row})
        else:
            pane = {"run": row, "id": row["id"], **_preview(application, row, cache)}
            saved = cache[row["id"]]
            if not row["active"]:
                if monotonic() >= saved.get("receipt_until", 0):
                    receipt = delivery_receipt(application, row)
                    pending = (receipt or {}).get("pending")
                    saved.update(receipt=receipt, receipt_until=monotonic() + (2 if pending else 30))
                pane["delivery"] = saved.get("receipt")
            panes.append(pane)
        current = panes[-1]
        request = current.get("request")
        run_id = current["run"]["id"]
        activity, notes = supervision(
            application, run_id, cache=cache.setdefault(run_id, {}), active=current["run"]["active"])
        if parent:
            notes = [note for note in notes if not note.get("unit_id")
                     or note["unit_id"] == request.get("candidate_unit_id")]
        current["activity"] = activity[-12:] + [op for op in activity[:-12] if op["status"] == "running"]
        current["notes"] = notes[-8:]
        for key in ("request", "previous"):
            stream = current.get(key)
            if stream and stream["truncated"]:
                visible_streams.add((run_id, stream["id"]))
                current[key] = request_channels(application, run_id, stream, channels)
        if previous := current.get("previous"):
            current["previous"] = {"stage": previous["stage"], "text": previous["text"][-1200:],
                                   "reasoning": previous["reasoning"][-1200:]}
    for key in set(channels) - visible_streams:
        del channels[key]
    readers = state.setdefault("readers", {})
    for key in set(readers) - {p["run"]["id"] for p in panes}:
        del readers[key]
    return dict(scope=state["scope"], watch=watch, group=state["group"],
                groups=[] if parent else state["groups"], parent=parent, panes=panes, counts=counts, matches=matches,
                engine=_buffered_progress(application, panes, state),
                pages=pages, layout=state["layout"],
                **{k: choice[k] for k in ("filter", "pins", "query", "page")})


def _resume(state):
    state.pop("inventory_until", None)
    for saved in state["cache"].values():
        saved.pop("supervision_until", None)


def _action(application, ws, widget, state):
    event = st.session_state.get(widget)
    if not isinstance(event, dict) or st.session_state.get("ws") != ws or st.session_state.get("nav") != _ROUTE:
        return
    view = state.get("view") or {}
    if (not view or event.get("scope") != view["scope"] or st.session_state.get("monitor-detail:" + ws)
            or event.get("watch", "") != state["watch"] or event.get("group", "") != state["group"]):
        return
    choice = state["requests" if view["scope"] else "tasks"]
    action, value = event.get("action"), event.get("value")
    if action in ("all_runs", "manage") and state["watch"] and not view["scope"]:
        if action == "all_runs" or view["counts"]["all"]:
            state["navigate"] = action
        return
    if state["watch"] and not view["scope"] and action in ("filter", "search", "layout", "pin"):
        return
    if action in ("history", "older", "newer", "message") and isinstance(value, dict) and not view["scope"]:
        pane = next((p for p in view["panes"] if p["id"] == value.get("pane")), None)
        if pane:
            response = read_pane(application, state, pane, action, value.get("item"))
            # Send the page once. The client keeps scroll and expansion per window.
            state["response"] = dict(pane=pane["id"], serial=event.get("serial"), payload=response)
        return
    if action == "pause":
        state["paused"] = not state["paused"]
        if not state["paused"]:
            _resume(state)
        return
    if state["paused"] and action not in ("open", "process"):
        return
    if action == "group" and not state["watch"] and not view["scope"] and isinstance(value, str):
        if not value or value in dict(state["groups"]):
            state.update(group=value, tasks=_selection(), inventory_until=0)
    elif action == "layout" and type(value) is int and value in (2, 4, 6):
        choice["page"] = choice["page"] * state["layout"] // value
        state["layout"] = value
    elif action == "filter" and value in ("all", "active", "watching", "attention", "completed", "errors", "cancelled"):
        choice.update(filter=value, page=0)
    elif action == "search" and isinstance(value, str):
        choice.update(query=value.strip()[:128], page=0)
    elif action == "reset":
        choice.update(query="", filter="all", page=0)
    elif action == "page" and type(value) is int and 0 <= value < view["pages"]:
        choice["page"] = value
    elif action == "back":
        state["scope"] = ""
    else:
        pane = next((p for p in view["panes"] if p["id"] == value), None)
        if not pane:
            return
        if action == "pin":
            pins = choice["pins"]
            if value in pins:
                pins.remove(value)
            else:
                pins.insert(0, value)
                del pins[6:]
                choice["page"] = 0
        elif action == "requests" and not view["scope"]:
            state.update(scope=value, requests=_selection())
        elif action in ("open", "process"):
            run_id = pane["run"]["id"]
            detail = (run_id, pane["request"]["stage"], value) if view["scope"] else (run_id, "", "")
            st.session_state["monitor-detail:" + ws] = detail
            st.session_state["monitor-pane:" + ws] = (
                "request" if view["scope"] else "process" if action == "process" or pane["run"]["active"] else "auto")
            sample = pane.get("sample") or {}
            st.session_state["monitor-record:" + ws] = {"target": sample.get("stage"), "offset": 0}
            state["handoff"] = True


@st.fragment
def _grid(application, ws, navigate):
    if st.session_state.get("nav") != _ROUTE or st.session_state.get("ws") != ws:
        return
    state = _grid_state(ws)
    destination = state.pop("navigate", None)
    if destination:
        st.query_params.pop("watch", None)
        if destination == "manage":
            _open_task(ws, state["watch"], navigate)
        st.rerun()
    if state.pop("handoff", False):
        st.rerun()
    if st.session_state.get("monitor-detail:" + ws):
        return
    # Deliver the requested page immediately. A poll of all visible streams can
    # otherwise delay the reader and a fragment rerun can discard its response.
    response = state.get("response")
    delay = 600
    if not state.get("view") or (not state["paused"] and not response):
        try:
            previous = state.get("view", {}).get("panes")
            state["view"] = _snapshot(application, state)
            panes = state["view"]["panes"]
            busy = any(r["active"] or r["status"] == "queued" for r in state["inventory"])
            delay = 2000 if busy else 8000
            if previous != panes and any(p["run"]["active"] for p in panes):
                delay = 600
            # Identical component props are coalesced while the provider buffers
            # its first delta. Timestamp actual polls, never extrapolate tokens.
            if any((r := p.get("request")) and r["status"] == "active" and not (r["text"] or r["reasoning"])
                   for p in panes):
                state["view"]["observed_at"] = int(time() * 1000)
        except (OSError, ValueError):
            st.warning("Cannot read the task list." if st.session_state.get("ui_language") == "en"
                       else "暂时无法读取任务列表，正在重试。")
            monitor_refresh(ws, 2000)
            return
    widget = "workflow-monitor:" + ws + ":" + state["watch"]
    _board(spec={**state["view"], "paused": state["paused"], "response": response,
                 "language": st.session_state.get("ui_language", "zh")},
           key=widget, default=None, on_change=partial(_action, application, ws, widget, state))
    state.pop("response", None)
    if not state["paused"]:
        monitor_refresh(ws, delay, on_resume=partial(_resume, state))


def _open_task(ws, run_id, navigate):
    from .task_management_page import locate_task_conversation
    st.session_state.pop("monitor-detail:" + ws, None)
    locate_task_conversation(ws, run_id)
    navigate("任务管理")


def _choose_record(widget, ws, run_id, counts):
    event = st.session_state.get(widget)
    if not isinstance(event, dict) or event.get("scope") != run_id or event.get("action") != "record":
        return
    value = event.get("value")
    if not isinstance(value, dict):
        return
    target, offset = value.get("target"), value.get("offset")
    if isinstance(target, str) and type(offset) is int and 0 <= offset < counts.get(target, 0):
        st.session_state["monitor-record:" + ws] = dict(target=target, offset=offset)


def _published(application, run_id, ws, publication, language):
    from .workflow_monitor_data import published_record

    selection = st.session_state.get("monitor-record:" + ws, {})
    try:
        page = published_record(application, run_id, publication, selection)
    except (OSError, ValueError, TypeError, KeyError, IndexError):
        st.warning("无法核实这条训练记录，请重新打开任务。" if language != "en"
                   else "Could not verify this training record. Reopen the task.")
        return
    widget = f"monitor-publication:{ws}:{run_id}"
    _board(spec=dict(publication=page, scope=run_id, language=language), key=widget, default=None,
           on_change=partial(_choose_record, widget, ws, run_id, page["counts"]))


def render_monitor(application, ws, navigate):
    st.html("""<style>
      /* The transparent app toolbar otherwise intercepts the first row of monitor controls. */
      [data-testid="stHeader"],[data-testid="stToolbar"]{pointer-events:none!important}
      [data-testid="stExpandSidebarButton"]{pointer-events:auto!important}
      iframe[data-monitor-expanded]{
        position:fixed!important;inset:0;width:100vw!important;height:100vh!important;
        max-height:none!important;max-width:none!important;z-index:999999;background:#fff}
      [data-testid="stApp"] [data-testid="stMainBlockContainer"]{padding-bottom:0}
      .st-key-monitor-controls [data-testid="stButton"] button{
        white-space:nowrap;border:0!important;box-shadow:none!important;background:transparent!important;
        padding:5px 10px!important;min-height:33px!important;color:#425570!important}
      .st-key-monitor-controls [data-testid="stButton"] button:hover{
        background:#e3edfc!important;color:#144fae!important}
      .st-key-monitor-controls [data-testid="stButton"] button:disabled{
        opacity:1!important;color:#144fae!important;font-weight:600!important;
        background:#fff!important;cursor:default;border:1px solid #dbe2eb!important}
      .st-key-monitor-controls [data-testid="stHorizontalBlock"]{gap:6px;flex-wrap:nowrap}
      .st-key-monitor-controls [data-testid="stElementContainer"]:last-child{margin-left:auto}
    </style>""")
    key = "monitor-detail:" + ws
    _grid_state(ws)
    detail = st.session_state.get(key)
    if not detail:
        _grid(application, ws, navigate)
        return
    run_id, stage, request = detail
    from .workflow_monitor_data import publication_info

    mode_key = "monitor-pane:" + ws
    mode = st.session_state.get(mode_key, "request" if request else "auto")
    language = st.session_state.get("ui_language", "zh")
    if mode in ("auto", "final"):
        publication = publication_info(application, run_id)
        if mode == "auto":
            mode = "final" if publication["counts"] else "process"
            st.session_state[mode_key] = mode
    with st.container(key="monitor-controls", horizontal=True, gap="small", vertical_alignment="center"):
        st.button("返回监看", icon=":material/arrow_back:", on_click=st.session_state.pop, args=(key, None))
        views = [("final", "最终问答"), ("process", "工作过程")]
        if request:
            views.append(("request", "本次请求"))
        for value, label in views:
            st.button(label, key=f"monitor-tab-{value}", disabled=mode == value,
                      on_click=st.session_state.update, args=({mode_key: value},))
        if mode == "request":
            st.caption(f"{stage} · #{request[:10]}")
        st.button("打开任务", icon=":material/work_history:", on_click=_open_task, args=(ws, run_id, navigate))
    if mode == "final":
        _published(application, run_id, ws, publication, language)
    elif mode == "request":
        from .workflow_stream_view import render_monitor_request
        render_monitor_request(application, run_id, stage, request)
    else:
        from .workflow_conversation_view import render_workflow_conversation
        render_workflow_conversation(application, run_id, monitor=True)
