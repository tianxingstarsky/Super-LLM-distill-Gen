"""Training downloads stay separate from the full archive used for audits."""
from __future__ import annotations

import streamlit as st

from lib.contexts.datasets.api import TRAINING_PLATFORMS, DatasetApplication
from lib.domain.dataset_assets import DIRECT_DOWNLOAD_LIMIT_BYTES
from lib.presentation.file_sizes import format_file_size


_NAMES = {
    "bailian": ("阿里云百炼", "Alibaba Cloud Model Studio"),
    "ark": ("火山方舟", "Volcengine Ark"),
    "vertex": ("Vertex AI · Gemini",) * 2,
    "llamafactory": ("LLaMA-Factory",) * 2,
    "ms-swift": ("ModelScope ms-swift",) * 2,
    "trl": ("Hugging Face TRL",) * 2,
}
_HINTS = {
    "bailian": ("多轮推理按轮展开。图片副本长边最多 1024 像素。按任务类型分别上传到[百炼数据管理](https://bailian.console.aliyun.com/cn-beijing/model/data)。",
                "Reasoning expands by turn. Image copies fit within 1024 × 1024. Upload by task in [Model Studio](https://bailian.console.aliyun.com/cn-beijing/model/data)."),
    "ark": ("多轮推理按轮展开，图片内嵌到 JSONL。请选择支持样本级 thinking 设置的模型。",
            "Per-turn reasoning and inline images in JSONL. Choose an Ark model supporting per-example thinking."),
    "vertex": ("仅文本和工具 SFT。含推理的记录需勾选「只导出正式答案」。本地图片、偏好对及 CPT 将列入问题清单。",
               "Text and tool SFT only. Select Answers only for reasoning records. Local images, preferences and CPT are reported as incompatible."),
    "llamafactory": ("解压后把含 dataset_info.json 的目录设为 dataset_dir。数据集名称以 shujian_ 开头。",
                     "Unzip and set dataset_dir to the folder containing dataset_info.json. Dataset names start with shujian_."),
    "ms-swift": ("解压后从数据目录运行 swift，按训练任务选择 JSONL。多轮保留推理时请核对 preserve_thinking 设置。",
                 "Unzip and run swift from the data directory. Choose the JSONL by task and check preserve_thinking for multi-turn data."),
    "trl": ("解压后按任务读取 JSONL。推理保存在 thinking 字段，需模板支持。图文数据加载时将 images 转为图片列表。",
            "Unzip and load JSONL by task. Use a template that reads thinking. Decode images as a list of PIL images."),
}


def _explain(code, en):
    tips = {
        "invalid_training_bundle": ("请选择通用母包 ZIP，完整归档和平台文件不能用于此入口。",
                                    "Choose a portable ZIP rather than a workflow archive or platform file."),
        "vertex_reasoning_unsupported": ("此格式没有独立推理字段。勾选「只导出正式答案」可转换。", "Use Answers only for records containing reasoning."),
        "vertex_unsupported_record_type": ("Gemini 此入口仅转换 SFT。", "This Gemini adapter supports SFT only."),
        "vertex_images_require_remote_uri": ("图片需云端地址，本地原图仍在母包中。", "Images require hosted URIs. Originals remain in the portable ZIP."),
        "ark_mixed_preference_reasoning": ("偏好对只有一侧带推理，请核对两侧或另导出直答版。", "Only one preference candidate has reasoning. Check both or export answers only."),
        "ark_tool_result_order": ("并行工具回执顺序与调用顺序不一致。", "Parallel results are out of call order."),
        "llamafactory_parallel_tool_calls_unsupported": ("ShareGPT 无法逐一配对这组并行工具调用。", "The ShareGPT adapter requires one call per observation."),
        "platform_invalid_image": ("图片解码失败或尺寸超限，请检查原图。", "Check the image encoding and dimensions."),
        "unsupported_training_bundle": ("母包版本不受支持，请检查 manifest.json。", "Check the version in manifest.json."),
        "archive_integrity_error": ("文件校验失败，请从原任务重新导出。", "File integrity check failed. Export again from the original run."),
        "bailian_invalid_system_position": ("有多条或中途插入的系统消息，请检查业务指令位置。", "Check the order of system messages."),
        "bailian_tool_reasoning_unsupported": ("调用工具的中间轮含推理。母包已保留，可另导出直答版。",
                                               "Intermediate tool reasoning remains in the portable ZIP. An answers-only copy is available."),
        "bailian_dpo_context_reasoning_unsupported": ("偏好对的历史中含推理。可保留母包或另导出直答版。",
                                                      "Preference history contains reasoning. Keep the portable ZIP or export answers only."),
        "bailian_ambiguous_thinking_tags": ("正文或推理中已有思考标签，请核对边界。", "Check existing think tags before conversion."),
        "bailian_invalid_image": ("请检查原图格式、像素数和动画帧。", "Check image format, pixel count and animation frames."),
        "bailian_tool_call_id_required": ("工具调用与回执缺少配对 ID，请核对原轨迹。", "Check the call IDs in the original tool trace."),
    }
    common = "bailian_" + code.partition("_")[2]
    return tips.get(code, tips.get(common, (code, code)))[int(en)]


def _file(application, receipt, item, label):
    size = format_file_size(item["bytes"])
    name = item["name"]
    if item["bytes"] > DIRECT_DOWNLOAD_LIMIT_BYTES:
        st.caption(f"{label} · {size}")
        st.code(receipt["directory"] + "/" + name, language=None)
        return
    st.download_button(
        f"{label} · {size}",
        lambda: application.training_file(receipt["key"], name, item["sha256"]),
        key=f"training-file:{receipt['key']}:{name}", file_name=name, on_click="ignore",
        icon=":material/download:", width="stretch",
        mime="application/zip" if name.endswith(".zip") else
             "application/json" if name.endswith(".json") else "application/x-ndjson")


def _results(application, receipt, en):
    total = sum(receipt["source_counts"].values())
    training = [f for f in receipt["files"] if f["kind"] != "issues"]
    portable = receipt["format"].startswith("dataforge.")
    if receipt["partial"]:
        st.warning("Only completed batches are included." if en else "部分交付，仅包含已完成的批次。")
    if portable:
        item = training[0]
        label = f"Portable ZIP · {total:,} samples" if en else f"下载通用母包 · {total:,} 条原始记录"
        _file(application, receipt, item, label)
        st.caption(("Original images" if en else "原图") + f" × {item['images']:,} · records.jsonl · manifest.json")
        return

    count = sum(f["rows"] for f in training)
    resized = sum(f["resized"] for f in training)
    st.markdown((f"**{receipt['accepted']:,} / {total:,} source records converted** · {count:,} training rows" if en else
                 f"**已转换 {receipt['accepted']:,} / {total:,} 条源记录** · 共 {count:,} 行训练数据"))
    if receipt["excluded"]:
        if training:
            st.warning("Some records could not be represented. See issues.jsonl for row IDs and reasons." if en else
                       "部分记录无法按所选方式转换。请查看 issues.jsonl 中的行号、记录 ID 和原因。")
        else:
            st.warning("No compatible training rows. The portable ZIP is unchanged." if en else
                       "当前选项下没有可转换的记录。原始数据仍保存在母包中。")
        for reason, amount in receipt["issues"].items():
            st.text(f"{amount:,} × {_explain(reason, en)}")
    labels = {
        "text": "Text SFT" if en else "文本 SFT", "cpt": "CPT", "dpo": "DPO",
        "tools": "Tool SFT" if en else "工具 SFT", "vision": "Vision SFT" if en else "视觉 SFT",
        "trainer": "Training ZIP" if en else "训练包",
    }
    for item in training:
        _file(application, receipt, item, f"{labels[item['kind']]} · {item['name']} · {item['rows']:,} "
              + ("rows" if en else "行"))
        if item.get("counts"):
            st.caption("　·　".join(f"{labels[k]} × {v:,}" for k, v in item["counts"].items()))
    info = [("Internal system messages excluded" if en else "排除内部系统消息", receipt["removed_system_messages"]),
            ("Repeated rows across objectives" if en else "合并跨目标重复行", receipt["duplicate_projections"]),
            ("Images resized in copy" if en else "缩放副本图片", resized)]
    if any(n for _, n in info):
        st.caption("　·　".join(f"{name} {n:,}" for name, n in info if n))
    if receipt["excluded"]:
        _file(application, receipt, receipt["files"][-1], "issues.jsonl")
    with st.expander("Report and local files" if en else "转换报告与本地文件"):
        st.code(receipt["directory"], language=None)
        _file(application, receipt, receipt["report"], "conversion.json")
        if receipt.get("portable"):
            master = receipt["portable"]
            _file(application, master, master["files"][0], "Portable ZIP" if en else "另存通用母包")


def render_training_packages(application: DatasetApplication, run_id=None, manifest=None):
    en = st.session_state.get("ui_language") == "en"
    src = None
    ws = st.session_state["ws"]
    slot = f"training-files:{ws}:{run_id or 'import'}"
    with st.container(border=True):
        if run_id:
            st.markdown("**Training files**" if en else "**导出训练数据**")
            st.caption("Keep one portable copy with original images, reasoning and tools. Repack it without model calls."
                       if en else "通用母包保留每轮推理、答案、工具记录和原图。换平台时可以离线重新打包。")
            identity = manifest.get("sha256")
        else:
            st.markdown("**Convert a portable ZIP**" if en else "**从通用母包转换训练文件**")
            src = st.file_uploader("Choose a portable training ZIP" if en else "选择通用母包 ZIP",
                                   type=["zip"], key=f"master-source:{ws}")
            st.caption("Use a ZIP containing records.jsonl and manifest.json. Larger files can be converted with the CLI."
                       if en else "选择包含 records.jsonl 和 manifest.json 的通用母包。超出上传限制时可用命令行转换。")
            if src is None:
                st.code('python -m lib.cli training-pack --input training.zip --out converted', language="shell")
                return
            identity = src.file_id
        if run_id and not any(manifest.get("counts", {}).values()):
            st.info("No admitted records yet." if en else "当前任务尚无入库记录，可在下方查看质量报告。")
            return
        select, answers, systems = st.columns([1.6, 1, 1.1], vertical_alignment="bottom")
        target = select.selectbox("Training platform" if en else "训练平台", TRAINING_PLATFORMS,
                                  format_func=lambda value: _NAMES[value][en], key=f"training-target:{ws}")
        name = _NAMES[target][en]
        direct = answers.checkbox("Answers only" if en else "只导出正式答案", key=f"{slot}:{target}:direct",
                                  help="Keep reasoning in the portable ZIP." if en else "只影响平台副本，母包仍保留每轮推理。")
        keep = systems.checkbox("Keep all system messages" if en else "保留全部系统消息", key=f"{slot}:{target}:keep",
                                help="Include internal generation guidance." if en else "默认仅排除已识别的内部生成指令，保留业务指令。")
        st.caption(_HINTS[target][en])
        left, right = st.columns(2) if run_id else (None, st)
        master = run_id and left.button("Create portable ZIP" if en else "生成通用母包", key=f"{slot}:portable",
                                        width="stretch", icon=":material/inventory_2:")
        convert = right.button(f"Prepare {name} files" if en else f"生成 {name} 训练文件", key=f"{slot}:{target}",
                               width="stretch", type="primary", icon=":material/transform:")
        if master or convert:
            st.session_state.pop(slot, None)
            try:
                with st.spinner("Verifying and converting…" if en else "正在校验来源并生成训练文件…"):
                    result = application.prepare_training_package(
                        run_id=run_id, source=src, target="portable" if master else target,
                        reasoning="answer_only" if direct and not master else "preserve",
                        system_policy="preserve" if keep else "exclude_internal")
                st.session_state[slot] = (identity, target, direct, keep, result)
            except (ValueError, OSError, TypeError, KeyError) as error:
                st.error(("Export failed · " if en else "未能生成训练文件 · ") + _explain(str(error), en))
        saved = st.session_state.get(slot)
        if saved and saved[:4] == (identity, target, direct, keep):
            _results(application, saved[4], en)
