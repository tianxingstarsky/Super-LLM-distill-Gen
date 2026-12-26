"""Node-local authored reasoning settings and optional reasoning cleanup."""
from __future__ import annotations

import html
from pathlib import Path

import streamlit as st

from lib.domain.workflow_generation import (
    GENERATION_STYLES, MAX_GENERATION_INSTRUCTION_CHARS, STYLE_PRESETS,
    REASONING_LANGUAGES, validate_node_generation,
)
from lib.domain.workflow_graph import sft_uses_cot_output
from lib.domain.reasoning_trim import (validate_reasoning_trim,
                                       MAX_TRIM_INSTRUCTION_CHARS, MAX_TRIM_PROMPT_CHARS)
from lib.presentation.streamlit.i18n import translate, translate_label
from lib.presentation.streamlit.prompt_library_controls import render_prompt_library


STYLE_LABELS = {"default": "遵循任务", "concise": "简洁工程", "structured": "分步教学",
                "skeptical": "审慎核验", "reflective": "反思校验", "exploratory": "审慎探索", "mixed": "多风格混合",
                "custom": "自定义风格"}
STYLE_DESCRIPTIONS = {
    "exploratory": "从用户意图出发，随依据形成判断，针对关键疑点核查；包含四个短示范，不固定步骤或长度。",
}
REASONING_LANGUAGE_LABELS = {"auto": "跟随任务", "zh": "中文推理", "en": "英文推理",
                             "zh_en": "关键词句互译理解"}
REASONING_DEPTH_LABELS = {"auto": "随任务（不控制）", "quick": "简短 · 关键依据",
                          "standard": "标准 · 关键推导", "deep": "深入 · 充分论证",
                          "mixed": "混合 · 按样本分配"}
TRIM_LABELS = {"leakage": "提示词与包装清理", "concise": "精简重复推理", "custom": "自定义修剪模板"}
TRIM_DESCRIPTIONS = {
    "leakage": "清理暴露的系统或开发者指令、检索包装与不必要的原文复述；保留任务所需事实、引用和关键推导。",
    "concise": "在清理提示词暴露的同时精简重复陈述与无关旁支；保留可核验的依据、推导和最终答案。",
}
_MAX_TEMPLATE_BYTES = 64 * 1024
_MAX_TEMPLATE_CHARS = MAX_TRIM_PROMPT_CHARS


def _field(workspace: str, key: str, default):
    draft = st.session_state.get(f"workflow-form-draft:{workspace}", {})
    # Callbacks save edits before the next render. The form draft remains
    # authoritative when Streamlit resets a hidden widget to its old default.
    return draft.get(key, st.session_state.get(key, default))


def _restore_field(workspace: str, key: str, default):
    # This is called only before each widget is instantiated on this render.
    st.session_state[key] = _field(workspace, key, default)


def generation_mode(workspace: str, node: str) -> str:
    """New drafts use same-response reasoning; saved authoring choices stay intact."""
    draft = st.session_state.get(f"workflow-form-draft:{workspace}", {})
    legacy_keys = (f"workflow-generation-{field}:{workspace}:{node}"
                   for field in ("enabled", "style", "instruction"))
    legacy = any(key in draft or key in st.session_state for key in legacy_keys)
    return _field(workspace, f"workflow-generation-answer-mode:{workspace}:{node}",
                  "joint" if legacy or node == "cot" else "native_joint")


def _change_generation_mode(workspace, node, save_field):
    mode_key = f"workflow-generation-answer-mode:{workspace}:{node}"
    enabled_key = f"workflow-generation-enabled:{workspace}:{node}"
    st.session_state[enabled_key] = st.session_state[mode_key] == "native_joint"
    save_field(workspace, mode_key)
    save_field(workspace, enabled_key)


def render_generation_mode(node, workspace, *, save_field):
    """Keep the generation choice beside the answering model, on its own node."""
    if node not in {"sft", "multiturn"}:
        return
    key = f"workflow-generation-answer-mode:{workspace}:{node}"
    _restore_field(workspace, key, generation_mode(workspace, node))
    en = st.session_state.get("ui_language", "zh") == "en"
    labels = ({"native_joint": "Native reasoning + answer", "joint": "Standard generation"} if en else
              {"native_joint": "原生 CoT 与答案同次生成", "joint": "普通生成"})
    st.radio("Answer generation" if en else "回答生成方式", tuple(labels), key=key,
             format_func=labels.__getitem__, horizontal=True, on_change=_change_generation_mode,
             args=(workspace, node, save_field))
    # Persist the initial choice too: hidden widgets are discarded by Streamlit,
    # and merely opening another node must not switch this draft back to legacy.
    if key not in st.session_state.get(f"workflow-form-draft:{workspace}", {}):
        save_field(workspace, key)
    if st.session_state[key] == "native_joint":
        st.caption("The answering model returns both fields in one response. Edit its guidance in Prompts; set thinking intensity in Model settings."
                   if en else "回答模型一次返回原生推理和答案。风格与思考要点在「提示词」中编辑，思考强度在本节点模型配置中设置。")


def integrate_cot_draft(workspace, target_key, save_field):
    """Explicitly migrate the editable draft, never a frozen run or its outputs."""
    targets = list(st.session_state.get(target_key, []))
    if "sft" not in targets and "multiturn" not in targets:
        targets.append("sft")
    # The adaptive SFT editor represents both stages when follow-ups are enabled.
    destinations = [node for node in ("sft", "multiturn") if node in targets]
    if ("sft" in targets and "multiturn" not in destinations
            and st.session_state.get(f"workflow-source-mode:{workspace}") != "Agent 上下文"
            and st.session_state.get(f"workflow-turns:{workspace}", 3) > 1):
        destinations.append("multiturn")
    for node in destinations:
        native_prompt = _field(workspace, f"workflow-node-prompt:{workspace}:cot:workflow.cot_native_joint", None)
        if native_prompt is not None:
            prompt_key = f"workflow-node-prompt:{workspace}:{node}:workflow.cot_native_joint"
            st.session_state[prompt_key] = native_prompt
            save_field(workspace, prompt_key)
        for field, default in (("style", "default"), ("instruction", ""),
                               ("reasoning-language", "auto"), ("reasoning-depth", "auto")):
            key = f"workflow-generation-{field}:{workspace}:{node}"
            st.session_state[key] = _field(workspace, f"workflow-generation-{field}:{workspace}:cot", default)
            save_field(workspace, key)
        for field, default in (("enabled", False), ("text", None)):
            value = _field(workspace, f"workflow-cot-checklist-{field}:{workspace}", default)
            if value is not None:
                key = f"workflow-{node}-checklist-{field}:{workspace}"
                st.session_state[key] = value
                save_field(workspace, key)
        for key, value in ((f"workflow-generation-answer-mode:{workspace}:{node}", "native_joint"),
                           (f"workflow-generation-enabled:{workspace}:{node}", True),
                           (f"workflow-{node}-checklist-version:{workspace}", 7)):
            st.session_state[key] = value
            save_field(workspace, key)
    st.session_state[target_key] = [target for target in targets if target != "cot"]
    save_field(workspace, target_key)


def generation_snapshot(workspace: str, nodes) -> dict:
    """Read active nodes only, including settings hidden by node selection."""
    configuration = {node: {
        "enabled": _field(workspace, f"workflow-generation-enabled:{workspace}:{node}", False),
        "style": _field(workspace, f"workflow-generation-style:{workspace}:{node}",
                        "default"),
        "instruction": _field(workspace, f"workflow-generation-instruction:{workspace}:{node}", ""),
        **({"answer_mode": _field(workspace, f"workflow-generation-answer-mode:{workspace}:{node}", "joint")}
           if node == "cot" and _field(workspace, f"workflow-generation-enabled:{workspace}:{node}", False) else {}),
    } for node in nodes if node in {"sft", "cot", "multiturn"}}
    draft = st.session_state.get(f"workflow-form-draft:{workspace}", {})
    for node, settings in configuration.items():
        if node in {"sft", "multiturn"} and generation_mode(workspace, node) == "native_joint":
            settings.update(enabled=True, answer_mode="native_joint")
            from .reasoning_checklist_controls import checklist_settings
            try:
                settings["self_check"] = checklist_settings(workspace, _field, node=node)
            except ValueError:
                settings["self_check"] = {}
        if node == "multiturn" and settings["enabled"] and _field(workspace, f"workflow-reading-session:{workspace}:{node}", False):
            settings["reading_session"] = True
        key = f"workflow-generation-reasoning-language:{workspace}:{node}"
        language = _field(workspace, key, "auto")
        # Merely opening an old draft must not introduce a new persisted
        # requirement. Explicit choices survive even when the toggle is off.
        if key in draft or language != "auto":
            settings["reasoning_language"] = language
        depth = _field(workspace, f"workflow-generation-reasoning-depth:{workspace}:{node}", "auto")
        # The neutral UI choice removes the optional requirement, including
        # after restoring a saved template. Old recipes remain opt-in.
        if depth != "auto":
            settings["reasoning_depth"] = depth
        if node == "cot" and settings["enabled"]:
            from .reasoning_checklist_controls import checklist_settings
            try:
                checklist = checklist_settings(workspace, _field)
                if checklist:
                    settings["self_check"] = checklist
                if settings.get("answer_mode") in {"faithful_restyle", "native_joint"} and (checklist or {}).get("version") == 7:
                    settings["review_policy"] = {
                        "mode": _field(workspace, f"workflow-generation-review-mode:{workspace}:cot", "sampled"),
                        "sample_percent": _field(workspace, f"workflow-generation-review-percent:{workspace}:cot", 20)}
            except ValueError:
                settings["self_check"] = {}  # Surface through the existing creation validation.
    return configuration


def generation_issues(configuration: dict) -> list[str]:
    invalid = []
    for node, settings in configuration.items():
        try:
            validate_node_generation({node: settings})
        except ValueError:
            invalid.append(node)
    return invalid


def reasoning_route_description(node, targets, recipe_version=15, node_generation=None) -> str:
    """Explain the combined output at its nodes without adding another panel."""
    if (recipe_version >= 42 and node in {"sft", "multiturn"}
            and (node_generation or {}).get(node, {}).get("answer_mode") == "native_joint"):
        return ("指导员设计用户发言；回答模型同次返回原生推理与答案，随后按已配置的质量流程处理。"
                "SFT 默认分字段保留推理。")
    if not sft_uses_cot_output(targets, recipe_version):
        return ""
    return {
        "sft": "先生成候选，再交给 CoT 处理；SFT 使用最终结果，核验覆盖情况在报告中标明，推理按训练文件格式导出。",
        "cot": "CoT 按节点策略处理后生成最终 SFT；不合格样本进入隔离，未抽检项单独标记，推理按训练文件格式保留。",
    }.get(node, "")


def render_generation_settings(node: str, workspace: str, *, save_field, prompt_library=None) -> None:
    """Keep generation style separate from training-file output formatting."""
    native = node in {"sft", "multiturn"} and generation_mode(workspace, node) == "native_joint"
    prefix = f"{workspace}:{node}"
    enabled_key = f"workflow-generation-enabled:{prefix}"
    style_key = f"workflow-generation-style:{prefix}"
    instruction_key = f"workflow-generation-instruction:{prefix}"
    reasoning_language_key = f"workflow-generation-reasoning-language:{prefix}"
    reasoning_depth_key = f"workflow-generation-reasoning-depth:{prefix}"
    _restore_field(workspace, enabled_key, False)
    _restore_field(workspace, style_key, "default")
    _restore_field(workspace, instruction_key, "")
    _restore_field(workspace, reasoning_language_key, "auto")
    _restore_field(workspace, reasoning_depth_key, "auto")
    language = st.session_state.get("ui_language", "zh")
    with st.container(key=f"workbench-generation:{node}"):
        if node == "sft":
            st.caption("教师复用清洗资料包，按节点上下文容量安排相关资料；容纳不下时提示调整 token 上限。最终训练输入另行组织：知识内化样本独立作答，带资料样本写入必要上下文。")
        render_prompt_library(prompt_library, workspace, f"generation:{node}", save_field=save_field,
                              fields={"style": style_key, "instruction": instruction_key,
                                      "reasoning_language": reasoning_language_key,
                                      "reasoning_depth": reasoning_depth_key},
                              defaults={"style": "default", "instruction": "", "reasoning_language": "auto",
                                        "reasoning_depth": "auto"},
                              apply_extras={enabled_key: True}, restore_extras={enabled_key: False},
                              label="我的风格模板", save_label="保存风格")
        if native:
            enabled = True
            st.caption("Guide native reasoning here. The complete reasoning and answer come from the same response."
                       if language == "en" else "这里的风格直接引导原生思考；完整推理与答案来自同一次响应。")
        else:
            enabled = st.toggle("启用风格化生成", key=enabled_key,
                                on_change=save_field, args=(workspace, enabled_key),
                                help=("开启后，可重新生成或保真改写已有推理；关闭后核验已有推理。" if node == "cot" else
                                      "开启后，教师按风格提示词撰写推理与答案；关闭后使用普通蒸馏。"))
        if node == "multiturn" and native:
            st.caption("Choose document reading or knowledge application on the director node. It designs user turns before this model answers."
                       if language == "en" else "资料阅读或知识应用在指导员节点选择；先设计用户发言，再由这里的回答模型逐轮生成。")
        if node == "multiturn" and not native:
            reading_key = f"workflow-reading-session:{prefix}"
            _restore_field(workspace, reading_key, False)
            reading = st.toggle("资料阅读与情景对话", key=reading_key, disabled=not enabled,
                on_change=save_field, args=(workspace, reading_key))
            if enabled and reading:
                st.caption("New runs use the director's document-reading route with native reasoning. Saved runs keep the previous scene protocol."
                           if language == "en" else "新建任务会转为指导员负责的资料阅读流程，并同次保留原生推理；已保存任务继续使用原情景协议。")
        style = st.selectbox("生成风格", GENERATION_STYLES, key=style_key, disabled=not enabled,
                             format_func=lambda value: translate_label(STYLE_LABELS[value], language),
                             on_change=save_field, args=(workspace, style_key))
        if enabled and style in STYLE_PRESETS:
            st.button("编辑这套风格", key=f"workflow-generation-edit-preset:{prefix}",
                      on_click=_edit_style_preset, args=(workspace, node, save_field),
                      help="将完整要求与示范载入下方编辑框，保留附加要求，并切换为自定义风格；可保存到我的风格模板。")
        if error := st.session_state.get(f"workflow-generation-edit-error:{prefix}"):
            st.error(error)
        language_column, depth_column = st.columns(2, gap="small")
        with language_column:
            st.selectbox("推理语言", REASONING_LANGUAGES, key=reasoning_language_key, disabled=not enabled,
                         format_func=lambda value: translate_label(REASONING_LANGUAGE_LABELS[value], language),
                         on_change=save_field, args=(workspace, reasoning_language_key),
                         help=(("Guide the language of native reasoning. The final answer follows the user's language; bilingual guidance focuses on relevant terms and meanings."
                                if language == "en" else "引导原生推理的语言。互译围绕影响判断的关键词句，不要求全文翻译；最终答案跟随用户语言。") if native else
                               "围绕影响判断的关键概念、短语或关键句做忠实中英互译，解释含义、条件或歧义并推进论证。保留完整相关推理，避免全文写成两份译文。答案跟随用户语言，只控制新撰写的显式推理。"))
        with depth_column:
            st.selectbox(("Reasoning detail" if language == "en" else "推理展开程度") if native else "显式推理深度", tuple(REASONING_DEPTH_LABELS), key=reasoning_depth_key,
                         disabled=not enabled,
                         format_func=lambda value: translate_label(REASONING_DEPTH_LABELS[value], language),
                         on_change=save_field, args=(workspace, reasoning_depth_key),
                         help=(("Guidance for how reasoning develops, not a length guarantee. Set provider thinking intensity in this node's model settings."
                                if language == "en" else "引导推理如何展开，不保证字数、不规定步骤。上游思考强度仍在本节点模型配置中设置。") if native else
                               "控制新生成的训练用解释如何展开，与模型原生思考强度独立，不保证字数。深入档补全必要推导与核对，不要求固定步骤或凑长；混合档为样本稳定分配档位。选择随任务即可取消控制。"))
        if not enabled:
            st.caption("开启风格化生成后，可指定显式推理的语言与深度；关闭时保留选择但不生效。")
        if native:
            from .reasoning_checklist_controls import render_reasoning_checklist
            render_reasoning_checklist(workspace, field=_field, restore=_restore_field,
                save_field=save_field, prompt_library=prompt_library, node=node)
        if node == "cot" and enabled:
            mode_key = f"workflow-generation-answer-mode:{prefix}"
            _restore_field(workspace, mode_key, "joint")
            mode_labels = {"native_joint": "引导原生思考 · 同次回答", "joint": "撰写显式推理与答案", "faithful_restyle": "保真风格改写", "draft_then_finalize": "推敲后定稿（试验）", "native_prefill": "原生推理前缀续写"}
            mode = st.selectbox("答案生成方式", tuple(mode_labels), key=mode_key,
                format_func=lambda value: translate_label(mode_labels[value], language),
                on_change=save_field, args=(workspace, mode_key),
                help="原生思考直接保存一次响应的推理和答案，不再生成第二份推理。显式撰写会额外输出训练用解释；推敲后定稿和前缀续写需要多次请求。另选的评审会增加调用。")
            if mode == "native_joint":
                st.caption("系统提示词引导模型的原生思考；完整保留原始推理和同次答案，允许同步修正旧稿。原生思考强度在本节点模型配置中设置。")
                st.caption("自查不等于独立评审；未抽检单独标记。若原始思考暴露提示词或存在缺陷，保留全文并隔离，不静默删改。")
                render_cot_review_policy(workspace, save_field)
            if mode == "draft_then_finalize":
                st.caption("保留完整草稿与定稿对照；训练文件使用定稿。两个阶段的提示词都可在本节点编辑，自检不等于独立评审通过。")
                st.caption("试验模式：已有真实样本显示，定稿可能继承错误或新增过强结论。使用前需检查结果，不默认开启。")
            if mode == "native_prefill":
                st.caption("修饰前缀、上游原生续写和答案分别保存；不宣称修饰文字是模型自发的内部思考。")
            if mode == "faithful_restyle":
                st.caption("需要已有完整推理。原答案和原稿保留；已拒绝的原稿先修正内容，不再付费润色。支持 NeMo / OpenThoughts 导入，风格与提示词仍在本节点编辑。")
                if _field(workspace, f"workflow-cot-checklist-version:{workspace}", None) in (None, 7):
                    render_cot_review_policy(workspace, save_field)
                else:
                    st.caption("此草稿保留逐项核查。切换为生成中推敲后，可使用内容抽检。")
            from .reasoning_checklist_controls import render_reasoning_checklist
            render_reasoning_checklist(workspace, field=_field, restore=_restore_field,
                save_field=save_field, prompt_library=prompt_library)
        if enabled:
            st.file_uploader("导入风格要求", type=["txt", "md"], max_upload_size=1,
                             key=f"workflow-generation-upload:{prefix}",
                             on_change=_import_generation_instruction, args=(workspace, node, save_field),
                             help="UTF-8 文本，最多 64 KiB / 4,000 字符；导入后切换为自定义风格，可继续编辑。")
            if error := st.session_state.get(f"workflow-generation-upload-error:{prefix}"):
                st.error(error)
        st.text_area("风格要求", key=instruction_key,
                     height=260 if len(st.session_state[instruction_key]) > 500 else 95, disabled=not enabled,
                     max_chars=MAX_GENERATION_INSTRUCTION_CHARS,
                     placeholder="例如：按当前问题组织解释，保留关键依据，不套固定编号和思考流程。",
                     help="只控制表达要求；生成与核验指令在节点提示词中编辑。自定义风格开启时必须填写。",
                     on_change=save_field, args=(workspace, instruction_key))
        description = (STYLE_DESCRIPTIONS.get(style) or STYLE_PRESETS.get(style) or (
            "按样本稳定轮换简洁、教学、核验和反思风格，重试时保持一致。" if style == "mixed"
            else "根据附加指令组织推理与答案。"))
        status = "提示词驱动" if enabled else "已有推理核验" if node == "cot" else "普通蒸馏"
        inactive_description = ("核验上游候选的已有推理与答案；缺少推理或未通过核验的样本进入隔离。" if node == "cot" else
                                "可保留模型输出的推理；SFT 训练文件格式可单独设置。")
        st.html('<div class="df-generation-preview' + ('' if enabled else ' is-disabled') + '">'
                '<div><i aria-hidden="true">◈</i><strong>' + html.escape(translate(status, language)) +
                '</strong><span>' + html.escape(translate(STYLE_LABELS[style], language)) + '</span></div>'
                '<p>' + html.escape(translate(description if enabled else inactive_description, language)) + '</p></div>')
        if native:
            st.caption("Generation preserves native reasoning; it does not establish an independent review pass."
                       if language == "en" else "生成时完整保留原生推理；生成完成不等于独立评审通过。")
        elif enabled:
            st.caption("一次回复保留模型原生思考与答案。生成完成不代表独立评审通过。" if node == "multiturn" and st.session_state.get(f"workflow-reading-session:{prefix}") else
                       "正文按任务自然组织，不套固定步骤；必要推导须写进正文，审计记录不能代替解释。推理规范可在节点提示词编辑。" if node == "cot" else
                       "教师根据提示词生成显式推理与答案，正确性与风格分别检查。")


def render_cot_review_policy(workspace, save_field):
    """Keep coverage and cost choices beside the node's editing mode."""
    en = st.session_state.get("ui_language", "zh") == "en"
    mode_key = f"workflow-generation-review-mode:{workspace}:cot"
    rate_key = f"workflow-generation-review-percent:{workspace}:cot"
    _restore_field(workspace, mode_key, "sampled")
    _restore_field(workspace, rate_key, 20)
    mode = st.selectbox("Content review" if en else "内容核验", ("sampled", "strict"), key=mode_key,
        format_func=lambda value: ({"sampled": "Sample · lower cost", "strict": "Every sample · strict"} if en else
                                  {"sampled": "抽样核验 · 降低成本", "strict": "逐条核验 · 严格模式"})[value],
        on_change=save_field, args=(workspace, mode_key))
    if mode == "sampled":
        st.number_input("Review coverage (%)" if en else "内容抽检比例（%）", min_value=1, max_value=100,
            key=rate_key, step=1, on_change=save_field, args=(workspace, rate_key))
        st.caption(("Every record keeps local checks and its full reasoning. Unselected records are marked as not semantically reviewed. "
                    "Selection is stable across retries; small batches may contain no reviewed records. Style polish is advisory; factual errors and explicit task requirements still matter."
                    if en else "每条保留本地检查和完整推理；未抽中项标为未做语义核验。重试不重新抽签，小批次可能没有抽中项。表达润色作为建议，事实与明确任务要求仍须成立。"))
    else:
        st.caption("One full content review for every edited record." if en else "每条改写结果都做完整内容核验，保留原严格要求。")
    st.caption("JEV and later review nodes use their own settings and may add calls." if en else
               "后续 JEV、评分修正节点仍按各自配置执行，会另有调用。")


def _edit_style_preset(workspace: str, node: str, save_field) -> None:
    """Materialize a selected preset using the existing personal-template fields."""
    prefix = f"{workspace}:{node}"
    style_key = f"workflow-generation-style:{prefix}"
    instruction_key = f"workflow-generation-instruction:{prefix}"
    error_key = f"workflow-generation-edit-error:{prefix}"
    st.session_state.pop(error_key, None)
    preset = STYLE_PRESETS.get(_field(workspace, style_key, "default"))
    if preset is None:
        return
    instruction = "\n\n".join(part for part in (preset, _field(workspace, instruction_key, "")) if part)
    if len(instruction) > MAX_GENERATION_INSTRUCTION_CHARS:
        st.session_state[error_key] = "合并后超过 4,000 字符，请先精简附加要求；当前内容已保留。"
        return
    st.session_state[instruction_key] = instruction
    st.session_state[style_key] = "custom"
    save_field(workspace, instruction_key)
    save_field(workspace, style_key)


def _import_generation_instruction(workspace: str, node: str, save_field) -> None:
    """Import plain UTF-8 instructions before the node widgets are rebuilt."""
    prefix = f"{workspace}:{node}"
    upload = st.session_state.get(f"workflow-generation-upload:{prefix}")
    error_key = f"workflow-generation-upload-error:{prefix}"
    st.session_state.pop(error_key, None)
    if upload is None:
        return
    try:
        if Path(upload.name).suffix.lower() not in {".txt", ".md"}:
            raise ValueError("请选择 TXT 或 Markdown 提示词文件。")
        raw = upload.getvalue()
        if len(raw) > _MAX_TEMPLATE_BYTES:
            raise ValueError("提示词文件最多 64 KiB，请精简后重新上传。")
        content = raw.decode("utf-8-sig")
        if not content.strip() or "\x00" in content:
            raise ValueError("提示词文件为空或包含无效字符，请使用 UTF-8 文本。")
        if len(content) > MAX_GENERATION_INSTRUCTION_CHARS:
            raise ValueError("风格提示词最多 4,000 字符，请精简后重新上传。")
    except UnicodeDecodeError:
        st.session_state[error_key] = "提示词文件需要 UTF-8 编码，请转换后重新上传。"
        return
    except (OSError, ValueError) as error:
        st.session_state[error_key] = str(error)
        return
    instruction_key = f"workflow-generation-instruction:{prefix}"
    style_key = f"workflow-generation-style:{prefix}"
    st.session_state[instruction_key] = content
    st.session_state[style_key] = "custom"
    save_field(workspace, instruction_key)
    save_field(workspace, style_key)


def trim_snapshot(workspace: str, *, eligible: bool = True) -> dict:
    return {
        "enabled": bool(eligible and _field(workspace, f"workflow-trim-enabled:{workspace}", False)),
        "template": _field(workspace, f"workflow-trim-template:{workspace}", "leakage"),
        "instruction": _field(workspace, f"workflow-trim-instruction:{workspace}", ""),
        "custom_prompt": _field(workspace, f"workflow-trim-prompt:{workspace}", ""),
    }


def render_trim_toggle(workspace: str, targets, *, save_field) -> dict:
    eligible = bool(set(targets).intersection({"sft", "cot"}))
    key = f"workflow-trim-enabled:{workspace}"
    _restore_field(workspace, key, False)
    st.toggle("加入推理链修剪", key=key, disabled=not eligible,
              on_change=save_field, args=(workspace, key),
              help="在打包前增加独立节点，只处理 SFT / CoT 推理内容，保留最终答案。")
    return trim_snapshot(workspace, eligible=eligible)


def _import_trim_template(workspace: str, save_field) -> None:
    """Uploader callback runs before the editable prompt widget is created."""
    upload = st.session_state.get(f"workflow-trim-upload:{workspace}")
    error_key = f"workflow-trim-upload-error:{workspace}"
    st.session_state.pop(error_key, None)
    if upload is None:
        return
    try:
        if Path(upload.name).suffix.lower() not in {".txt", ".md"}:
            raise ValueError("请选择 TXT 或 Markdown 提示词文件。")
        raw = upload.getvalue()
        if len(raw) > _MAX_TEMPLATE_BYTES:
            raise ValueError("提示词文件最多 64 KiB，请精简后重新上传。")
        content = raw.decode("utf-8-sig")
        if not content.strip() or "\x00" in content:
            raise ValueError("提示词文件为空或包含无效字符，请使用 UTF-8 文本。")
        if len(content) > _MAX_TEMPLATE_CHARS:
            raise ValueError("自定义修剪模板最多 16,000 字符，请精简后重新上传。")
    except UnicodeDecodeError:
        st.session_state[error_key] = "提示词文件需要 UTF-8 编码，请转换后重新上传。"
        return
    except (OSError, ValueError) as error:
        st.session_state[error_key] = str(error)
        return
    prompt_key = f"workflow-trim-prompt:{workspace}"
    template_key = f"workflow-trim-template:{workspace}"
    st.session_state[prompt_key] = content
    st.session_state[template_key] = "custom"
    save_field(workspace, prompt_key)
    save_field(workspace, template_key)


def render_trim_settings(workspace: str, *, save_field, prompt_library=None) -> None:
    template_key = f"workflow-trim-template:{workspace}"
    instruction_key = f"workflow-trim-instruction:{workspace}"
    prompt_key = f"workflow-trim-prompt:{workspace}"
    for key, default in ((template_key, "leakage"), (instruction_key, ""), (prompt_key, "")):
        _restore_field(workspace, key, default)
    language = st.session_state.get("ui_language", "zh")
    st.caption("仅修剪推理字段，最终答案保持原样；质检不通过的改写会隔离。")
    render_prompt_library(prompt_library, workspace, "trim.rules", save_field=save_field,
                          fields={"template": template_key, "instruction": instruction_key,
                                  "custom_prompt": prompt_key},
                          defaults={"template": "leakage", "instruction": "", "custom_prompt": ""},
                          label="我的修剪模板", save_label="保存修剪模板")
    selected = st.selectbox("修剪规则模板", tuple(TRIM_LABELS), key=template_key,
                            format_func=lambda value: translate_label(TRIM_LABELS[value], language),
                            on_change=save_field, args=(workspace, template_key))
    st.text_area("附加修剪规则", key=instruction_key, height=85,
                 max_chars=MAX_TRIM_INSTRUCTION_CHARS,
                 placeholder="例如：保留引用与公式，去掉重复的资料包装说明。",
                 on_change=save_field, args=(workspace, instruction_key))
    if selected == "custom":
        st.file_uploader("导入修剪规则", type=["txt", "md"], max_upload_size=1,
                         key=f"workflow-trim-upload:{workspace}",
                         on_change=_import_trim_template, args=(workspace, save_field),
                         help="UTF-8 文本，最多 64 KiB / 16,000 字符；上传后可直接编辑。")
        st.text_area("自定义修剪规则", key=prompt_key, height=180, max_chars=_MAX_TEMPLATE_CHARS,
                     on_change=save_field, args=(workspace, prompt_key),
                     help="明确哪些内容需要清理，并要求返回完整修剪后的推理；任务会另行提供推理与答案。")
    else:
        st.html('<div class="df-generation-preview"><div><i aria-hidden="true">✂</i><strong>'
                + html.escape(translate("模板要求", language)) + '</strong></div><p>'
                + html.escape(translate(TRIM_DESCRIPTIONS[selected], language)) + '</p></div>')
    if error := st.session_state.get(f"workflow-trim-upload-error:{workspace}"):
        st.error(error)


def trim_has_issue(settings: dict) -> bool:
    try:
        validate_reasoning_trim(settings)
    except ValueError:
        return True
    return False


def generation_summary(configuration: dict, language: str) -> str:
    parts = []
    for node, settings in configuration.items():
        label = translate(STYLE_LABELS.get(settings.get("style"), "遵循任务"), language)
        if settings.get("enabled"):
            detail = label + (" + " + translate("附加指令", language) if settings.get("instruction", "").strip() else "")
            if node in {"sft", "multiturn"} and settings.get("answer_mode") == "native_joint":
                detail = ("Native CoT · " if language == "en" else "原生 CoT · ") + detail
            reasoning_language = settings.get("reasoning_language", "auto")
            if reasoning_language != "auto":
                detail += " · " + translate(REASONING_LANGUAGE_LABELS[reasoning_language], language)
            if depth := settings.get("reasoning_depth"):
                detail += " · " + translate(REASONING_DEPTH_LABELS[depth], language)
        else:
            detail = translate("已有推理核验" if node == "cot" else "普通蒸馏", language)
        parts.append(f"{node.upper()} {detail}")
    return " · ".join(parts)
