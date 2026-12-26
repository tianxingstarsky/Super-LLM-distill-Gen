"""Choose task names and publication dates, then narrow the set by actual row provenance."""
from __future__ import annotations

from collections import Counter
import re

import streamlit as st

from .i18n import UntranslatedText
from .selection_labels import unique_choice_labels
from .shared import format_task_time
from .training_packages import render_training_packages


def _stamp(run):
    # Tasks are published when submitted. Later retries and exports must not move the task.
    return format_task_time(run.get("created_at") or run["training_summary"].get("published_at"),
                            include_zone=False, seconds=True)


def _name(run, en):
    return str(run.get("name") or "").strip() or ("Untitled task" if en else "未命名任务")


def _date_span(rows):
    dates = [_stamp(r)[:10] for r in rows]
    first, last = min(dates), max(dates)
    return first if first == last else f"{first} ~ {last}"


def _filename_prefix(rows, en):
    names = {_name(r, en) for r in rows}
    label = next(iter(names)) if len(names) == 1 else f"{len(names)}-tasks"
    safe = re.sub(r'[^\w. -]+', '_', label).strip('. ')[:40]
    span = re.sub(r'[^0-9~-]', '', _date_span(rows))
    return f"{span}_{safe}_"


def _choose(widget, label, options, key, placeholder):
    # A parent filter can invalidate a previously selected batch/source.
    options = unique_choice_labels(options)
    saved = st.session_state.get(key, [])
    if any(value not in options for value in saved):
        st.session_state[key] = [value for value in saved if value in options]
        st.caption("Unavailable selections were cleared." if st.session_state.get("ui_language") == "en"
                   else "已清除不在当前范围内的选项。")
    return widget.multiselect(label, list(options), key=key, placeholder=placeholder,
                              format_func=lambda key: UntranslatedText(options[key]))


def _source_filter(application, rows, key, en):
    with st.spinner("Matching sources…" if en else "正在核对每条记录的来源…"):
        inventory = application.training_sources([r["id"] for r in rows])
    names = {}
    counts = Counter()
    for sources in inventory.values():
        for source in sources:
            name = source["name"]
            if en:
                name = {"未标注来源": "Unattributed", "开放需求": "Open brief"}.get(name, name)
            names[source["key"]] = name
            counts[source["key"]] += sum(source["counts"].values())
    repeated = Counter(names.values())
    labels = {}
    for identity, count in counts.most_common():
        name = names[identity]
        suffix = f" · {identity[:8]}" if repeated[name] > 1 else ""
        labels[identity] = f"{name}{suffix} · {count:,}"
    selected = _choose(st, "Data sources" if en else "数据来源", labels, key,
                       f"All {len(labels)} sources" if en else f"全部 {len(labels)} 个来源，可多选")
    return selected, {rid: [s for s in sources if not selected or s["key"] in selected]
                      for rid, sources in inventory.items()}


def render_collection(application, releases, selection_key, view, en):
    """Keep the expensive source ledger join out of the default all-releases path."""
    key = "training-scope:" + st.session_state["ws"]
    # Restore the group after inspecting a run or converting a detached ZIP.
    previous = st.session_state.get(key, {})
    for field, value in previous.items():
        if field == ":dates":
            continue
        if key + field not in st.session_state:
            st.session_state[key + field] = value
    title, single, convert = st.columns([3, 1, 1.1], vertical_alignment="center")
    title.markdown("**Combine releases**" if en else "**按任务合并导出**")
    convert.button("Repack a ZIP" if en else "从已有母包转换", icon=":material/folder_open:",
                   width="stretch", on_click=st.session_state.update, args=({view: True},))
    with st.container(border=True):
        names = {}
        for row in releases:
            names.setdefault(_name(row, en), []).append(row)
        choices = {name: f"{name} · {_date_span(group)} · {len(group)} " + ("runs" if en else "次运行")
                   for name, group in names.items()}
        task, calendar = st.columns([1.6, 1])
        selected = _choose(task, "Task name" if en else "任务名称", choices, key + ":names",
                           f"All {len(names)} names" if en else f"全部 {len(names)} 个任务名称，可多选")
        dates = calendar.date_input("Task submission date (UTC+8)" if en else "任务发布时间（北京时间）",
                                    value=previous.get(":dates", ()), key=key + ":dates", format="YYYY-MM-DD",
                                    help="Pick a single day or an inclusive range." if en else
                                         "不选即全部。选一天或起止日期，含首尾两天。按提交任务的时间归类，重试不会改变日期。")
        rows = [r for r in releases if not selected or _name(r, en) in selected]
        if dates:
            rows = [r for r in rows if dates[0].isoformat() <= _stamp(r)[:10] <= dates[-1].isoformat()]
        focus = next((r["id"] for r in rows if r["id"] in st.session_state.get(key + ":runs", [])),
                     (rows or releases)[0]["id"])
        single.button("Single run" if en else "查看单次归档", icon=":material/history:", width="stretch",
                      on_click=st.session_state.update, args=({selection_key: focus},))
        if not rows:
            st.info("No matching releases." if en else "所选时间内没有这些任务的入库记录。")
            return
        batch, provenance = st.columns([1.6, 1], vertical_alignment="bottom")
        batches = {r["id"]: f"{_stamp(r)} · {_name(r, en)} · {r['id'][:8]}" for r in rows}
        subset = _choose(batch, "Runs" if en else "发布批次", batches, key + ":runs",
                         f"All {len(rows)} runs" if en else f"全部 {len(rows)} 次运行，按时间或编号筛选")
        if subset:
            rows = [r for r in rows if r["id"] in subset]
        filter_sources = provenance.toggle("Filter individual sources" if en else "按数据来源细分",
                                           key=key + ":filter", value=False,
                                           help="Match each admitted row to its source." if en else
                                                "核对入库记录和来源台账。只导出选中的来源，未能对应的记录单列。")
        source_keys = None
        inventory = None
        if filter_sources:
            try:
                source_keys, inventory = _source_filter(application, rows, key + ":sources", en)
            except (OSError, ValueError, TypeError, KeyError):
                st.error("Could not verify source counts. Refresh the page." if en else "无法核对来源，请刷新后重试。")
                return
            rows = [r for r in rows if inventory[r["id"]]]
        totals = Counter()
        detail = []
        for row in rows:
            sources = inventory[row["id"]] if inventory is not None else [
                {"counts": row["training_summary"]["counts"]}]
            for source in sources:
                counts = source["counts"]
                totals.update(counts)
                detail.append({("Task" if en else "任务名称"): _name(row, en),
                               ("Submitted (UTC+8)" if en else "发布时间"): _stamp(row),
                               **({("Source" if en else "数据来源"): source["name"]} if inventory is not None else {}),
                               ("Records" if en else "入库条数"): sum(counts.values()),
                               ("Type" if en else "类型"): " · ".join(f"{k.upper()} {v}" for k, v in counts.items() if v),
                               ("Run" if en else "运行编号"): row["id"][:8]})
        n_names = len({_name(r, en) for r in rows})
        total = sum(totals.values())
        if not total:
            st.info("No matching records." if en else "当前范围内没有匹配的入库记录。")
            return
        summary = (f"{n_names} names · {len(rows)} runs · **{total:,} records**" if en else
                   f"{n_names} 个任务名称　·　{len(rows)} 次运行　·　**{total:,} 条入库记录**")
        st.markdown(summary + "　　" + "　".join(f"{k.upper()} {v:,}" for k, v in totals.most_common() if v))
        with st.expander("Included runs and counts" if en else "查看合并明细"):
            st.dataframe(detail, hide_index=True, width="stretch")
        if any((r.get("production") or {}).get("partial_export") for r in rows):
            st.caption("Partial releases include committed batches only." if en else "含部分交付任务，仅计入已提交的批次。")
    st.session_state[key] = {":names": selected, ":dates": dates, ":runs": subset, ":filter": filter_sources,
                             ":sources": source_keys or []}
    versions = {r["id"]: r["training_summary"]["version"] for r in rows}
    render_training_packages(application, filename_prefix=_filename_prefix(rows, en),
                             selection={"run_ids": list(versions), "source_keys": source_keys or None,
                                        "expected_versions": versions})
