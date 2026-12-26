"""Choose the destination and compatible outputs for a new, independent run."""
from __future__ import annotations

from collections import Counter

import streamlit as st

from lib.domain.human_augmentation import HUMAN_QA_TARGETS
from lib.presentation.streamlit.i18n import UntranslatedText


def task_groups(runs):
    """Use the same stripped, case-sensitive name as the package selector."""
    return Counter(row["name"].strip() for row in runs
                   if isinstance(row.get("name"), str) and 0 < len(row["name"].strip()) <= 100)


def _select_task(workspace, save):
    choice = st.session_state[f"launch-task:{workspace}"]
    name = f"workflow-name:{workspace}"
    if choice and f"launch-new-name:{workspace}" not in st.session_state:
        st.session_state[f"launch-new-name:{workspace}"] = st.session_state.get(name, "")
    st.session_state[name] = choice or st.session_state.pop(f"launch-new-name:{workspace}", "")
    save(workspace, name)


def render_task(workspace, application, *, render_name, save):
    en = st.session_state.get("ui_language") == "en"
    default = "Automatic data generation" if en else "自动数据生成"
    draft = st.session_state.get(f"workflow-form-draft:{workspace}", {})
    name_key = f"workflow-name:{workspace}"
    try:
        runs = application.task_runs()
        groups = task_groups(runs)
    except (OSError, ValueError):
        groups = {}
        st.warning("History unavailable. Enter a task name." if en else "暂时读不到历史任务，可直接填写任务名。")
    current = st.session_state.get(name_key, draft.get(name_key, "")).strip()
    picker = f"launch-task:{workspace}"
    if picker not in st.session_state or st.session_state[picker] not in ("", *groups):
        st.session_state[picker] = current if current in groups else ""
    elif st.session_state[picker] and st.session_state[picker] != current:
        st.session_state[picker] = ""
    new = "New task" if en else "新增任务"
    selector, title = st.columns([1.5, 1] if st.session_state[picker] else [1, 1.4],
                                 gap="medium", vertical_alignment="bottom")
    selected = selector.selectbox("Task" if en else "任务", ["", *groups], key=picker,
                            format_func=lambda item: UntranslatedText(item or new),
                            on_change=_select_task, args=(workspace, save),
                            help="Select a task to add a batch with the current sources and settings."
                            if en else "选择已有任务即可追加批次，使用本次资料和设置，不覆盖旧批次。")
    if selected:
        retries = sum(1 for run in runs if run.get("is_review_recovery")
                      and str(run.get("name", "")).strip() == selected)
        count = groups[selected] - retries
        extra = (f" · {retries} review retries" if en else f" · {retries} 次评审续跑") if retries else ""
        title.caption(f"{count} previous batches{extra}. Add a batch and merge admitted samples." if en
                      else f"已有 {count} 个批次{extra}。本次追加新批次，入库后可合并打包。")
        return selected
    with title:
        name = render_name(default if default not in groups else "", workspace).strip()
    if name in groups:
        st.caption("This name already exists. Results will be grouped." if en
                   else "已有同名任务，本批次会归入该任务。")
    return name


def available_targets(targets, source, creation):
    if creation == "人工问答增强":
        return [key for key in targets if key in HUMAN_QA_TARGETS]
    return [key for key in targets if key != "agent" or source == "Agent 上下文"]


def repair_route_settings(workspace: str, *, only_real: bool = False) -> dict:
    """A deliberate opt-in. Do not replace author prompts, sources or models."""
    updates = {
        f"workflow-generation-answer-mode:{workspace}:sft": "native_joint",
        f"workflow-generation-enabled:{workspace}:sft": True,
        f"workflow-review-repair-mode:{workspace}": "auto",
        f"workflow-review-repair-guided:{workspace}": True,
        f"workflow-preference-reuse-failures:{workspace}": True,
        f"workflow-trim-enabled:{workspace}": False,
    }
    if only_real:
        updates[f"workflow-preference-reviewed-only:{workspace}"] = True
    return updates
