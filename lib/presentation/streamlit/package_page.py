"""Verified workflow artifacts, readable previews, and ZIP delivery."""
from __future__ import annotations

import html
import json
from typing import Any

import streamlit as st

from lib.contexts.datasets.api import DatasetApplication
from lib.contexts.workflows.contracts import valid_visual_reference
from lib.domain.workflow_delivery import has_deliverable_results, delivery_manifest_matches
from lib.domain.workflow_targets import TARGETS
from lib.domain.dataset_assets import DIRECT_DOWNLOAD_LIMIT_BYTES
from lib.presentation.file_sizes import format_file_size as _size
from lib.presentation.streamlit.sample_preview import render_sample_preview
from lib.presentation.streamlit.workflow_images import render_published_images
from lib.presentation.streamlit.package_style import PACKAGE_STYLE
from lib.presentation.streamlit.training_packages import render_training_packages
from lib.presentation.streamlit.package_selection import render_collection
from lib.presentation.streamlit.shared import format_task_time, page_header
from lib.presentation.streamlit.selection_labels import unique_choice_labels
from lib.presentation.streamlit.i18n import UntranslatedText
from lib.presentation.streamlit.workflow_package_review_report import package_review_report_html
from lib.presentation.streamlit.review_navigation import (
    REVIEW_MODES as _REVIEW_MODES, review_choices as _review_choices,
    open_verified_review as _go_to_review, return_to_task,
)


_STATUS = {
    "completed": ("已完成", "complete"),
    "needs_attention": ("需检查", "attention"),
    "running": ("处理中", "running"),
    "failed": ("失败", "failed"),
    "queued": ("排队中", "running"),
    "cancelled": ("已停止", "muted"),
}

_BUNDLE_PHASES = {"queued": "等待后台进程", "source": "来源校验", "archive": "压缩数据包",
                  "verify": "归档完整性校验", "recheck": "再次核对来源", "publish": "保存完整数据包"}


@st.fragment(run_every=2)
def _poll_bundle(application, run_id):
    job = application.bundle_job(run_id)
    if not job or job["status"] not in {"queued", "running"}:
        st.rerun()
    progress, actions = st.columns([1.88, 1], gap="large")
    with progress, st.container(border=True):
        st.html(_heading("▣", "后台打包进度", "可离开页面，返回后继续查看进度。"))
        phase = _BUNDLE_PHASES.get(job.get("phase"), "等待后台进程")
        st.info(phase)
        if job.get("total"):
            st.progress(min(job["done"] / job["total"], 1),
                        text=f"{_size(job['done'])} / {_size(job['total'])}")
        st.caption("进度来自实际写入或校验的字节数；每个阶段独立统计。")
    with actions, st.container(border=True):
        st.html(_heading("◈", "操作", "数据包完整写入并校验后才会显示下载入口。"))
        if st.button("停止打包", disabled=job.get("cancel_requested", False),
                     key=f"stop-package:{run_id}", width="stretch"):
            application.cancel_bundle(run_id)
            st.rerun(scope="fragment")
        if job.get("cancel_requested"):
            st.caption("正在停止，当前校验或文件处理完成后生效。")


def _safe(value: Any) -> str:
    return html.escape(str(value), quote=True)


def _stamp(value: Any) -> str:
    return format_task_time(value, include_zone=False, seconds=True) or "—"


def _heading(icon: str, title: str, subtitle: str = "") -> str:
    return (
        '<div class="df-pack-heading"><span class="df-pack-heading-icon" aria-hidden="true">'
        + _safe(icon) + '</span><span><strong>' + _safe(title) + '</strong>'
        + ("<small>" + _safe(subtitle) + "</small>" if subtitle else "") + "</span></div>"
    )


def _badge(status: str) -> str:
    label, kind = _STATUS.get(status, (str(status), "muted"))
    return f'<span class="df-pack-badge" data-status="{kind}">{_safe(label)}</span>'


def _file_description(name: str) -> str:
    if name == "manifest.json":
        return "来源、样本数量和 SHA-256 清单"
    if name == "quality.json":
        return "逐目标质量汇总与隔离原因"
    if name.endswith(".records.json"):
        return "逐条处理状态和来源证据"
    if name == "agent.negative.jsonl":
        return "隔离的 Agent 失败轨迹"
    if name.startswith("trl_"):
        return "TRL 兼容格式辅助文件"
    if name.endswith(".jsonl"):
        return "通过检查的训练样本"
    return "工作流产物"


def _file_preview(files: list[dict]) -> str:
    rows = []
    image_count = image_bytes = 0
    for row in files:
        name = str(row.get("name", "未知文件"))
        if valid_visual_reference(name):
            image_count += 1
            image_bytes += int(row.get("bytes", 0))
            continue
        suffix = name.rsplit(".", 1)[-1].upper() if "." in name else "FILE"
        digest = str(row.get("sha256", ""))
        rows.append(
            '<div class="df-pack-file-row">'
            '<span class="df-pack-filename"><b>' + _safe(suffix[:4]) + '</b><strong data-user-content title="'
            + _safe(name) + '">' + _safe(name) + '</strong></span>'
            '<span>' + _safe(_file_description(name)) + '</span>'
            '<span>' + _safe(_size(int(row.get("bytes", 0)))) + '</span>'
            '<code title="' + _safe(digest) + '">' + _safe(digest[:12] + "…" if digest else "—") + '</code></div>'
        )
    if image_count:
        rows.append(
            '<div class="df-pack-file-row"><span class="df-pack-filename"><b>IMG</b>'
            f'<strong>images/ × {image_count:,}</strong></span><span>问答配图</span>'
            f'<span>{_safe(_size(image_bytes))}</span><code>manifest.json</code></div>'
        )
    rows.append(
        '<div class="df-pack-file-row"><span class="df-pack-filename"><b>JSON</b>'
        '<strong>manifest.json</strong></span><span>来源、样本数量和 SHA-256 清单</span>'
        '<span>随 ZIP 导出</span><code>清单自身不哈希</code></div>'
    )
    return (
        '<div class="df-pack-files"><div class="df-pack-file-head">'
        '<span>文件名</span><span>真实内容</span><span>大小</span><span>SHA-256</span></div>'
        + "".join(rows) + "</div>"
    )


def _go_to_workflow() -> None:
    st.session_state["nav"] = "自动工作流"


def _go_to_task_manager() -> None:
    st.session_state["nav"] = "任务管理"


def _render_empty(runs: list[dict], *, has_releases: bool = False) -> None:
    # Keep persisted releases prominent; decorate only the otherwise empty page.
    surface = st.container() if has_releases else st.container(key="package-empty-delivery")
    with surface:
        notice, actions = st.columns([2.1, 1.4], gap="small", vertical_alignment="center")
        with notice:
            if has_releases:
                st.info("暂无新的工作流训练包")
            else:
                st.html(
                    '<div class="df-pack-empty"><span aria-hidden="true">⇩</span><div>'
                    '<strong>暂无新的工作流训练包</strong>'
                    '<p>有结果时核对文件、质量与来源，再生成可校验的数据包；打包中可查看进度。</p>'
                    '</div></div>'
                )
        with actions:
            workflow, history = st.columns(2, gap="small") if runs else (st.container(), None)
            with workflow:
                st.button("前往自动工作流", type="primary", on_click=_go_to_workflow,
                          key="package-empty-workflow", width="stretch")
            if history is not None:
                with history:
                    st.button("前往工作管理", on_click=_go_to_task_manager,
                              key="package-empty-history", width="stretch")


def _render_releases(application: DatasetApplication, releases: list[dict]) -> None:
    if not releases:
        return
    verified = sum(bool(row["verified"]) for row in releases)
    with st.container(border=True, key="package-releases-panel"):
        st.html(_heading("◈", "已有本地发布版本",
                         f"本机找到 {len(releases)} 个版本目录 · {verified} 个版本通过文件校验"))
        labels = {row["id"]: row for row in releases}
        english = st.session_state.get("ui_language") == "en"
        choice_labels = unique_choice_labels({key:
            (("Human reviewed · " if english else "人工审核 · ") if row["kind"] == "review"
             else ("Previous export · " if english else "历史导出 · "))
            + row["name"] + ("" if row["verified"] else " · Needs checking" if english else " · 需检查")
            for key, row in labels.items()})
        release_id = st.selectbox(
            "选择本地发布版本", list(labels), key=f"package-release:{st.session_state['ws']}",
            format_func=lambda key: UntranslatedText(choice_labels[key]),
        )
        release = labels[release_id]
        kind = "人工审核发布" if release["kind"] == "review" else "历史导出发布"
        target = str(release.get("target") or "—").upper()
        st.html(
            '<div class="df-pack-release-title" data-verified="'
            + str(release["verified"]).lower() + '"><span>'
            + ("✓" if release["verified"] else "!") + '</span><div><small>'
            + _safe(kind) + ' · ' + _safe(target) + '</small><strong>'
            + '<span data-user-content>' + _safe(release["name"]) + '</span></strong><small>创建于 '
            + _safe(_stamp(release.get("created_at"))) + '</small></div></div>'
        )
        selected_file = None
        if not release["verified"]:
            st.warning("此版本的文件暂不可下载：" + str(release.get("error", "校验未通过")))
        else:
            files = release["files"]
            if files:
                with st.container(key=f"package-release-action:{release_id}"):
                    picker, download = st.columns([2.5, 1], gap="small", vertical_alignment="bottom")
                    with picker:
                        selected = st.selectbox(
                            "选择要打开或下载的文件", [file["name"] for file in files],
                            key=f"package-release-file:{st.session_state['ws']}:{release_id}",
                        )
                    selected_file = next(file for file in files if file["name"] == selected)
                    with download:
                        if selected_file["bytes"] <= DIRECT_DOWNLOAD_LIMIT_BYTES:
                            st.download_button("校验并下载文件",
                                               lambda rid=release_id, name=selected: application.release_file(rid, name),
                                               file_name=selected,
                                               mime="application/json" if selected.endswith(".json")
                                               else "application/x-ndjson", key=f"package-release-download:{release_id}:{selected}",
                                               on_click="ignore", width="stretch", type="primary",
                                               icon=":material/download:")
                        else:
                            st.caption(_size(selected_file["bytes"]))
                if selected_file["bytes"] > DIRECT_DOWNLOAD_LIMIT_BYTES:
                    st.info("文件超过 50 MiB；为避免浏览器一次载入整个训练文件，请从下方本地路径读取。")
                st.caption("manifest.json 记录训练文件的 SHA-256，可与下载文件独立核对。")
            st.html('<div class="df-pack-release-files">' + ''.join(
                '<div data-selected="'
                + str(selected_file is not None and file["name"] == selected_file["name"]).lower()
                + '"><strong data-user-content title="' + _safe(file["name"]) + '">'
                + _safe(file["name"]) + '</strong><span>' + _safe(_size(file["bytes"]))
                + '</span><code title="' + _safe(file["sha256"]) + '">'
                + _safe(file["sha256"][:12] + "…" if file["sha256"] else "清单文件")
                + '</code></div>' for file in files
            ) + '</div>')
        unverified = release.get("unverified_files", [])
        if unverified:
            st.caption("以下历史文件未列入原始 SHA-256 清单，因此未提供已校验下载：")
        with st.expander("本地位置与校验详情",
                         expanded=not release["verified"] or bool(
                             selected_file and selected_file["bytes"] > DIRECT_DOWNLOAD_LIMIT_BYTES)):
            if selected_file is not None:
                st.caption("本地文件路径（可在文件管理器中打开）")
                st.code(selected_file["path"], language=None)
            st.caption("本地版本目录（复制后可在文件管理器中打开）")
            st.code(release["path"], language=None)
            if unverified:
                st.caption("未校验的历史文件")
                for file in unverified:
                    st.code(file["path"], language=None)


def _render_summary(run: dict, state: dict, manifest: dict, quality: dict) -> None:
    counts = manifest.get("counts", {})
    eligible = sum(int(value) for value in counts.values())
    reports = quality.get("targets", {})
    candidates = sum(int(value.get("total", 0)) for value in reports.values())
    rate = round(100 * eligible / candidates) if candidates >= eligible and candidates else None
    status = str(run.get("status", "completed"))
    targets = [str(target).upper() for target in state.get("targets", [])]
    target_chips = "".join('<b>' + _safe(target) + '</b>' for target in targets) or '<span>—</span>'
    partial = status in {"failed", "cancelled"}
    has_attention = status == "needs_attention" or partial
    st.html(
        '<div class="df-pack-run-title"><span class="df-pack-success" data-attention="'
        + str(has_attention).lower() + '">' + ("!" if has_attention else "✓") + '</span><span>'
        '<span class="df-pack-eyebrow">' + ("已校验 · 部分交付" if partial else
            "已校验 · 质量需检查" if has_attention else "已完成 · 产物校验通过") + '</span><strong>'
        + '<span data-user-content>' + _safe(run.get("name", "未命名任务")) + '</span></strong><small>任务 ID：' + _safe(run.get("id", ""))
        + '　·　更新于 ' + _safe(_stamp(state.get("updated_at"))) + '</small></span>'
        + _badge(status) + '</div>'
    )
    st.html(
        '<div class="df-pack-metrics">'
        '<div><span>训练目标</span><div class="df-pack-target-chips">' + target_chips + '</div></div>'
        '<div><span>入库条数</span><strong>' + _safe(f"{eligible:,}") + '</strong><small>按训练格式分别计数</small></div>'
        '<div><span>入库率</span><div class="df-pack-rate"><i style="--pack-rate:'
        + str(rate if rate is not None else 0) + '%"><b>'
        + _safe(f"{rate}%" if rate is not None else "—") + '</b></i></div><small>'
        + _safe(f"{eligible:,} / {candidates:,} 候选" if candidates else "无候选记录") + '</small></div>'
        '<div><span>更新时间</span><strong class="df-pack-date">'
        + _safe(_stamp(state.get("updated_at"))) + '</strong><small>当前任务</small></div>'
        '</div>'
    )


def _render_quality(quality: dict, manifest: dict) -> None:
    reports = quality.get("targets", {})
    counts = manifest.get("counts", {})
    st.html(_heading("◉", "质量与来源", "数量来自已验证清单；原因来自本次工作流质量记录"))
    rows = []
    for target, eligible in counts.items():
        summary = reports.get(target, {})
        total = int(summary.get("total", eligible))
        reasons = summary.get("reasons", {})
        reason_labels = {"package_ai_review_rejected": "AI 打包评审未通过",
                         "visual_training_target_unsupported": "此训练格式不支持配图，请使用 SFT 或多轮问答",
                         "native_answer_missing_after_retry": "模型重试后仍未返回答案，已隔离该样本",
                         "invalid_multiturn_user_action": "用户发言或结束信号结构无效，已隔离该样本",
                         "invalid_multiturn_stop": "结束信号缺少有效理由或混入用户消息，已隔离该样本",
                         "multiturn_stop_before_first_turn": "尚未开始真实对话就请求结束，已隔离该样本",
                         "multiturn_natural_end_insufficient_turns": "对话已自然结束但不足两轮，已隔离且不补凑轮次",
                         "insufficient_completed_turns": "完整对话不足两轮，已隔离该样本",
                         "training_surface_hidden_source_reference": "回答引用了用户看不到的资料",
                         "training_surface_internal_process_reference": "回答泄露了内部生成过程",
                         "review_repair_learner_task_changed": "自动修正改变了用户题面，已拒绝",
                         "duplicate_qa_contract": "问题与可见条件重复",
                         "duplicate_qa_contract_in_batch": "同批问答任务重复",
                         "released_qa_contract_duplicate": "与历史合格问答重复",
                         "opening_rejected_in_dialogue": "多轮复核已否决这份首答",
                         "opening_followup_not_admitted": "多轮对话未入库，首答不单独导出",
                         "directed_sft_quality_failed_after_repair": "修订后问答规则仍未通过",
                         "preference_qa_contract_rejected": "优选回答未遵循问答规则",
                         "cot_qa_contract_rejected": "推理样本未遵循问答规则"}
        reasons_text = "、".join(f"{reason_labels.get(key, key)} ×{value}"
                                for key, value in reasons.items()) if isinstance(reasons, dict) else ""
        rows.append(
            '<div class="df-pack-quality-row"><b>' + _safe(str(target).upper()) + '</b>'
            '<span><strong>' + _safe(eligible) + '</strong> 入库 / ' + _safe(total) + ' 候选</span>'
            '<small>' + _safe(reasons_text or "无隔离原因") + '</small></div>'
        )
    st.html('<div class="df-pack-quality">' + "".join(rows or ['<p>当前清单无训练目标。</p>']) + '</div>')
    sources = manifest.get("sources", [])
    with st.expander(f"查看来源记录（{len(sources)}）"):
        if not sources:
            st.caption("本次任务由开放需求生成，没有上传来源文件。")
        for source in sources:
            if not isinstance(source, dict):
                continue
            name = source.get("name", source.get("file", "来源文件"))
            digest = str(source.get("sha256", ""))
            st.html('<div class="df-pack-source"><strong data-user-content>' + _safe(name) + '</strong>'
                    '<small>SHA-256：' + _safe(digest or "未记录") + '</small></div>')


def _preview_targets(state: dict, inventory: dict) -> list[tuple[str, str]]:
    names = {row["name"] for row in inventory["files"]}
    targets = [(target, f"{target}.jsonl") for target in state.get("targets", [])
               if target in TARGETS and f"{target}.jsonl" in names]
    if "agent.negative.jsonl" in names:
        targets.append(("agent_negative", "agent.negative.jsonl"))
    return targets


def _render_previews(application: DatasetApplication, run_id: str, state: dict, inventory: dict) -> None:
    choices = _preview_targets(state, inventory)
    if not choices:
        return
    st.html(_heading("◫", "真实样本预览", "直接读取已校验的训练 JSONL，展示前两条记录"))
    selection_key = f"package-preview:{run_id}"
    requested = st.session_state.pop(f"package-target:{st.session_state['ws']}:{run_id}", None)
    if requested is not None:
        selected = next((choice for choice in choices if choice[0] == requested), None)
        if selected is not None:
            st.session_state[selection_key] = selected
            if requested in dict(_review_choices(state, inventory["manifest"])):
                st.session_state[f"package-review-target:{run_id}"] = requested
    if st.session_state.get(selection_key) not in choices:
        st.session_state.pop(selection_key, None)
    choice = st.selectbox("预览训练文件", choices, format_func=lambda pair: pair[1],
                          key=selection_key)
    try:
        rows = application.artifact_preview(run_id, choice[0], limit=2)
    except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError) as error:
        st.error(f"样本预览失败：{error}")
        return
    if not rows:
        st.info("该文件没有可预览的合格样本。")
        return
    st.caption(f"{choice[1]} · 展示 {len(rows)} 条，完整记录请下载 ZIP。")
    for index, row in enumerate(rows, start=1):
        st.html('<div class="df-pack-preview-index">样本 ' + str(index) + '</div>')
        render_published_images(st, application, run_id, choice[0], row)
        render_sample_preview(choice[0], row, key=f"package-messages:{run_id}:{choice[0]}:{index}",
                              wrapper_class="df-package-sample")


def _render_trainer_exports(application, run_id, quality: dict, inventory: dict, manifest: dict,
                            package: dict | None) -> None:
    exports = quality.get("trainer_exports", {})
    if not exports:
        return
    en = st.session_state.get("ui_language") == "en"
    st.html(_heading("◇", "TRL 训练器兼容性",
                     "Text helper files in the original workflow archive only." if en else
                     "此处只检查原工作流归档中的文本辅助文件。"))
    names = {row["name"] for row in inventory["files"]}
    for target, export in exports.items():
        if not isinstance(export, dict):
            continue
        summary = export.get("summary", {})
        filename = export.get("file")
        compatible = int(summary.get("compatible", 0))
        total = int(summary.get("total", 0))
        ready = (export.get("status") == "ready" and isinstance(filename, str)
                 and filename in names and manifest.get("trainer_counts", {}).get(target) == compatible)
        reasons = summary.get("reasons", {})
        if not ready and isinstance(reasons, dict) and set(reasons) == {"trl_multimodal_content_unsupported"}:
            st.caption(f"{target.upper()} · " + (
                "For images, select Hugging Face TRL under Export format. The separate ZIP includes originals."
                if en else "图文记录请在「导出格式」选择 Hugging Face TRL，单独生成的训练包包含原图。"))
            continue
        reason_text = "、".join(str(reason) for reason in reasons) if isinstance(reasons, dict) else ""
        st.html(
            '<div class="df-pack-trainer"><b>' + _safe(str(target).upper()) + '</b>'
            '<span class="df-pack-trainer-status" data-ready="' + str(ready).lower() + '">'
            + ("兼容" if ready else "需处理") + '</span>'
            '<span>' + _safe(f"{compatible} / {total} 条") + '</span>'
            '<small>' + _safe(filename if ready else reason_text or "未生成完整辅助文件") + '</small></div>'
        )
        if ready and package is not None:
            size = next(row["bytes"] for row in inventory["files"] if row["name"] == filename)
            if size > DIRECT_DOWNLOAD_LIMIT_BYTES:
                st.caption("文件较大，请从本地数据包中读取，避免浏览器占用大量内存。")
            else:
                st.download_button("下载 " + filename,
                                   lambda name=filename: application.artifact_file(run_id, name), file_name=filename,
                                   mime="application/x-ndjson", key=f"package-trl:{target}:{filename}",
                                   on_click="ignore", width="stretch")
    if package is None:
        st.caption("先生成并校验完整 ZIP，即可单独下载其中的 TRL 文件。")
    st.caption("格式相容不代表模型聊天模板、分词器或训练参数已经验证。")


def _render_format_cards(inventory: dict) -> None:
    """Show only formats actually present in the verified artifact inventory."""
    names = [str(row["name"]) for row in inventory["files"]]
    native = sum(name.endswith(".jsonl") and not name.startswith("trl_") for name in names)
    trainer = sum(name.startswith("trl_") and name.endswith(".jsonl") for name in names)
    images = sum(map(valid_visual_reference, names))
    evidence = len(names) - native - trainer - images + 1  # manifest.json is generated into the ZIP.
    cards = (
        ("ZIP", "完整交付包", "训练文件、配图、质量证据和来源清单" if images else "训练文件、质量证据和来源清单", "归档", "zip"),
        ("{}" , "原生 JSONL", f"{native} 个实际文件", "已包含" if native else "无文件", "jsonl"),
        ("TRL", "训练器辅助格式", f"{trainer} 个实际文件", "已包含" if trainer else "无文件", "trl"),
        ("✓", "质量与来源证据", f"{evidence} 个文件（含清单）", "已包含", "proof"),
    )
    st.html('<div class="df-pack-format-grid">' + "".join(
        '<div class="df-pack-format-card" data-kind="' + kind + '" data-available="'
        + str(kind in {"zip", "proof"} or (kind == "jsonl" and native > 0)
              or (kind == "trl" and trainer > 0)).lower() + '">'
        '<span class="df-pack-format-icon">' + _safe(icon) + '</span>'
        '<span class="df-pack-format-label">' + _safe(label) + '</span>'
        '<strong>' + _safe(title) + '</strong><small>' + _safe(description) + '</small></div>'
        for icon, title, description, label, kind in cards
    ) + '</div>')


def _render_grade_export(application, run_id, quality, manifest):
    grades = {target: counts for target, report in quality.get("targets", {}).items()
              if (counts := report.get("guided_review", {}).get("admitted_by_grade"))}
    unreviewed = {target.upper(): count for target, report in quality.get("targets", {}).items()
                  if (count := report.get("guided_review", {}).get("revised_unreviewed"))}
    en = st.session_state.get("ui_language") == "en"
    if unreviewed:
        totals = " · ".join(f"{target} {count:,}" for target, count in unreviewed.items())
        st.info(f"{totals} · Revised without re-review. Included as ungraded, even when grade B is excluded."
                if en else f"{totals} · 修订后未复审。已计入未分级，导出时排除 B 级仍会保留这些记录。")
    if not grades:
        return
    with st.container(border=True):
        st.html(_heading("≡", "Admission grades" if en else "入库分级",
                         "Grade B retains a correct answer with a local reasoning error." if en else
                         "B 级保留答案正确、推理有局部错误的样本。"))
        ungraded = "Ungraded" if en else "未分级"
        table = ["| " + ("Format" if en else "格式") + f" | S | A | B | {ungraded} |", "|:--|--:|--:|--:|--:|"]
        for target, total in manifest["counts"].items():
            counts = grades.get(target, {})
            cells = [f"{counts.get(g, 0):,}" for g in "SAB"]
            table.append(" | ".join(["", target.upper(), *cells, f"{total - sum(counts.values()):,}", ""]))
        st.markdown("\n".join(table))
        if not any(counts["B"] for counts in grades.values()):
            return
        key = f"filtered-export:{st.session_state['ws']}:{run_id}"
        identity, saved = st.session_state.get(key, (None, None))
        if identity != manifest["sha256"]:
            saved = None
        st.caption("Excludes only B. Ungraded rows and original files are preserved." if en else
                   "仅排除 B 级，保留未分级样本，原文件不变。")
        if any(map(valid_visual_reference, manifest.get("sha256", {}))):
            st.caption("The ZIP includes the images referenced by the retained rows." if en else
                       "ZIP 随附保留样本引用的配图。")
        if not saved and st.button("Export without grade B" if en else "导出不含 B 级的训练包",
                                   key=f"exclude-b:{run_id}", icon=":material/filter_alt:", width="stretch"):
            st.session_state.pop(key, None)
            try:
                with st.spinner("Verifying training files…" if en else "正在核对各格式的训练文件…"):
                    exported = application.export_without_grade_b(run_id)
                st.session_state[key] = (manifest["sha256"], exported)
                st.rerun()
            except (OSError, ValueError, TypeError, KeyError):
                st.error("Could not verify the training files. Check the source package." if en else
                         "训练文件校验失败，请检查原始数据包。")
        if saved:
            retained = sum(saved["counts"].values())
            st.caption((f"{retained:,} rows kept" if en else f"保留 {retained:,} 条") + " · " + _size(saved["bytes"]))
            if saved["bytes"] <= DIRECT_DOWNLOAD_LIMIT_BYTES:
                st.download_button("Download without grade B" if en else "下载不含 B 级的训练包",
                                   lambda: application.download_without_grade_b(run_id, saved["sha256"]),
                                   file_name=f"training-{run_id[:8]}-without-b.zip", mime="application/zip",
                                   key=f"download-exclude-b:{run_id}", on_click="ignore", width="stretch")
            with st.expander("Local ZIP path" if en else "本地压缩包路径",
                             expanded=saved["bytes"] > DIRECT_DOWNLOAD_LIMIT_BYTES):
                st.code(saved["path"], language=None, wrap_lines=True)


def _open_collection(selection_key):
    st.session_state.pop(selection_key, None)
    st.session_state[selection_key + ":collection"] = True


def render_package_page(application: DatasetApplication) -> None:
    st.html(PACKAGE_STYLE)
    en = st.session_state.get("ui_language") == "en"
    page_header("输出打包", "Combine task releases by name, date and source or inspect a single archive." if en else
                "按任务名称、发布时间和来源汇总入库数据，也可查看单次归档。", "DATASET RELEASE　·　完整性校验",
                art_kind="delivery")
    view = f"repack-mode:{st.session_state['ws']}"
    selection_key = f"package-run:{st.session_state['ws']}"
    last_run = f"{view}:last-run"
    if st.session_state.get(view):
        st.button("Back to workflows" if en else "返回工作流产物", icon=":material/arrow_back:",
                  on_click=st.session_state.pop, args=(view, None))
        render_training_packages(application)
        return
    runs = application.task_runs()
    releases = application.list_releases()
    ready = [row for row in runs if has_deliverable_results(row) and row.get("id")]
    if not ready:
        render_training_packages(application)
        _render_releases(application, releases)
        _render_empty(runs, has_releases=bool(releases))
        return

    labels = {row["id"]: row for row in ready}
    releases_with_rows = [r for r in ready if any((r.get("training_summary") or {}).get("counts", {}).values())]
    if releases_with_rows:
        # A lone run needs immediate access to polling, QA, and archive controls.
        if (len(ready) > 1 or st.session_state.get(selection_key + ":collection")) and (
                st.session_state.get(selection_key) not in labels):
            render_collection(application, releases_with_rows, selection_key, view, en)
            return
        st.button("Group by task and source" if en else "按任务合并与来源筛选", icon=":material/filter_alt:",
                  on_click=_open_collection, args=(selection_key,))
    navigation, selection, convert = st.columns([1, 3.6, 1.25], gap="small", vertical_alignment="bottom")
    with convert:
        st.button("Repack a ZIP" if en else "从已有母包转换", icon=":material/folder_open:", width="stretch",
                  on_click=st.session_state.update, args=({view: True},))
    with selection:
        if st.session_state.get(selection_key) not in labels:
            st.session_state.pop(selection_key, None)
        # Streamlit removes the widget on the import screen. Set its actual
        # initial index on return so the displayed label and run ID agree.
        previous = st.session_state.get(last_run)
        choices = list(labels)
        run_id = st.selectbox(
            "选择工作流产物", choices, key=selection_key,
            index=choices.index(previous) if previous in labels and selection_key not in st.session_state else 0,
            format_func=lambda key: UntranslatedText(
                f"{labels[key].get('name', '未命名任务')} · {_stamp(labels[key].get('created_at'))} · {key[:8]}"),
        )
        st.session_state[last_run] = run_id
    with navigation:
        st.button("返回当前任务", key="package-back", on_click=return_to_task, args=(run_id,),
                  kwargs={"destination": "package:" + run_id}, help="返回此任务，保留报告或运行视图。")
    run = labels[run_id]
    package_key = f"verified-package:{run_id}"
    job = application.bundle_job(run_id)
    if job and job["status"] in {"queued", "running"}:
        st.session_state.pop(package_key, None)
        _poll_bundle(application, run_id)
        return
    if job and job["status"] in {"failed", "interrupted"}:
        st.warning("上次自动数据包未完成，请检查产物后重新开始。已保存的完整数据包仍然保留。")
    elif job and job["status"] == "cancelled":
        st.info("本次打包已停止，可重新生成。已完成版本仍然保留。")
    try:
        state = application.state(run_id)
        contents = application.package_contents(run_id)
        package = contents.get("bundle")
    except (KeyError, OSError, ValueError, TypeError) as error:
        st.session_state.pop(package_key, None)
        st.error(f"无法读取或校验任务产物：{error}")
        _render_releases(application, releases)
        return
    manifest = contents["manifest"]
    if not delivery_manifest_matches(state, manifest):
        st.error("无法读取或校验任务产物：artifact_integrity_error")
        return
    inventory = {"manifest": manifest, "files": contents["files"]}
    quality = contents["quality"]
    review_choices = _review_choices(state, manifest)
    # Release legacy whole-archive buffers. Only a small verified reference is kept.
    st.session_state.pop(package_key, None)
    if package:
        st.session_state[package_key] = package

    reviewed = [row for row in releases if row.get("run_id") == run_id and row.get("kind") == "review"]
    if reviewed:
        preferred = max(reviewed, key=lambda row: (str(row.get("created_at", "")), row["id"]))
        signature_key = f"package-reviewed-focus:{st.session_state['ws']}"
        signature = (run_id, preferred["id"])
        if st.session_state.get(signature_key) != signature:
            st.session_state[f"package-release:{st.session_state['ws']}"] = preferred["id"]
            filename = str(preferred.get("target", "")) + ".jsonl"
            if any(row["name"] == filename for row in preferred.get("files", [])):
                st.session_state[f"package-release-file:{st.session_state['ws']}:{preferred['id']}"] = filename
            st.session_state[signature_key] = signature
        st.info("本任务已有人工审核版本，可先下载审核结果。下方自动质检包保留审核前的候选。")
        _render_releases(application, releases)

    left, right = st.columns([1.88, 1], gap="large")
    with left:
        with st.container(border=True):
            _render_summary(run, state, manifest, quality)
        if run.get("status") in {"failed", "cancelled"}:
            st.warning("当前为部分交付，只包含已提交轮次的结果。任务仍可恢复，未完成轮次不会计入本次导出。")
        review_report = package_review_report_html(quality)
        if review_report:
            st.html(review_report)
        if run.get("status") == "needs_attention":
            review_targets = (quality.get("package_review") or {}).get("targets") or {}
            ai_rejected = any(int(row.get("rejected", 0)) for row in review_targets.values()
                              if isinstance(row, dict))
            if ai_rejected:
                st.warning("本次 AI 打包评审隔离了部分样本；通过检查的样本仍可导出，评审证据保留在 ZIP 中。")
            else:
                st.warning("本次运行有目标缺少合格样本或达到处理上限。质量记录和隔离原因仍会保留在 ZIP 中。")
        render_training_packages(application, run_id, manifest)
        with st.container(border=True):
            st.html(_heading("⇩", "交付包与所含文件", "For archiving only. Use the files above for training." if en else
                             "完整 ZIP 用于归档。训练时请使用上方对应平台的文件。"))
            _render_format_cards(inventory)
            st.caption(f"完整 ZIP 包含 {len(manifest.get('sha256', {}))} 个已校验文件和 manifest.json · "
                       f"{len(manifest.get('sources', []))} 个输入来源")
        with st.container(border=True):
            st.html(_heading("▤", "包内容预览", f"实际存在 {len(inventory['files']) + 1} 个文件 · "
                             f"已校验文件共 {_size(sum(int(row['bytes']) for row in inventory['files']))}"))
            st.html(_file_preview(inventory["files"]))
            from lib.presentation.streamlit.sample_statistics_page import open_sample_statistics
            st.button("查看样本分布与文件大小", on_click=open_sample_statistics, args=(run_id,),
                      key=f"package-statistics:{run_id}", width="stretch")
        with st.container(border=True):
            _render_previews(application, run_id, state, inventory)
        with st.container(border=True):
            _render_quality(quality, manifest)
    with right:
        _render_grade_export(application, run_id, quality, manifest)
        with st.container(border=True):
            st.html(_heading("▣", "交付进度", "先校验文件，再生成并复核 ZIP"))
            st.progress(1.0 if package is not None else 0.5,
                        text="交付准备 2 / 2 · ZIP 已校验" if package is not None
                        else "交付准备 1 / 2 · 文件已校验")
            attention = run.get("status") in {"needs_attention", "failed", "cancelled"}
            st.html('<div class="df-pack-export-state" data-attention="' + str(attention).lower()
                    + '"><span>' + ("!" if attention else "✓") + '</span><div><strong>'
                    + ("文件完整，质量需检查" if attention else "文件完整，可生成 ZIP")
                    + '</strong><small>当前产物已逐个匹配 SHA-256 清单。</small></div></div>')
            st.html('<div class="df-pack-delivery-step" data-ready="' + str(package is not None).lower()
                    + '"><b>' + ("✓" if package is not None else "2") + '</b><span><strong>ZIP 封装与复核</strong>'
                    '<small>' + ("已生成并核对压缩包内全部文件" if package is not None
                                 else "点击生成后逐文件核对压缩包") + '</small></span></div>')
            if package is not None:
                st.html('<div class="df-pack-zip-ready"><b>ZIP</b><span><strong>已生成并再次校验</strong>'
                        '<small>' + _safe(f"training-{run_id[:8]}.zip") + ' · '
                        + _safe(_size(package["bytes"])) + '</small></span></div>')
            else:
                st.caption("ZIP 尚未生成；下方按钮会重新校验所有文件与打包内容。")
        with st.container(border=True):
            st.html(_heading("◈", "Workflow archive" if en else "工作流归档",
                             "Includes review records and manifests. Keep this ZIP local." if en else
                             "含审核记录和来源清单，仅供本地归档。"))
            images = sum(map(valid_visual_reference, manifest.get("sha256", {})))
            en = st.session_state.get("ui_language") == "en"
            if images:
                st.caption(f"The full ZIP includes {images:,} {'image' if images == 1 else 'images'}. Keep images/ beside the JSONL files "
                           "after extraction. JSONL alone only stores image paths." if en else
                           f"完整 ZIP 含 {images:,} 张配图。JSONL 只记录图片路径，解压后请将 images/ 与 JSONL 放在同一目录。")
            elif any(manifest.get("counts", {}).get(target) for target in ("sft", "multiturn")):
                st.caption("This package contains text-only Q&A. No image files are included." if en else
                           "本包为纯文字问答，不含配图。")
            if package is not None:
                st.caption("数据包已保存到本地，刷新页面后仍可使用。")
                st.code(package["path"], language=None)
                if package["bytes"] <= DIRECT_DOWNLOAD_LIMIT_BYTES:
                    st.download_button("下载完整训练数据 ZIP", lambda: application.bundle(run_id),
                                       file_name=f"training-{run_id[:8]}.zip", mime="application/zip",
                                       key=f"download-package:{run_id}", on_click="ignore", type="primary", width="stretch")
                else:
                    st.info("数据包较大，请使用上方本地路径读取，避免浏览器占用大量内存。")
            if st.button("重新生成并校验 ZIP" if package is not None else "生成并校验完整 ZIP",
                         type="secondary" if package is not None else "primary", key=f"prepare-package:{run_id}",
                         width="stretch"):
                try:
                    application.start_bundle(run_id)
                    st.rerun()
                except (OSError, ValueError, TypeError, KeyError,
                        json.JSONDecodeError) as error:
                    st.session_state.pop(package_key, None)
                    st.error(f"无法生成或校验数据包：{error}")
            st.caption("可直接下载自动质检数据包，也可按用途抽检或进行人工审核。包内 SHA-256 可由 manifest.json 复核。")
        if quality.get("trainer_exports"):
            with st.container(border=True):
                _render_trainer_exports(application, run_id, quality, inventory, manifest, package)
        if review_choices:
            with st.container(border=True):
                st.html(_heading("✓", "人工审核（可选）", "按需抽检、修订，或单独发布人工审核版本"))
                if len(review_choices) == 1:
                    review_target = review_choices[0][0]
                    st.html('<div class="df-pack-review-target"><b>' + _safe(review_target.upper())
                            + '</b><span>' + _safe(review_choices[0][1]) + '</span></div>')
                else:
                    target_key = f"package-review-target:{run_id}"
                    if st.session_state.get(target_key) not in dict(review_choices):
                        st.session_state.pop(target_key, None)
                    review_target = st.selectbox(
                        "选择审核目标", [target for target, _ in review_choices],
                        format_func=lambda target: _REVIEW_MODES[target][0],
                        key=target_key,
                    )
                st.button("进入当前任务的人工审核", on_click=_go_to_review,
                          args=(application, run_id, review_target), key=f"package-review:{run_id}",
                          width="stretch")
                if st.session_state.pop(f"workflow-review-error:{run_id}", False):
                    st.error("任务产物暂时无法校验，请返回运行过程检查。")
        with st.container(border=True):
            st.html(_heading("◷", "最近可导出任务", "本机已完成的工作流"))
            for recent in ready[:5]:
                targets = "、".join(str(target).upper() for target in recent.get("targets", [])) or "—"
                st.html('<div class="df-pack-recent"><strong data-user-content title="'
                        + _safe(recent.get("name", "未命名任务")) + '">' + _safe(recent.get("name", "未命名任务"))
                        + '</strong>' + _badge(str(recent.get("status", "completed"))) + '<small>'
                        + _safe(targets) + ' · ' + _safe(_stamp(recent.get("updated_at"))) + '</small></div>')
    if not reviewed:
        _render_releases(application, releases)
