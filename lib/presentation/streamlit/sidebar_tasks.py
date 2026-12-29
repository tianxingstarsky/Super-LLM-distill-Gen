"""Compact shortcuts for concurrent tasks in the selected workspace."""
from __future__ import annotations

import html

import streamlit as st

from lib.presentation.streamlit.i18n import translate
from lib.presentation.streamlit.task_catalog import catalog_runs, group_name, status_key, status_label


SHORTCUT_LIMIT = 3
ACTIONABLE = {"active", "attention", "errors"}


def recent_tasks(runs: list[dict]) -> list[dict]:
    """Choose one batch per task, preferring live work, then queued work, then recency."""
    def order(run):
        active = status_key(run) == "active"
        return (active, active and run.get("status") != "queued",
                str(run.get("updated_at") or run.get("created_at") or ""))

    by_name = {}
    for run in sorted(runs, key=order, reverse=True):
        if run.get("id"):
            by_name.setdefault(group_name(run), run)
    return list(by_name.values())


def _resume_candidate(runs: list[dict]) -> dict | None:
    """Show active work first, then the most recent task needing attention."""
    return next(iter(_shortcut_runs(runs, limit=1)), None)


def _shortcut_runs(runs: list[dict], limit: int = SHORTCUT_LIMIT) -> list[dict]:
    """Keep live runs easy to switch while reserving room for attention."""
    if limit <= 0:
        return []
    ordered = recent_tasks(runs)
    actionable = [run for run in ordered if status_key(run) in ACTIONABLE]
    if not actionable:
        return ordered[:1]
    selected = actionable[:limit]
    if limit > 1 and all(status_key(run) == "active" for run in selected):
        attention = next((run for run in actionable[limit:] if status_key(run) != "active"), None)
        if attention:
            selected[-1] = attention
    return selected


def open_task(workspace_id: str, run_id: str) -> None:
    """Open the exact home or sidebar shortcut, even outside the current filter."""
    from lib.presentation.streamlit.task_management_page import _switch_run

    # Widget callbacks run before the next script render. A stale sidebar button
    # must never hand off a task from another workspace.
    if st.session_state.get("ws", workspace_id) != workspace_id:
        return
    st.session_state["nav"] = "任务管理"
    st.session_state[f"task-view:{workspace_id}"] = "数据工作流"
    st.session_state[f"task-center-focus:{workspace_id}"] = False
    _switch_run(workspace_id, run_id)


def render_sidebar_tasks(application, workspace_id: str) -> None:
    """Read only the current workspace's compact task inventory."""
    try:
        runs = catalog_runs(application)
        shortcuts = _shortcut_runs(runs)
    except (OSError, ValueError):
        return
    if not shortcuts:
        return
    language = st.session_state.get("ui_language", "zh")
    with st.sidebar.container(border=False, key="sidebar-recent-work", gap="small"):
        st.caption(translate("最近任务", language))
        for candidate in shortcuts:
            run_id = str(candidate["id"])
            status = translate(status_label(candidate), language)
            name = group_name(candidate).replace("\r", " ").replace("\n", " ")
            with st.container(horizontal=True, wrap=False, vertical_alignment="center", gap="small",
                              key=f"sidebar-task-row-{workspace_id}-{run_id}"):
                st.html('<div class="df-sidebar-recent-task"><strong data-user-content title="'
                        + html.escape(name, quote=True) + '">' + html.escape(name)
                        + '</strong><small data-status="'
                        + html.escape(str(candidate.get("status", "")), quote=True) + '">'
                        + html.escape(status) + '</small></div>')
                st.button("查看 →", key=f"sidebar-task:{workspace_id}:{run_id}",
                          on_click=open_task, args=(workspace_id, run_id), width="content")
        remaining = len({group_name(run) for run in runs}) - len(shortcuts)
        if remaining > 0:
            st.caption(f"{remaining:,} more in Work Manager" if language == "en" else
                       f"工作管理另有 {remaining:,} 项任务")
