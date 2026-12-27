"""Choose a standard SFT question designer or run a standalone projection."""

from pathlib import Path

import streamlit as st

from lib.presentation.file_sizes import format_file_size
from lib.presentation.streamlit.i18n import UntranslatedText, translate
from lib.presentation.streamlit.shared import format_task_time

_ACTIVE = {"queued", "running"}
_STATUS = {
    "queued": "排队中",
    "running": "执行中",
    "completed": "已完成",
    "interrupted": "已中断",
    "failed": "失败",
}
_ERRORS = {
    "branch_unknown": "分支不可用，请重新选择。",
    "branch_invalid_options": "请检查分支选项，至少选择一种输出。",
    "branch_local_endpoint_required": "请输入本机模型服务地址。",
    "branch_local_model_unavailable": "无法连接本地模型，请检查服务地址和模型名称。",
    "branch_invalid_text": "请选择非空的 UTF-8 文本文件。",
    "branch_snapshot_changed": "原文或分支版本已改变，请新建分支任务。",
    "branch_not_resumable": "任务状态已改变，请刷新任务列表。",
    "zhouyi_incomplete_chapters": "请使用包含六十四卦和五篇附文的完整《周易》。",
    "branch_incomplete_dialogue": "对话尚未生成完整，可从断点继续。",
    "empty_branch_dataset": "未生成可导出的样本，请检查资料与分支选项。",
}


def _error(error):
    reason = str(error)
    if reason in _ERRORS:
        st.error(_ERRORS[reason])
    else:
        st.error("分支任务暂时无法执行。")
        st.text(UntranslatedText(reason))


def _setup(application, workspace, root, definition, prefix):
    branch = definition["id"]
    st.caption(definition["description"])
    files = application.source_files(workspace, suffixes=frozenset({".txt", ".md"}), limit=5000)
    labels = {f["path"]: f["label"] for f in files}
    existing = (
        bool(labels)
        and st.segmented_control(
            "资料来源",
            ("已有资料", "上传文件"),
            default="已有资料",
            required=True,
            label_visibility="collapsed",
            key=prefix + ":mode",
        )
        == "已有资料"
    )
    if existing:
        selected = st.selectbox(
            "选择资料",
            list(labels),
            format_func=labels.__getitem__,
            index=None,
            placeholder="选择 TXT 或 Markdown 文件",
            key=prefix + ":source",
        )
        source = Path(selected) if selected in labels else None
    else:
        source = st.file_uploader(
            "上传 TXT 或 Markdown 文件", type=["txt", "md"], max_upload_size=50, key=prefix + ":upload"
        )
    options = {}
    for name, default in definition["options"].items():
        if branch == "zhouyi" and name in {"study", "cases"}:
            continue
        key = f"{prefix}:{branch}:{name}"
        label = definition["option_labels"].get(name, name)
        if isinstance(default, bool):
            options[name] = st.toggle(label, value=default, key=key)
        else:
            low, high = definition.get("option_ranges", {}).get(name, (0, None))
            options[name] = st.number_input(
                label, min_value=low, max_value=high, value=default, step=1, key=key
            )
    with st.expander("本地模型与随机种子"):
        endpoint = st.text_input("本地服务地址", value="http://127.0.0.1:8080/v1", key=prefix + ":endpoint")
        model = st.text_input("模型名称", value="qwen4-35b-a3b-ud-q4_k_xl", key=prefix + ":model")
        seed = st.number_input("随机种子", min_value=0, max_value=2**31 - 1, value=42, key=prefix + ":seed")
    if st.button(
        "运行分支",
        type="primary",
        width="stretch",
        icon=":material/play_arrow:",
        disabled=not source,
        key=prefix + ":launch",
    ):
        try:
            data = source.read_bytes() if existing else source.getvalue()
            st.session_state[prefix + ":focus"] = application.branches.launch_branch(
                root=root,
                source=data,
                branch=branch,
                seed=seed,
                options=options,
                endpoint=endpoint.strip(),
                model=model.strip(),
            )
        except (OSError, ValueError) as error:
            _error(error)


def _render_job(branches, root, job_id, prefix, *, watching=False):
    try:
        job = branches.branch_details(root, job_id)
    except (OSError, ValueError) as error:
        _error(error)
        return
    status = job["status"]
    if watching and status not in _ACTIVE:
        # Retire the timer when the worker finishes. Nothing else needs polling.
        st.rerun()
    language = st.session_state.get("ui_language", "zh")
    with st.container(horizontal=True, vertical_alignment="center"):
        color = {"completed": "green", "failed": "red", "interrupted": "orange"}.get(status, "blue")
        st.badge(translate(_STATUS.get(status, status), language), color=color)
        stamp = format_task_time(job["updated_at"], seconds=True)
        stats = [f"{job['rows']:,} samples" if language == "en" else f"{job['rows']:,} 条样本"]
        if job.get("turns"):
            stats.append(f"{job['turns']:,} turns" if language == "en" else f"{job['turns']:,} 轮")
        st.caption(" · ".join([*stats, stamp]))
    if job.get("error"):
        _error(job["error"])
    if status in {"failed", "interrupted"} and st.button("从断点继续", key=prefix + ":resume:" + job_id):
        try:
            st.session_state[prefix + ":focus"] = branches.resume_branch(root, job_id)
            st.rerun()
        except (OSError, ValueError) as error:
            _error(error)
    if status in _ACTIVE:
        if job.get("live"):
            st.caption("实时输出")
            with st.container(height=220, autoscroll=True):
                st.text(UntranslatedText(job["live"]))
        else:
            st.caption("等待下一段输出…")
    if job.get("latest"):
        st.caption("最近完成的对话")
        with st.container(height=320):
            for message in job["latest"]:
                with st.chat_message(message["role"]):
                    st.text(UntranslatedText(message["content"]))
    if job.get("files"):
        with st.container(horizontal=True):
            for name, file in job["files"].items():
                size = format_file_size(Path(file).stat().st_size)
                st.download_button(
                    f"{name} · {size}",
                    data=Path(file).read_bytes,
                    file_name=name,
                    on_click="ignore",
                    key=f"{prefix}:{job_id}:{name}",
                    icon=":material/download:",
                )


_watch_job = st.fragment(run_every=1.5)(_render_job)


def render_branches(application, workspace: str, root: Path, *, save_field) -> tuple[dict, bool] | None:
    """Return the document selection and encoder readiness, or handle a standalone job."""
    prefix = f"workflow-branch:{workspace}"
    branches = application.branches
    designers = branches.list_document_branches()
    catalog = {entry["id"]: entry for entry in branches.list_branches()}
    labels = {f"document:{key}": f"{spec['label']} · 标准 SFT" for key, spec in designers.items()}
    labels.update({key: definition["label"] for key, definition in catalog.items()})
    if not labels:
        st.info("尚未注册工作流分支。")
        return None
    draft = st.session_state.get(f"workflow-form-draft:{workspace}", {})
    branch_key = f"workflow-document-branch:{workspace}"
    selector_key = prefix + ":branch"
    if st.session_state.get(selector_key) not in labels:
        saved = f"document:{draft.get(branch_key, '')}"
        st.session_state[selector_key] = saved if saved in labels else next(iter(labels))
    selector, settings = st.columns([3, 1], gap="medium", vertical_alignment="bottom")
    branch = selector.selectbox("自定义分支", list(labels), format_func=labels.__getitem__, key=selector_key)
    if branch.startswith("document:"):
        key = branch.removeprefix("document:")
        st.session_state[branch_key] = key
        save_field(workspace, branch_key)
        seed_key = f"workflow-document-seed:{workspace}"
        if seed_key not in st.session_state:
            st.session_state[seed_key] = draft.get(seed_key, 0)
        seed = settings.number_input(
            "随机种子",
            min_value=0,
            max_value=2**31 - 1,
            value=None,
            step=1,
            key=seed_key,
            on_change=save_field,
            args=(workspace, seed_key),
            help="同一底本和种子可复现抽取条件。模型生成的对话可能不同。",
        )
        save_field(workspace, seed_key)
        st.caption(designers[key]["description"])
        st.caption("原生多轮 SFT · 知识应用 · 全文与向量检索 · 自动评审与复核 · 节点经验")
        st.caption("底本按本地规则检查，保留原文字形。输入节点可预览资料，节点提示词中可调整经验。")
        return {"id": key, "seed": int(seed)}, branches.document_embeddings_available()

    setup, monitor = st.columns([1, 1.4], gap="medium")
    with setup, st.container(border=True):
        _setup(application, workspace, root, catalog[branch], prefix)
    with monitor, st.container(border=True):
        jobs = {job["id"]: job for job in branches.list_branch_jobs(root)}
        focus = st.session_state.pop(prefix + ":focus", None)
        if focus and focus not in jobs:
            # A just-launched job can be between state-file replacements on Windows.
            jobs[focus] = {"branch": st.session_state[prefix + ":branch"], "status": "queued"}
        if not jobs:
            st.caption("启动分支后，这里会实时显示工作进度、最新对话和可下载的文件。")
            return
        key = prefix + ":job"
        if focus in jobs:
            st.session_state[key] = focus
        elif st.session_state.get(key) not in jobs:
            st.session_state[key] = next(iter(jobs))

        def job_label(job_id):
            branch = jobs[job_id]["branch"]
            label = "周易" if branch == "zhouyi" else catalog.get(branch, {}).get("label", branch)
            return f"{label} · {job_id}"

        selected = st.selectbox("最近任务", list(jobs), format_func=job_label, key=key)
        if jobs[selected]["status"] in _ACTIVE:
            _watch_job(branches, root, selected, prefix, watching=True)
        else:
            _render_job(branches, root, selected, prefix)
