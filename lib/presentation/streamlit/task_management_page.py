"""Selectable task list backed by persisted workflow runs and their events.

The caller owns the page header and the other task-management tabs. This
module renders the data-workflow tab without duplicating workflow execution.
"""
from __future__ import annotations

from collections import Counter
import html
import re
from typing import Callable

import streamlit as st
from streamlit.runtime.scriptrunner import get_script_run_ctx
from lib.domain.workflow_delivery import has_deliverable_results

from lib.application.workflow_service import WorkflowApplication
from lib.presentation.streamlit.shared import format_task_time
from lib.presentation.streamlit.task_catalog import (
    ATTENTION_LABELS, RUN_FILTERS, catalog_runs, group_name, run_summary, stage_progress, status_key, status_label,
)
from lib.presentation.streamlit.i18n import UntranslatedText, translate
from lib.domain.workflow_production import delivery_goals
from lib.presentation.streamlit.workflow_page import EVENT_LABELS, TARGET_LABELS, render_run, _run_activity


# Preserve saved filters from earlier workspaces while using one display vocabulary.
FILTER_KEYS = {("全部" if key == "all" else "未结束" if key == "active" else label): key
               for key, label in RUN_FILTERS.items()}
PAGE_SIZE = 50
STATUS_GLYPHS = {"queued": "○", "running": "◉", "completed": "✓", "failed": "!",
                 "cancelled": "■", "needs_attention": "◇"}
MARKDOWN_META = re.compile(r"([\\`*_{}\[\]()#+.!|>~-])")
TARGET_SHORT_LABELS = {
    "cpt": "CPT", "sft": "SFT", "dpo": "DPO", "cot": "CoT", "orpo": "ORPO",
    "rlaif": "RLAIF", "agent": "Agent", "multiturn": "Multi-turn", "gsm8k": "GSM8K",
}


def _button_text(value: object) -> str:
    """Keep user-provided task names literal inside Streamlit Markdown labels."""
    return MARKDOWN_META.sub(r"\\\1", str(value).replace("\r", " ").replace("\n", " "))


def _run_card_html(run: dict, *, language: str = "zh") -> tuple[str, str]:
    status = str(run.get("status", "queued"))
    safe_status = html.escape(status, quote=True)
    done, total = stage_progress(run)
    percent = round(100 * done / total) if total else 0
    progress_label = "已完成节点"
    goals = (run.get("production") or {}).get("goals", {})
    soft = (run.get("production") or {}).get("version", 1) >= 2
    if goals and not soft:
        total = sum(goal["goal"] for goal in goals.values())
        done = sum(min(goal["goal"], goal.get("eligible", 0)) for goal in goals.values())
        percent = round(100 * done / total) if total else 0
        progress_label = "合格数量"
    count_text = f'{progress_label} <b>{done:,}/{total:,}</b>'
    output = ""
    if goals and soft:
        actual = sum(goal.get("eligible", 0) for goal in goals.values())
        expected = sum(goal["goal"] for goal in goals.values())
        output = ('<div class="df-task-card-output"><span>产出 / 期望</span>'
                  f'<b>{actual:,}/{expected:,}</b></div>')
    targets = delivery_goals(run)
    full_labels = [translate(TARGET_LABELS.get(target, str(target).upper()), language)
                   for target in targets]
    # Short types scan on one line. Both the tooltip and the accessible text
    # retain the complete training-target meaning in the active UI language.
    tags = "".join(
        f'<span title="{html.escape(full_label, quote=True)}">'
        f'<span aria-hidden="true">{html.escape(TARGET_SHORT_LABELS.get(target, str(target).upper()))}</span>'
        f'<span class="df-task-sr-only">{html.escape(full_label)}</span></span>'
        for target, full_label in zip(targets[:3], full_labels[:3])
    )
    if len(targets) > 3:
        remaining = html.escape(" · ".join(full_labels[3:]), quote=True)
        tags += (f'<span title="{remaining}"><span aria-hidden="true">+{len(targets) - 3}</span>'
                 f'<span class="df-task-sr-only">{remaining}</span></span>')
    if not tags:
        tags = '<span>未指定目标</span>'
    moment = format_task_time(run.get("updated_at") or run.get("created_at"))
    compact_moment = html.escape(moment.replace(" 北京时间", ""))
    heading = (f'<div class="df-task-card-top"><span class="df-task-status" data-status="{safe_status}">'
               f'<i>{STATUS_GLYPHS.get(status, "!")}</i>{html.escape(translate(status_label(run), language))}</span>'
               f'<time title="{html.escape(moment, quote=True)}">{compact_moment}</time></div>')
    source_modes = {"document": "文档资料", "agent": "Agent 上下文", "brief": "开放需求",
                    "arithmetic": "模板算术题（GSM8K 格式）", "planned_sft": "复用原计划"}
    source_label = source_modes.get(run.get("source_mode"), "来源未知")
    source_names = run.get("source_names", [])
    source_text = "、".join(str(name) for name in source_names[:2])
    if len(source_names) > 2:
        source_text += f" · +{len(source_names) - 2}"
    if not source_text:
        source_text = str(run.get("source_brief") or "")
    source_title = html.escape(source_text, quote=True)
    activity = _run_activity(run)
    activity_markup = ""
    if activity:
        stage_label = translate(activity["title"], language)
        request_label = translate(activity["request_state"], language)
        parts = next((value for label, value in activity["details"] if label == "已解析段"), None)
        tokens = [f'{html.escape(stage_label)} · {html.escape(request_label)}' if request_label else html.escape(stage_label)]
        if parts is not None:
            tokens.append(f'{html.escape(translate("已解析段", language))} <b>{parts:,}</b>')
        if activity["calls"] is not None:
            tokens.append(f'{html.escape(translate("累计模型调用", language))} <b>{activity["calls"]:,}</b>')
        activity_markup = '<div class="df-task-card-activity">' + '<span> · </span>'.join(tokens) + '</div>'
    detail = (f'<div class="df-task-card-targets">{tags}</div>'
              f'<div class="df-task-card-source"><b>{source_label}</b>'
              f'<span data-user-content title="{source_title}">{html.escape(source_text)}</span></div>'
              f'{activity_markup}{output}'
              f'<div class="df-task-card-progress"><span>{count_text}</span>'
              f'<span>#{html.escape(str(run.get("id", ""))[:8])}</span></div>'
              f'<div class="df-task-meter" data-status="{safe_status}" role="progressbar" aria-label="{progress_label}" '
              f'aria-valuemin="0" aria-valuemax="{total}" aria-valuenow="{done}">'
              f'<i style="width:{percent}%"></i></div>')
    return heading, detail


def _recent_events_html(run: dict) -> str:
    """Show run-wide recent events, independent of the selected stage inspector."""
    events = run.get("events", [])[-3:]
    if not events:
        return ('<div class="df-task-activity df-task-activity-empty">'
                '<div class="df-task-activity-head"><strong>运行动态</strong></div>'
                '<span>尚无运行事件；启动后这里会显示实际处理记录。</span></div>')
    stages = run.get("stages", {})
    rows = []
    for event in reversed(events):
        stage_key = str(event.get("stage", ""))
        stage_name = ("CPT 语料处理" if stage_key == "cpt" else
                      str(stages.get(stage_key, {}).get("label", stage_key or "工作流")))
        kind = str(event.get("kind", "event"))
        label = EVENT_LABELS.get(kind, kind.replace("_", " "))
        moment = format_task_time(event.get("at"))
        rows.append('<div class="df-task-activity-event">'
                    f'<i data-kind="{html.escape(kind, quote=True)}"></i>'
                    f'<span><b>{html.escape(stage_name)}</b> · <span>{html.escape(label)}</span></span>'
                    f'<time>{html.escape(moment)}</time></div>')
    return ('<div class="df-task-activity"><div class="df-task-activity-head">'
            f'<strong>运行动态</strong><small>最近 {len(events)} 条</small></div>'
            '<div class="df-task-activity-list">'
            + "".join(rows) + '</div></div>')


def _filtered_runs(runs: list[dict], status_filter: str, search: str) -> list[dict]:
    category = FILTER_KEYS.get(status_filter, "all")
    needle = search.casefold().strip()
    result = []
    for run in runs:
        if category != "all" and status_key(run) != category:
            continue
        if not needle:
            result.append(run)
            continue
        haystack = " ".join([group_name(run), str(run.get("name", "")), str(run.get("id", "")),
                             " ".join(str(target) for target in run.get("targets", [])),
                             " ".join(str(name) for name in run.get("source_names", [])),
                             str(run.get("source_brief", "")),
                             format_task_time(run.get("created_at")),
                             format_task_time(run.get("updated_at"))]).casefold()
        if needle and needle not in haystack:
            continue
        result.append(run)
    return result


def _group_runs(runs):
    """Keep the inventory's date order within a task, including its recovery batches."""
    groups = {}
    for run in runs:
        groups.setdefault(group_name(run), []).append(run)
    return groups


def _preferred_run(runs):
    return next((r for r in runs if status_key(r) == "active"), runs[0] if runs else None)


def _select_group(ws):
    if st.session_state.get("ws", ws) != ws:
        return
    for field in ("run", "locate", "locate-batch", "reason"):
        st.session_state.pop(f"task-center-{field}:{ws}", None)
    st.session_state[f"task-center-filter:{ws}"] = "全部"
    st.session_state[f"task-center-search:{ws}"] = ""
    st.session_state[f"task-center-page:{ws}"] = 0


def _select_batch(ws):
    selected = st.session_state.get(f"task-center-batch:{ws}")
    if selected and st.session_state.get("ws", ws) == ws:
        st.session_state[f"task-center-run:{ws}"] = selected
        st.session_state[f"task-center-locate-batch:{ws}"] = selected


def _watch_batch(navigate, ws, run_id):
    for key in ("monitor-grid", "monitor-detail"):
        st.session_state.pop(f"{key}:{ws}", None)
    navigate("工作监看")
    st.query_params["watch"] = run_id


def _select_run(selection_key: str, run_id: str) -> None:
    st.session_state[selection_key] = run_id


def _switch_run(workspace_id: str, run_id: str) -> None:
    """Locate a shortcut's exact run without changing pages or workspaces."""
    if st.session_state.get("ws", workspace_id) != workspace_id:
        return
    st.session_state[f"task-center-run:{workspace_id}"] = run_id
    st.session_state[f"task-center-filter:{workspace_id}"] = "全部"
    st.session_state[f"task-center-search:{workspace_id}"] = ""
    st.session_state[f"task-center-locate:{workspace_id}"] = run_id


def locate_task_conversation(workspace_id: str, run_id: str) -> None:
    """Open a watch link through the same task selector as the toolbar."""
    _switch_run(workspace_id, run_id)
    st.session_state.pop(f"task-view:{workspace_id}", None)
    st.session_state[f"task-center-focus:{workspace_id}"] = False
    st.session_state[f"workflow-result-view-memory:{run_id}"] = "工作对话"
    st.session_state.pop(f"workflow-result-view:{run_id}", None)


def _change_page(page_key: str, page: int) -> None:
    st.session_state[page_key] = page


def _jump_to_page(page_key: str, jump_key: str) -> None:
    """Convert the operator's one-based page number to the list's offset."""
    st.session_state[page_key] = int(st.session_state[jump_key]) - 1


def _task_inventory_active(workspace_id: str) -> bool:
    """Ignore a queued timer after the operator leaves this task view."""
    if st.session_state.get("ws", workspace_id) != workspace_id:
        return False
    route = st.session_state.get("nav")
    if route is not None and route not in {"任务管理", "工作管理"}:
        return False
    return st.session_state.get(f"task-view:{workspace_id}") in {None, "数据工作流"}


@st.fragment(run_every=3)
def _status_bar(application, ws, group):
    """Update counts without replaying the running task or its editable inspector."""
    if not _task_inventory_active(ws):
        return
    rows = catalog_runs(application)
    counts = {key: (label, count) for key, label, count in run_summary(
        r for r in rows if not group or group_name(r) == group)}
    language = st.session_state.get("ui_language", "zh")

    def option(value):
        label, count = counts[FILTER_KEYS[value]]
        return f"{translate(label, language)}  {count:,}"

    key = f"task-center-filter:{ws}"
    selected = st.segmented_control("筛选任务", list(FILTER_KEYS), key=key,
                                    default=None if key in st.session_state else "全部",
                                    format_func=option, label_visibility="collapsed") or "全部"
    previous = st.session_state.get(key + ":last")
    st.session_state[key + ":last"] = selected
    ctx = get_script_run_ctx()
    if previous != selected and ctx and ctx.fragment_ids_this_run:
        st.rerun()
    return selected


@st.fragment(run_every=2)
def _render_task_cards(application: WorkflowApplication, workspace_id: str, visible: list[dict]) -> None:
    """Refresh status in place without rebuilding inputs or the run inspector.

The outer render owns filtering, pagination and selection. A timer keeps that
same visible page and refreshes its persisted summaries; only a user's card
click requests a full render to select a different detail view.
    """
    if not _task_inventory_active(workspace_id):
        return
    current = {str(run["id"]): run for run in catalog_runs(application)}
    selection_key = f"task-center-run:{workspace_id}"
    selected_id = st.session_state.get(selection_key)
    with st.container(height=600 if len(visible) > 3 else "content", border=False):
        for saved in visible:
            run_id = str(saved["id"])
            run = current.get(run_id, saved)
            status = str(run.get("status", "queued"))
            style_status = "selected" if run_id == selected_id else status
            label = _button_text(run.get("name") or "未命名任务")
            heading, detail = _run_card_html(run, language=st.session_state.get("ui_language", "zh"))
            with st.container(key=f"task_card_{style_status}_{run_id}"):
                st.html(heading)
                if st.button(UntranslatedText(f"**{label}**　→"),
                             key=f"task-card:{workspace_id}:{run_id}", use_container_width=True,
                             on_click=_select_run, args=(selection_key, run_id)):
                    context = get_script_run_ctx()
                    if context is not None and context.fragment_ids_this_run:
                        st.rerun()
                st.html(detail)


def render_task_management(application: WorkflowApplication, workspace_id: str,
                           begin: Callable[[list[str]], None],
                           on_new_workflow: Callable[[], None], *, navigate=None, draft_application=None,
                           backend_application=None, human_application=None) -> str | None:
    """Render the data-workflow task view and return the selected run ID.

    ``begin`` starts or resumes a persisted workflow, while
    ``on_new_workflow`` navigates to workflow creation. The selected run is
    delegated to ``render_run``, which keeps stop, resume, download and
    artifact-preview operations attached to the real run.
    """
    if st.session_state.pop("workflow-scroll-top", False):
        # Streamlit keeps the workbench's long-form scroll position across a
        # rerun.  On a fresh handoff, start at this page's header and summary.
        # This script is static and never interpolates workspace/user data.
        st.html("<script>document.querySelector('[data-testid=\"stMain\"]')"
                ".scrollTo({top:0,left:0,behavior:'instant'});</script>",
                unsafe_allow_javascript=True)
    runs = catalog_runs(application)
    if not runs:
        with st.container(key="task-center-empty"):
            left, right = st.columns([1.25, 1], gap="large")
            with left:
                st.html('<div class="df-task-empty"><span class="df-task-empty-icon">◈</span>'
                        '<h3>本机暂无自动工作流</h3>'
                        '<p>添加文档、Agent 上下文或开放需求后，这里会显示实际运行节点、质量结果与日志。</p></div>')
                if not navigate:
                    st.button("新建数据工作流", type="primary", on_click=on_new_workflow,
                              key=f"task-center-create:{workspace_id}", use_container_width=True)
            with right:
                st.html('<div class="df-task-list-head"><strong>任务过程</strong><small>开始后逐步点亮</small></div>'
                        '<div class="df-task-empty-steps">'
                        '<div><b>01</b><span><strong>接入来源</strong><small>文档、对话记录或开放需求</small></span></div>'
                        '<div><b>02</b><span><strong>解析清洗</strong><small>读取、切块与来源追踪</small></span></div>'
                        '<div><b>03</b><span><strong>生成质检</strong><small>按 CPT、SFT、DPO 等目标运行</small></span></div>'
                        '<div><b>04</b><span><strong>质检与候选打包</strong><small>导出可校验候选包；人工审核另行发布</small></span></div>'
                        '</div>')
        return None
    ws = workspace_id
    # Like the monitor, keep live runs above dated history, including newer recovery attempts.
    runs.sort(key=lambda r: status_key(r) != "active")
    locate = st.session_state.pop(f"task-center-locate:{ws}", None)
    scoped, group, batch, monitor, status_filter, focus = _task_toolbar(application, ws, runs, locate)
    selection_key = f"task-center-run:{ws}"
    batch_key = f"task-center-batch:{ws}"
    language = st.session_state.get("ui_language", "zh")
    with st.container(key="task-center-body"):
        if focus:
            left, right = st.popover("筛选批次"), st.container()
        else:
            left, right = st.columns([1, 2.75], gap="medium")
        with left:
            list_panel = st.container(key=f"task-center-list-{ws}")
        with list_panel:
            matches = _batch_matches(ws, scoped, status_filter, language)
            visible, page, page_count = _batch_page(ws, matches, group, status_filter, locate)
            selected_id = st.session_state[selection_key]
        choices = {r["id"]: r for r in matches}

        def batch_title(identifier):
            row = choices[identifier]
            time = format_task_time(row.get("created_at"), include_zone=False, seconds=True)
            label = translate(status_label(row), language)
            name = row.get("name") if not group else ""
            if group and row.get("parent_run_id"):
                name = row.get("name") or translate("恢复批次", language)
            return UntranslatedText(" · ".join(str(part) for part in (name, time, label, "#" + identifier[:8]) if part))

        st.session_state[batch_key] = selected_id
        batch.selectbox(translate("选择批次", language), list(choices), key=batch_key,
                        format_func=batch_title, on_change=_select_batch, args=(ws,), disabled=not matches)
        if navigate:
            monitor.button("实时监看", icon=":material/monitoring:", type="primary", width="stretch",
                           key=f"task-watch:{ws}", disabled=not selected_id,
                           on_click=_watch_batch, args=(navigate, ws, selected_id))
        if st.query_params.get("watch") and st.query_params["watch"] != selected_id:
            st.query_params.pop("watch", None)
            st.session_state.pop("opened-conversation", None)
        with list_panel:
            if visible:
                st.html('<div class="df-task-list-head"><strong>运行批次</strong>'
                        f'<small>{page * PAGE_SIZE + 1}–{page * PAGE_SIZE + len(visible)} / {len(matches)}</small></div>')
                _render_task_cards(application, ws, visible)
            if page_count > 1:
                _pagination(ws, page, page_count)
        if not matches:
            with right:
                st.html('<div class="df-task-no-match">没有符合当前筛选条件的任务。调整状态或搜索词后再查看。</div>')
            return None
        with right:
            selected_run = choices[selected_id]
            if ("agent" in selected_run.get("targets", []) and
                    has_deliverable_results(selected_run)):
                review_key = f"task-center-agent-review:{workspace_id}:{selected_id}"
                if st.toggle("审查本任务 Agent 轨迹", key=review_key,
                             help="直接在当前任务核对工具过程与重放证据，处理正样本并查看失败轨迹。"):
                    from lib.presentation.streamlit.agent_review_page import render_agent_review

                    render_agent_review(application.review, selected_id, workspace_id=workspace_id)
            if selected_run.get("recipe_readable", True):
                render_run(application, selected_id, begin, embedded=True,
                           **({"human_application": human_application} if human_application is not None else {}),
                           **({"backend_application": backend_application} if backend_application is not None else {}),
                           **({"draft_application": draft_application} if draft_application is not None else {}))
            else:
                st.warning("历史任务仍已保留，暂时无法读取完整运行记录。请检查任务文件。")
    return selected_id


def _task_toolbar(application, ws, runs, locate):
    group_key = f"task-center-group:{ws}"
    selection_key = f"task-center-run:{ws}"
    language = st.session_state.get("ui_language", "zh")
    groups = _group_runs(runs)
    linked = next((r for r in runs if r["id"] == locate), None)
    if linked:
        st.session_state[group_key] = group_name(linked)
        st.session_state.pop(f"task-center-reason:{ws}", None)
        st.session_state[f"task-center-filter:{ws}"] = "全部"
        st.session_state[f"task-center-search:{ws}"] = ""
    elif locate:
        st.warning("未找到指定批次，请重新选择任务。")
    elif group_key not in st.session_state and not st.session_state.get(selection_key):
        # On first visit, make a live job and its recovery batches immediately visible.
        # An old run selection by itself never narrows the user's task list.
        if runs[0].get("status") == "running" and len(groups[group_name(runs[0])]) > 1:
            st.session_state[group_key] = group_name(runs[0])
    if st.session_state.get(group_key) and st.session_state[group_key] not in groups:
        st.session_state[group_key] = ""

    def task_title(name):
        if not name:
            return f'{translate("全部任务", language)} · {len(groups):,}'
        count = len(groups[name])
        unit = ("batch" if count == 1 else "batches") if language == "en" else "批"
        return UntranslatedText(f"{name} · {count} {unit}")

    with st.container(key="task-center-toolbar"):
        task, batch, monitor = st.columns([4.1, 4.4, 1.5], gap="small", vertical_alignment="bottom")
        group = task.selectbox(translate("选择任务", language), ["", *groups],
                               key=group_key, format_func=task_title, on_change=_select_group, args=(ws,))
        scoped = groups.get(group, runs)
        filters, expand = st.columns([8.5, 1.5], gap="small", vertical_alignment="center")
        with filters:
            status_filter = _status_bar(application, ws, group)
        focus = expand.toggle("放大详情", key=f"task-center-focus:{ws}",
                              help="收起左侧批次列表，仍可在上方切换任务和批次。")

    return scoped, group, batch, monitor, status_filter, focus


def _batch_matches(ws, scoped, status_filter, language):
    reason_key = f"task-center-reason:{ws}"
    matches = _filtered_runs(scoped, status_filter, "")
    if status_filter == "待处理":
        reasons = Counter(r.get("attention_kind") for r in matches)
        kinds = ["", *(kind for kind in ATTENTION_LABELS if reasons[kind])]
        if st.session_state.get(reason_key) not in kinds:
            st.session_state[reason_key] = ""
        kind = st.selectbox("待处理原因", kinds, key=reason_key, label_visibility="collapsed",
            format_func=lambda k: (f"{translate(ATTENTION_LABELS[k], language)} · {reasons[k]}"
                                   if k else translate("全部待处理原因", language)))
        if kind:
            matches = [r for r in matches if r.get("attention_kind") == kind]
    search = st.text_input("搜索任务", placeholder="任务名称、来源文件、日期或 ID",
                           key=f"task-center-search:{ws}", label_visibility="collapsed")
    if search:
        matches = _filtered_runs(matches, "全部", search)
    return matches


def _batch_page(ws, matches, group, status_filter, locate):
    """Locate even old batches beyond the first page without rendering the full history."""
    selection_key = f"task-center-run:{ws}"
    search = st.session_state.get(f"task-center-search:{ws}", "")
    reason_key = f"task-center-reason:{ws}"
    page_key = f"task-center-page:{ws}"
    signature = (group, status_filter, search, st.session_state.get(reason_key))
    page = st.session_state.get(page_key, 0)
    if st.session_state.get(page_key + ":filter") != signature:
        page = 0
    st.session_state[page_key + ":filter"] = signature
    from_dropdown = st.session_state.pop(f"task-center-locate-batch:{ws}", None)
    chosen = locate or from_dropdown
    if not chosen and not st.session_state.get(selection_key) and matches:
        chosen = _preferred_run(matches)["id"]
    if chosen:
        page = next((i // PAGE_SIZE for i, r in enumerate(matches) if r["id"] == chosen), 0)
    page_count = max(1, (len(matches) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = min(max(0, page), page_count - 1)
    st.session_state[page_key] = page
    visible = matches[page * PAGE_SIZE:(page + 1) * PAGE_SIZE]
    selected_id = chosen or st.session_state.get(selection_key)
    if not any(r["id"] == selected_id for r in visible):
        selected_id = visible[0]["id"] if visible else None
    st.session_state[selection_key] = selected_id
    return visible, page, page_count


def _pagination(ws, page, page_count):
    page_key = f"task-center-page:{ws}"
    jump_key = page_key + ":jump"
    st.session_state[jump_key] = page + 1
    st.number_input("跳转页码", min_value=1, max_value=page_count, step=1,
                    key=jump_key, on_change=_jump_to_page, args=(page_key, jump_key))
    previous, following = st.columns(2)
    previous.button("上一页任务", disabled=page == 0, key=page_key + ":previous",
                    on_click=_change_page, args=(page_key, page - 1), width="stretch")
    following.button("下一页任务", disabled=page == page_count - 1, key=page_key + ":next",
                     on_click=_change_page, args=(page_key, page + 1), width="stretch")
    st.caption(f"{page + 1} / {page_count}")
