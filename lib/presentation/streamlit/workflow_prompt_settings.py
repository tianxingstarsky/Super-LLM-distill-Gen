"""Edit and inspect prompts in the workflow node that actually uses them."""
from __future__ import annotations

import html
from pathlib import Path

import streamlit as st

from lib.domain.workflow_node_prompts import (
    MAX_NODE_PROMPT_CHARS, active_node_prompt_ids, builtin_node_prompt, is_builtin_node_prompt,
)
from lib.presentation.streamlit.i18n import translate, translate_label
from lib.presentation.streamlit.conversation_reasoning_controls import conversation_reasoning_snapshot
from lib.presentation.streamlit.prompt_library_controls import (
    render_prompt_library, clear_prompt_template_selection,
)


PROMPT_LABELS = {
    "workflow.agent_trajectory_optimization": "轨迹流程与 CoT 优化",
    "workflow.conversation_reasoning_hints": "答案提炼为推导提示",
    "workflow.conversation_reasoning": "缺失推理补充",
    "workflow.reading_scene": "情景故事设计",
    "workflow.reading_user": "情景用户连续发言",
    "workflow.reading_answer": "共享资料原生思考与回答",
    "workflow.plan": "任务规划",
    "workflow.document_vision": "文档与图片识别",
    "workflow.document_parse": "文档文字与结构解析",
    "workflow.cpt_clean": "CPT 语料清洗",
    "workflow.cpt_review": "CPT 原文保真评审",
    "workflow.corpus": "语料生成",
    "workflow.sft": "问答生成",
    "workflow.sft_styled": "风格化问答生成",
    "workflow.jev_score": "质量评审",
    "workflow.cot_generate": "风格化推理生成",
    "workflow.cot_native_joint": "原生思考与同次回答",
    "workflow.cot_rationale": "风格化推理前缀生成",
    "workflow.cot_native_answer": "原生推理续写答案",
    "workflow.cot_prefix_check": "推理前缀核验",
    "workflow.cot_self_check": "逐项证据自检",
    "workflow.cot_self_check_review": "独立证据核查",
    "workflow.cot_claim_check": "主张、单位与范围自检",
    "workflow.cot_claim_review": "独立主张核验",
    "workflow.cot_check_agent": "Agent 核查策略",
    "workflow.rationale_check": "推理正确性核验",
    "workflow.style_check": "风格符合度核验",
    "workflow.multiturn_user": "下一轮提问",
    "workflow.multiturn_assistant": "本轮回答",
    "workflow.multiturn_consistency": "整段一致性核验",
    "workflow.alternative": "短推理负例生成",
    "workflow.judge": "偏好一致性复核",
    "workflow.trim": "推理修剪执行",
    "workflow.trim_check": "语义保留核验",
    "workflow.trim_rules_check": "修剪规则核验",
    "workflow.package_review": "打包前 AI 评审",
    "workflow.review_score": "候选评分",
    "workflow.review_repair": "候选修正",
    "workflow.qa_director": "对话设计与逐轮指导",
    "workflow.question_brief_check": "提问简报资料隔离检查",
    "workflow.question_user": "无线索提问模板",
    "workflow.question_fit": "问题适配检查",
    "workflow.sft_answer": "按独立问题生成回答",
    "workflow.sft_directed": "按指导任务生成问答",
    "workflow.sft_directed_check": "问答规则与线索核验",
    "workflow.multiturn_directed_check": "整段问答规则核验",
    "workflow.preference_directed_check": "偏好优选契约检查",
    "workflow.preference_design_check": "负例类型核验",
    "workflow.cot_directed_check": "CoT 问答契约检查",
    "workflow.trim_directed_check": "修剪后问答契约检查",
}
_MAX_UPLOAD_BYTES = 128 * 1024


def _prompt_key(workspace: str, node: str, prompt_id: str) -> str:
    return f"workflow-node-prompt:{workspace}:{node}:{prompt_id}"


def _draft_prompt(workspace: str, key: str, prompt_id: str, default: str):
    draft = st.session_state.get(f"workflow-form-draft:{workspace}", {})
    body = draft.get(key, st.session_state.get(key, default))
    # Older workbenches persisted the entire default catalog in the draft,
    # including scoring instructions for incompatible response schemas.
    if body != default and is_builtin_node_prompt(prompt_id, body):
        return default
    return body


def _editable_prompts(node, source_mode, adaptive_followups, **settings):
    """Show continuation prompts in SFT while retaining their original storage keys."""
    owners = dict.fromkeys(active_node_prompt_ids(node, source_mode, **settings), node)
    if adaptive_followups and node == "sft":
        owners["workflow.reading_user"] = "multiturn"
        for prompt in active_node_prompt_ids("multiturn", source_mode, **settings):
            if prompt != "workflow.multiturn_user":
                owners.setdefault(prompt, "multiturn")
    return owners


def node_prompt_snapshot(workspace: str, nodes, source_mode: str, *, node_generation=None, package_review=None,
                         qa_director=None, cpt_processing=None, review_repair=None,
                         agent_trajectory_optimization=False, adaptive_followups=False) -> dict:
    """Submit only active overrides; inactive edits stay in the local draft."""
    result = {}
    reasoning_version = conversation_reasoning_snapshot(workspace)["version"]
    for node in nodes:
        for prompt_id, owner in _editable_prompts(node, source_mode, adaptive_followups, node_generation=node_generation,
                                                package_review=package_review, qa_director=qa_director, cpt_processing=cpt_processing, review_repair=review_repair,
                                                conversation_reasoning_version=reasoning_version,
                                                agent_trajectory_optimization=agent_trajectory_optimization).items():
            default = builtin_node_prompt(prompt_id, conversation_reasoning_version=reasoning_version)
            body = _draft_prompt(workspace, _prompt_key(workspace, owner, prompt_id), prompt_id, default)
            if body != default:
                result.setdefault(owner, {})[prompt_id] = body
    return result


def node_prompt_has_issue(configuration: dict) -> bool:
    return any(not isinstance(body, str) or not body.strip() or "\x00" in body
               or len(body) > MAX_NODE_PROMPT_CHARS
               for prompts in configuration.values() for body in prompts.values())


def _restore_prompt(workspace: str, node: str, prompt_id: str, save_field) -> None:
    key = _prompt_key(workspace, node, prompt_id)
    st.session_state[key] = builtin_node_prompt(
        prompt_id, conversation_reasoning_version=conversation_reasoning_snapshot(workspace)["version"])
    clear_prompt_template_selection(workspace, f"node:{node}:{prompt_id}")
    st.session_state.pop(f"workflow-node-prompt-upload-error:{workspace}:{node}:{prompt_id}", None)
    save_field(workspace, key)


def _import_prompt(workspace: str, node: str, prompt_id: str, save_field) -> None:
    prefix = f"{workspace}:{node}:{prompt_id}"
    error_key = f"workflow-node-prompt-upload-error:{prefix}"
    st.session_state.pop(error_key, None)
    uploaded = st.session_state.get(f"workflow-node-prompt-upload:{prefix}")
    if uploaded is None:
        return
    try:
        if Path(uploaded.name).suffix.casefold() not in {".txt", ".md"}:
            raise ValueError("请选择 TXT 或 Markdown 提示词文件。")
        raw = uploaded.getvalue()
        if len(raw) > _MAX_UPLOAD_BYTES:
            raise ValueError("节点提示词文件最多 128 KiB，请精简后重新上传。")
        body = raw.decode("utf-8-sig")
        if not body.strip() or "\x00" in body:
            raise ValueError("提示词文件为空或包含无效字符，请使用 UTF-8 文本。")
        if len(body) > MAX_NODE_PROMPT_CHARS:
            raise ValueError("节点提示词最多 32,768 字符，请精简后重新上传。")
    except UnicodeDecodeError:
        st.session_state[error_key] = "提示词文件需要 UTF-8 编码，请转换后重新上传。"
        return
    except (OSError, ValueError) as error:
        st.session_state[error_key] = str(error)
        return
    key = _prompt_key(workspace, node, prompt_id)
    st.session_state[key] = body
    save_field(workspace, key)


def _prompt_label(prompt_id: str, node: str, language: str, source_cleaning: bool = False, answer_mode=None,
                  conversation_reasoning_version=None) -> str:
    if prompt_id == "workflow.agent_trajectory_optimization":
        return "Trajectory flow and CoT optimization" if language == "en" else "轨迹流程与 CoT 优化"
    if prompt_id == "workflow.conversation_reasoning" and conversation_reasoning_version in {2, 3}:
        return translate_label("正文 CoT 补写", language)
    if node == "cot" and answer_mode == "faithful_restyle" and prompt_id == "workflow.cot_rationale":
        return "Faithful reasoning edit" if language == "en" else "推理保真改写"
    label = ({"workflow.cpt_clean": "资料清洗", "workflow.cpt_review": "资料保真核对"}.get(prompt_id)
             if node == "cpt" and source_cleaning else None)
    return translate_label(label or PROMPT_LABELS.get(prompt_id, prompt_id), language)


def render_node_prompts(node: str, source_mode: str, workspace: str, *, save_field,
                        node_generation=None, package_review=None, qa_director=None,
                        prompt_library=None, cpt_processing=None, review_repair=None,
                        source_cleaning=None, agent_trajectory_optimization=False, adaptive_followups=False) -> None:
    """Show the active processing prompt beside this node's model settings."""
    reasoning_version = conversation_reasoning_snapshot(workspace)["version"]
    owners = _editable_prompts(node, source_mode, adaptive_followups, node_generation=node_generation,
                                    package_review=package_review, qa_director=qa_director, cpt_processing=cpt_processing, review_repair=review_repair,
                                    conversation_reasoning_version=reasoning_version,
                                    agent_trajectory_optimization=agent_trajectory_optimization)
    prompts = tuple(owners)
    if not prompts:
        return
    language = st.session_state.get("ui_language", "zh")
    if source_cleaning is None:
        source_cleaning = st.session_state.get(f"workflow-node-scope:{workspace}", {}).get("source_cleaning", False)
    selection_key = f"workflow-node-prompt-selection:{workspace}:{node}"
    if st.session_state.get(selection_key) not in prompts:
        st.session_state[selection_key] = prompts[0]
    with st.container(key=f"workbench-node-prompts:{node}"):
        st.html('<p class="df-node-prompt-heading"><strong>'
                + html.escape(translate("节点提示词", language)) + '</strong></p>')
        st.caption("完整模板决定处理步骤与输出字段；风格指令补充表达要求，指导员指令设计互动与任务推进。开始运行后全部固定。")
        step, reset = st.columns([1.65, 1], gap="small", vertical_alignment="bottom")
        with step:
            prompt_id = st.selectbox("处理步骤", prompts, key=selection_key,
                                    format_func=lambda value: _prompt_label(value, node, language, source_cleaning,
                                        ((node_generation or {}).get(node) or {}).get("answer_mode"),
                                        conversation_reasoning_version=reasoning_version))
        node = owners[prompt_id]
        body_key = _prompt_key(workspace, node, prompt_id)
        default = builtin_node_prompt(prompt_id, conversation_reasoning_version=reasoning_version)
        st.session_state[body_key] = _draft_prompt(workspace, body_key, prompt_id, default)
        custom = st.session_state[body_key] != default
        with reset:
            st.button("恢复默认模板", key=f"workflow-node-prompt-reset:{workspace}:{node}:{prompt_id}",
                      disabled=not custom, width="stretch", on_click=_restore_prompt,
                      args=(workspace, node, prompt_id, save_field),
                      help="恢复当前步骤的内置模板，保留已保存的个人模板。")
        render_prompt_library(prompt_library, workspace, f"node:{node}:{prompt_id}",
                              fields={"text": body_key}, save_field=save_field,
                              label="我的提示词模板", save_label="保存提示词")
        wide = st.session_state.get(f"canvas-wide:setup-canvas:{workspace}", False)
        st.text_area("提示词正文", key=body_key, height=320 if wide else 164, max_chars=MAX_NODE_PROMPT_CHARS,
                     on_change=save_field, args=(workspace, body_key),
                     help="可直接编辑或导入完整指令；输入资料会自动附加。请保留本步骤要求的输出字段。")
        with st.popover("导入 TXT / Markdown", width="stretch"):
            st.file_uploader("导入当前步骤提示词", type=["txt", "md"], max_upload_size=1,
                             key=f"workflow-node-prompt-upload:{workspace}:{node}:{prompt_id}",
                             on_change=_import_prompt, args=(workspace, node, prompt_id, save_field),
                             help="UTF-8 文本，最多 128 KiB / 32,768 字符；导入后可继续编辑。")
        if error := st.session_state.get(f"workflow-node-prompt-upload-error:{workspace}:{node}:{prompt_id}"):
            st.error(error)
        st.caption("已自定义 · 仅当前步骤" if custom else "使用内置提示词 · 可直接编辑")
        if prompt_id == "workflow.conversation_reasoning" and reasoning_version in {2, 3} and custom:
            st.caption("自定义补写模板已保留；请使用 history、reasoning_hints 与 response_kind 输入并将 CoT 写在回复正文中，不再依赖原答案 assistant_response。"
                       if reasoning_version == 3 else
                       "自定义补写模板已保留；请使用 history 与 reasoning_hints 输入并将 CoT 写在回复正文中，不再依赖原答案 assistant_response。")
        from lib.presentation.streamlit.workflow_experience_controls import render_experience
        render_experience(workspace, prompt_id, save_field=save_field, prompt_library=prompt_library)


def render_run_node_prompts(node: str, recipe: dict, run_id: str) -> None:
    """Display the immutable prompt bodies that a started run actually uses."""
    if (node == "review" and recipe.get("agent_trajectory_optimization_version") == 1
            and set(recipe.get("targets", ())) == {"agent"}):
        return
    pinned = (recipe.get("node_prompt_templates") or {}).get(node, {})
    if not isinstance(pinned, dict) or not pinned:
        return
    mode = ("补全对话推理" if (recipe.get("conversation_reasoning") or {}).get("mode") == "fill_missing"
            else "多模态文档" if (recipe.get("document_parser") or {}).get("mode") == "vision"
            else "模型辅助文档" if (recipe.get("document_parser") or {}).get("mode") == "model"
            else "文档资料" if recipe.get("sources") else "开放需求")
    active = active_node_prompt_ids(node, mode, node_generation=recipe.get("node_generation"),
                                   package_review=recipe.get("package_review"), qa_director=recipe.get("qa_director"), cpt_processing=recipe.get("cpt_processing"), review_repair=recipe.get("review_repair"),
                                   conversation_reasoning_version=(recipe.get("conversation_reasoning") or {}).get("version"),
                                   agent_trajectory_optimization=recipe.get("agent_trajectory_optimization_version") == 1)
    legacy_design = (node == "preference" and recipe.get("preference_design_version") in {1, 2}
                     and recipe.get("preference_design_prompt_version") is None)
    if legacy_design:
        active = (*active, "workflow.preference_directed_check")
    prompts = {key: pinned[key] for key in active if key in pinned}
    if not prompts:
        return
    language = st.session_state.get("ui_language", "zh")
    st.html('<p class="df-node-prompt-heading"><strong>'
            + html.escape(translate("节点提示词", language)) + '</strong></p>')
    st.caption("本次任务已固定的提示词；复制为新草稿后可以修改。")
    prompt_id = st.selectbox("处理步骤", list(prompts),
                            key=f"workflow-run-prompt-selection:{run_id}:{node}",
                            format_func=lambda value: (translate_label("负例类型核验", language)
                                if legacy_design and value == "workflow.preference_directed_check" else
                                _prompt_label(value, node, language,
                                    recipe.get("version", 0) >= 19 and recipe.get("source_cleaning") is True,
                                    recipe.get("node_generation", {}).get(node, {}).get("answer_mode"),
                                    conversation_reasoning_version=(recipe.get("conversation_reasoning") or {}).get("version"))))
    st.text_area("提示词正文", value=prompts[prompt_id], height=164, disabled=True,
                 key=f"workflow-run-prompt-body:{run_id}:{node}:{prompt_id}")
    from lib.presentation.streamlit.workflow_experience_controls import render_pinned_experience
    render_pinned_experience(recipe, prompt_id, run_id)
