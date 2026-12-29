"""Workflow workbench. All durable state lives in the workspace, not the UI."""
from __future__ import annotations

from contextlib import nullcontext
from copy import deepcopy
import hashlib
import html
import json
import math
from pathlib import Path
import tempfile

import streamlit as st
from filelock import Timeout

from lib.application.workflow_service import WorkflowApplication
from lib.application.creation_draft_service import CreationDraftApplication
from lib.domain.creation_draft import CreationDraftConflict
from lib.domain.workflow_production import delivery_goals
from lib.domain.workflow_graph import execution_graph, uses_shared_source_cleaning
from lib.presentation.streamlit.i18n import UntranslatedText, translate, translate_label
from lib.presentation.streamlit.shared import format_task_time, page_header, section_heading
from lib.presentation.streamlit.task_catalog import stage_progress, status_label
from lib.presentation.streamlit.workflow_run_styles import workflow_run_styles
from lib.presentation.streamlit.workflow_stream_view import render_stream_output
from lib.presentation.streamlit.workflow_live_artifacts_view import render_live_artifacts
from lib.presentation.streamlit.workflow_preference_details import (
    preference_details_html, preference_route, selected_preferences,
)
from lib.presentation.streamlit.workflow_workbench_style import workbench_style
from lib.presentation.streamlit.workflow_launch import available_targets, render_task, repair_route_settings
from lib.domain.workflow_targets import TARGETS
from lib.domain.workflow_delivery import has_deliverable_results
from lib.domain.workflow_quality import text_issue
from lib.domain.human_augmentation import HUMAN_QA_TARGETS
from lib.domain.human_round_projection import project_feedback_branch
from lib.presentation.streamlit.model_scheduling_controls import render_run_scheduling
from lib.presentation.streamlit.workflow_reasoning_controls import REASONING_ERRORS, reasoning_summary
from lib.domain.workflow_production import MAX_PRODUCTION_GOAL
from lib.presentation.streamlit.workflow_production_settings import render_delivery_goal, review_coverage_hint, render_delivery_progress
from lib.domain.web_research import MAX_QUERIES, validate_web_research
from lib.domain.workflow_scale import MAX_CANDIDATES, MAX_CONCURRENCY, MAX_BATCH_SIZE, node_roles
from lib.domain.workflow_node_models import missing_bindings, supports_codex_review
from lib.domain.workflow_node_prompts import active_node_prompt_ids
from lib.presentation.streamlit.workflow_review_repair_settings import (
    builtin_document_review, document_review_setting, document_review_snapshot, review_repair_snapshot,
    codex_review_setting, render_review_repair_settings,
)
from lib.presentation.streamlit.workflow_package_review_settings import (
    package_review_snapshot, render_package_review_toggle, render_package_review_settings,
)
from lib.presentation.streamlit.workflow_director_settings import (
    director_has_issue, knowledge_edit_enabled, render_director_requirement,
    render_director_settings, render_director_rules, render_knowledge_edit, render_scene_lexicon, TYPE_LABELS,
)
from lib.presentation.streamlit.knowledge_memory_summary import render_knowledge_memory_summary
from lib.presentation.streamlit.docling_settings import docling_snapshot, docling_setup_issue, DOCLING_ERRORS
from lib.presentation.streamlit.workflow_canvas import canvas_spec, render_canvas, node_display_label
from lib.presentation.streamlit.workflow_node_settings import node_bindings, render_node_models, snapshot_available_bindings, render_document_parser, document_parser_mode
from lib.presentation.streamlit.workflow_agent_settings import (
    agent_optimization_snapshot, initialize_agent_processing, render_agent_processing,
)
from lib.presentation.streamlit.workflow_cpt_settings import cpt_processing_snapshot, render_cpt_settings, cpt_vision_unconfirmed
from lib.presentation.streamlit.workflow_preference_settings import render_preference_settings, preference_design_snapshot
from lib.presentation.streamlit.conversation_reasoning_controls import (
    REASONING_POLICY_LABELS, conversation_reasoning_snapshot, render_conversation_reasoning,
)
from lib.presentation.streamlit.workflow_generation_settings import (
    STYLE_LABELS, TRIM_LABELS, generation_snapshot, generation_issues, generation_summary, reasoning_route_description,
    render_generation_settings, render_generation_mode, generation_mode, integrate_cot_draft,
    render_trim_toggle, render_trim_settings, trim_snapshot, trim_has_issue,
)
from lib.presentation.streamlit.workflow_prompt_settings import (
    node_prompt_snapshot, node_prompt_has_issue, render_node_prompts, render_run_node_prompts,
)
from lib.presentation.streamlit.workflow_control_text_settings import (
    render_control_text_settings, control_text_snapshot,
)
from lib.presentation.streamlit.workflow_node_guide import render_node_guide


LABELS = {"queued": "待启动", "pending": "等待", "running": "执行中", "completed": "完成", "failed": "失败，可重试",
          "cancelled": "已停止", "needs_attention": "待处理", "skipped": "未选择"}
KNOWLEDGE_AGENT_ERRORS = frozenset({
    "duplicate_knowledge_agent_task", "knowledge_agent_tool_limit", "knowledge_context_result_too_large",
    "knowledge_agent_planning_timeout", "knowledge_agent_invalid_assistant", "knowledge_agent_invalid_tool_call",
    "knowledge_agent_context_exhausted", "knowledge_agent_observation_limit_reached",
})
TARGET_LABELS = {"cpt": "CPT 预训练语料", "sft": "SFT 指令对话", "agent": "Agent 轨迹",
                 "multiturn": "多轮对话 SFT",
                 "dpo": "DPO 偏好对", "rlaif": "RLAIF AI 反馈", "gsm8k": "模板算术题（GSM8K 格式）",
                 "cot": "CoT 可见推理", "orpo": "ORPO 偏好对"}
PRESETS = {
    "自动推荐": ("sft",),
    "问答与返修偏好": ("sft", "dpo"),
    "常用组合": ("cpt", "sft", "dpo"),
    "预训练语料": ("cpt",),
    "Agent 轨迹": ("agent",),
    "偏好对齐": ("sft", "orpo", "dpo", "rlaif"),
    "ORPO 数据生成": ("orpo",),
    "RLAIF 反馈数据": ("rlaif",),
    "数学推理": ("sft",),
    "自选目标": (),
}


def _preset_label(preset, workspace):
    language = st.session_state.get("ui_language", "zh")
    source = st.session_state.get(f"workflow-source-mode:{workspace}")
    qa_label = {"开放需求": "开放式问答", "知识库检索": "知识库问答",
                "Agent 上下文": "导入已有对话"}.get(source, "文档与图像问答")
    label = translate_label({"自动推荐": qa_label, "常用组合": "语料、问答与偏好",
                             "自选目标": "自定义流程"}.get(preset, preset), language)
    key = f"workflow-targets:{workspace}:{preset}"
    selected = st.session_state.get(key, st.session_state.get(f"workflow-form-draft:{workspace}", {}).get(key))
    if preset != "自选目标" and isinstance(selected, list) and set(selected) != set(PRESETS[preset]):
        label += " (adjusted)" if language == "en" else "（已调整）"
    return label


def _select_setup_node(key: str, node: str, tab: str = "settings", prompt_id: str | None = None) -> None:
    """Open the actual node form at the field group that can fix an issue."""
    st.session_state[key] = node
    workspace = key.removeprefix("workflow-setup-node:")
    st.session_state[f"canvas-open:setup-canvas:{workspace}"] = True
    serial_key = f"workflow-setup-reveal-sequence:{workspace}"
    serial = st.session_state.get(serial_key, 0) + 1
    st.session_state[serial_key] = serial
    st.session_state[f"workflow-setup-reveal:{workspace}"] = {"node": node, "serial": serial}
    language = st.session_state.get("ui_language", "zh")
    st.session_state[f"workflow-node-tabs:{workspace}:{node}"] = _node_tab_label(tab, language)
    if prompt_id is not None:
        st.session_state[f"workflow-node-prompt-selection:{workspace}:{node}"] = prompt_id


def _render_setup_issue(workspace: str, node: str, message: str, *, kind: str,
                        tab: str = "settings", prompt_id: str | None = None,
                        full_label: bool = False) -> None:
    """Use one keyboard-accessible warning button instead of a passive banner."""
    language = st.session_state.get("ui_language", "zh")
    label = translate_label(message, language)
    if not full_label:
        label = translate_label(node_display_label(node, GRAPH_LABELS, generation_snapshot(workspace, (node,))), language) + " · " + label
    with st.container(key=f"workflow-config-issue:{workspace}:{kind}:{node}"):
        st.button(UntranslatedText(label), key=f"workflow-config-fix:{workspace}:{kind}:{node}",
                  icon=":material/error_outline:", width="stretch",
                  on_click=_select_setup_node,
                  args=(f"workflow-setup-node:{workspace}", node, tab, prompt_id))


def _node_tab_label(tab: str, language: str) -> str:
    if tab == "control_text":
        return "Output rules" if language == "en" else "输出适配"
    if tab == "guide":
        return "Guide" if language == "en" else "使用说明"
    return translate_label("提示词与风格" if tab == "prompts" else "节点设置", language)


def _setup_node_tabs(workspace: str, node: str, *, has_prompts=True):
    """Keep the active native tab controllable and valid after language changes."""
    language = st.session_state.get("ui_language", "zh")
    names = ["settings", *(["prompts"] if has_prompts else []),
             *(["control_text"] if node in {"sft", "multiturn", "cot"} else []), "guide"]
    labels = [_node_tab_label(name, language) for name in names]
    key = f"workflow-node-tabs:{workspace}:{node}"
    previous = st.session_state.get(key)
    if previous not in labels:
        selected = next((name for name in names if previous in {
            _node_tab_label(name, "zh"), _node_tab_label(name, "en")}), "settings")
        st.session_state[key] = _node_tab_label(selected, language)
    return dict(zip(names, st.tabs([UntranslatedText(label) for label in labels], key=key, on_change="rerun")))


def _change_source_mode(workspace, key):
    _save_draft_value(workspace, key)
    st.session_state[f"workflow-setup-node:{workspace}"] = "ingest"


def _choose_source_mode(workspace: str, mode: str) -> None:
    key = f"workflow-source-mode:{workspace}"
    st.session_state[key] = mode
    _change_source_mode(workspace, key)


def _save_sft_output_style(workspace: str) -> None:
    key = f"workflow-sft-output-style:{workspace}"
    value = st.session_state.get(key)
    if value in {"separated", "drop"}:
        st.session_state[f"workflow-sft-output-style-draft:{workspace}"] = value
        _save_draft_value(workspace, key)


def _workflow_error(error) -> str:
    if str(error).startswith(("zhouyi_invalid_heading:", "zhouyi_inconsistent_heading:", "zhouyi_inconsistent_lines:")):
        return f"《周易》第 {str(error).split(':')[-1]} 卦的标题、上下卦或爻位与底本格式不符，请核对原文。"
    if str(error) in {"KeyError", "TypeError", "AttributeError", "AssertionError"}:
        return "工作流内部处理出错，已保留断点。请查看所选节点的运行日志，修复后重试。"
    if str(error) in REASONING_ERRORS:
        return REASONING_ERRORS[str(error)]
    if str(error) in DOCLING_ERRORS:
        return DOCLING_ERRORS[str(error)]
    if str(error).startswith("document_docling_"):
        return "Docling 本地解析未完成。请检查输入节点中的模型目录、PDF 与 OCR 设置；已有解析缓存会保留。"
    if str(error).startswith("knowledge_agent_archive_"):
        return "指导员历史档案未通过读取校验。请保留任务与缓存，检查本机存储后从断点重试。"
    if type(error).__name__ == "BudgetExceeded":
        error = "BudgetExceeded"
    if str(error).startswith("latex_") and str(error) not in {"latex_external_dependencies", "latex_unsupported_syntax"}:
        return "LaTeX 结构不完整，请检查文档环境、公式、表格和括号。"
    return {
        "zhouyi_incomplete_chapters": "请选择含六十四卦及五篇附文的完整《周易》底本。",
        "zhouyi_duplicate_hexagram": "底本包含重复的卦名或卦象，请核对六十四卦。",
        "document_branch_requires_reviewed_knowledge_sft": "此分支需要一份 TXT 或 Markdown 底本和自动评审的原生知识问答 SFT。",
        "document_branch_requires_text_source": "此分支每次使用一份 UTF-8 编码的 TXT 或 Markdown 底本。",
        "unknown_document_branch": "当前分支不可用，请检查插件或改选其他分支。",
        "invalid_document_branch": "请检查分支名称和随机种子。",
        "document_branch_version_unavailable": "当前安装的分支版本与任务不一致，请恢复原版本。",
        "document_embeddings_unavailable": "此分支需要本地向量模型。请安装 requirements-reasoning-bank.txt 中的依赖并缓存多语种 MiniLM，确认 SHUJIAN_DOCUMENT_EMBEDDINGS 未关闭后重启工作台。",
        "arithmetic_registry_missing": "本机算术查重登记库缺失，已停止新增题目。请保留任务记录，恢复同一数据目录的登记库备份后重试。",
        "arithmetic_registry_integrity_error": "本机算术查重登记库校验失败，已停止新增题目。请保留现有文件，从备份恢复登记库后重试；不要删除登记库重新生成。",
        "arithmetic_registry_invalid_path": "算术查重登记库路径是链接，无法使用。请恢复本机数据目录中的实际登记库文件后重试。",
        "arithmetic_history_invalid": "历史算术记录无法读取或核验未通过，已停止新增题目。请保留历史结果，检查并恢复相关记录后重试。",
        "arithmetic_history_changed": "查重期间历史算术记录发生变化。请等待旧任务完成或停止后，再从断点重试。",
        "arithmetic_legacy_run_active": "旧版算术任务仍在运行。请先完成或停止旧任务，再继续本次生成。",
        "arithmetic_legacy_run_requires_migration": "旧版算术任务无法在新查重登记库启用后继续新增题目。请保留已有结果，使用“复制配置并修改”创建新任务。",
        "invalid_arithmetic_run_id": "算术任务编号无效。请保留任务文件，检查任务记录后重试。",
        "invalid_arithmetic_ordinal": "算术题目断点编号无效。请保留任务文件，检查断点记录后重试。",
        "invalid_arithmetic_theme": "算术题目主题格式无效。请在新任务中填写文字主题，或留空使用默认主题。",
        "invalid_arithmetic_history_source": "历史算术来源标识无效。请保留历史文件，检查任务记录后重试。",
        "rlaif_generation_requires_ai_review": "RLAIF 需要 AI 评分与评语。请在评分与修正节点选择自动模式；人工审核可在生成后进行。",
        "manual_rlaif_change_requires_ai_review": "修改后的 RLAIF 候选需要 AI 重新评分，不能沿用原来的 AI 标签。请切换自动评分与修正。",
        "manual_review_required": "等待人工评分与修正。",
        "condition_support_pending_review": "评审依据尚未核清，原稿已保留。请先复核条件与来源，再决定是否修正。",
        "reasoning_agent_incomplete": "核查会话尚未完成，正文与已取得的证据已保留。请打开样本报告检查未完成项，再补充来源或核查指令；尚不判定正文有误。",
        "manual_review_score_required": "请填写人工评分，再提交内容修正。",
        "manual_review_rejected": "人工评分或结论未达到通过要求，此版本保留在待处理结果中。",
        "manual_review_patch_target_mismatch": "修正内容与当前训练类型不一致，请保留该类型要求的字段。",
        "manual_review_messages_target_mismatch": "当前训练类型不使用对话消息，请编辑对应的语料、问题或答案字段。",
        "review_repair_exhausted": "修正次数已达到上限，候选仍未通过。请检查结果并补充具体意见。",
        "review_repair_content_unavailable": "候选缺少可评分的内容，请检查结果字段后再修正。",
        "review_repair_invalid_schema": "修正模型返回的内容格式无效，未替换原候选。请检查修正提示词的输出要求。",
        "review_repair_invalid_preference": "偏好对缺少有效的问题、优选答案或对照答案，请补全后重新评分。",
        "review_repair_invalid_question": "问题内容无效，请修正问题后重新评分。",
        "review_repair_tool_facts_changed": "修正改变了已验证的工具事实，已阻止导出。请保留原工具调用与结果。",
        "review_repair_source_quotes_missing": "修正没有提供有效的原文依据，已阻止导出。请检查来源与修正提示词。",
        "review_repair_source_evidence_unavailable": "候选的原始来源依据暂不可读取，已停止修正。请检查来源记录。",
        "review_repair_inputs_too_large": "本次修正内容过大，请减少候选数量或精简内容。",
        "invalid_review_repair": "评分与修正配置无效，请检查方式、通过分数和修正次数。",
        "codex_review_requires_local_qwen4": "Codex CLI 评审仅支持原生文本 SFT。请为评审节点选择本机 Strata 的 Qwen4，并确认工具调用能力。",
        "invalid_repair_inputs": "修正候选无效，请从原结果重新打开评分与修正。",
        "invalid_production": "生产计划配置无效，请检查期望数量与运行方式。",
        "invalid_production_goals": "期望数量应为每类 1 到 1,000,000 条。",
        "invalid_production_limits": "生产限制无效，请检查数量、轮数与停止条件。",
        "budget_exhausted": "此任务曾被旧版本的本地预算限制停止。该限制已取消，可从保存的断点继续；这不表示模型服务账户余额不足。",
        "BudgetExceeded": "此任务曾被旧版本的本地预算限制停止。该限制已取消，可从保存的断点继续；这不表示模型服务账户余额不足。",
        "service_authentication_failed": "模型服务鉴权失败，请检查本机凭据后继续。",
        "service_permission_denied": "模型服务拒绝访问，请检查账号权限后继续。",
        "service_model_or_endpoint_missing": "模型或接口不存在，请检查节点连接。",
        "service_quota_exhausted": "模型服务返回额度不足。请前往对应服务平台充值或调整账户额度，再从断点继续。",
        "service_request_rejected": "模型服务拒绝了请求，请检查节点模型与参数。",
        "service_rate_limited": "模型服务持续限流，当前样本已隔离或任务已暂停。",
        "service_unavailable": "模型服务暂时不可用，已保留断点。",
        "service_temporarily_unavailable": "模型服务暂时不可用，已保留断点。",
        "service_timeout": "模型请求超时，已保留断点。",
        "service_connection_failed": "模型连接失败，已保留断点。",
        "model_request_failed": "模型调用未能完成，请检查服务后从断点继续。",
        "director_audit_incomplete": "指导员统计不完整，已停止打包。请保留任务与断点，检查指导员运行记录后重试。",
        "model_request_queue_timeout": "等待模型共享额度超时，已保留断点。请在节点检查并发上限、排队时长和其他运行任务后继续。",
        "invalid_model_scheduler_state": "共享调度记录无法读取，已停止后续请求。请检查本机存储后从断点继续。",
        "human_augmentation_requires_director": "人工增强的生成流程需要指导模型，请检查工作流中的对话指导员配置。",
        "human_augmentation_requires_qa_sources": "仅用人工问答设计时，请选择对话或偏好目标；CPT 等目标需要真实来源。",
        "invalid_human_augmentation_seeds": "人工设计尚未完成，请在工作室填写问题与参考答案。",
        "invalid_human_augmentation_text": "人工设计含空文本、无效内容或超过大小限制，请在工作室修正。",
        "duplicate_human_augmentation_seed": "人工设计重复，请合并重复项后继续。",
        "human_augmentation_size_limit": "人工设计总量过大，请减少到 200 项以内，并精简设计文本。",
        "human_augmentation_context_too_small": "人工设计超出指导员上下文，请增加节点上下文上限或精简设计。",
        "human_augmentation_snapshot_changed": "人工设计快照已改变，请保留任务文件并复制配置后新建任务。",
        "human_augmentation_design_rejected": "候选未保留人工问题、答案或设计要求，已隔离。",
        "human_augmentation_review_missing": "人工设计评审证据缺失，已阻止导出，请检查评审节点。",
        "human_augmentation_review_mismatch": "人工评审证据与当前内容不匹配，已阻止导出。",
        "human_session_source_changed": "来源文件已变化，已停止回流。请保留原结果，并检查本机工作文件。",
        "human_session_source_evidence_unavailable": "原结果缺少可核对的来源证据，暂不能回流。请检查原任务记录。",
        "human_session_feedback_changed": "修正意见记录已变化，请刷新工作状态后重新提交。",
        "human_session_revision_not_authorized": "回流版本与当前工作不匹配，已停止处理。请从结果列表重新选择。",
        "human_session_round_cancelled": "本轮已停止。已有结果保留，可以提交新的设计。",
        "human_session_feedback_not_available": "修正意见已使用或暂不可读取，请重新选择结果后提交意见。",
        "human_session_request_conflict": "这次提交与已有轮次不一致，请刷新工作状态后继续。",
        "invalid_human_revision_context": "回流上下文无效，请从原结果重新提交修正意见。",
        "human_revision_feedback_not_applied": "修正意见未落实，已隔离此版本。请检查结果后补充更具体的意见。",
        "production_integrity_error": "生产断点校验失败，请保留任务文件并检查存储。",
        "production_review_integrity_error": "评审断点校验失败，请保留任务文件并检查存储。",
        "production_round_integrity_error": "生产断点校验失败，请保留任务文件并检查存储。",
        "invalid_package_review": "AI 评审配置无效，请检查评审节点的范围与参数。",
        "invalid_qa_director": "对话指导员配置无效，请检查指导方式与指令。",
        "duplicate_knowledge_agent_task": "此指导任务与同一知识集合中已登记的任务重复，已隔离。请检查资料或调整指导员节点的设计要求。",
        "knowledge_agent_tool_limit": "指导员工具调用达到本轮上限，或当前模式不允许工具。请检查节点的上下文、工具设置与资料范围。",
        "knowledge_agent_observation_limit_reached": "指导员完成本轮资料读取后仍需更多依据，已保留读取记录。请检查指导员节点的资料范围与要求，再从断点重试；这不代表资料已耗尽。",
        "knowledge_context_result_too_large": "资料或历史工具返回的内容超出指导员上下文容量。请缩小资料范围，或调整节点的上下文与工具设置。",
        "knowledge_agent_planning_timeout": "等待同一指导员会话的规划超时。请检查并行任务，或在指导员节点改用按批独立上下文。",
        "knowledge_agent_invalid_assistant": "指导员未返回有效的助手消息。请检查节点模型接口与工具支持后重试。",
        "knowledge_agent_invalid_tool_call": "指导员返回的工具调用格式无效。请检查节点模型的工具支持与提示词后重试。",
        "knowledge_agent_context_exhausted": "移出旧完整轮次后，本轮思考与工具记录仍占满指导员上下文，已在下次请求前停止。请扩大节点上下文，或减少每批任务数、单次输出上限。",
        "invalid_qa_director_planning_mode": "指导方式无效，请在指导员节点重新选择。",
        "invalid_qa_director_learning_goal": "训练用途无效，请在指导员节点重新选择。",
        "invalid_qa_director_learning_goal_mix": "资料问答概率无效，请在指导员节点设为 0% 到 100%。",
        "qa_director_learning_goal_mix_requires_mixed": "概率分支需要混合生成，请在指导员节点选择知识问答与资料问答穿插生成。",
        "invalid_qa_learning_goal_routing_input": "任务的问答分支配置不完整，请保留记录并重新载入原任务。",
        "invalid_qa_learning_goal_routing_receipt": "样本分支与固定任务不一致，请从原父任务恢复，不要手动修改任务记录。",
        "qa_learning_goal_mix_incompatible_parents": "所选父任务使用不同的分支配置，请按父任务分别返工。",
        "invalid_qa_director_learning_goal_weights": "资料阅读需要至少一种有效的线索类型，请调整指导员节点的配比。",
        "invalid_qa_director_user_languages": "请在指导员节点至少选择中文或英文一种用户语言。",
        "invalid_scene_lexicon": "请检查指导员的情景词库，填写 1 到 128 条不同的提示，每条最多 80 字。",
        "invalid_qa_director_language_offset": "用户语言调度记录无效，请保留任务记录并复制配置后新建任务。",
        "invalid_dialogue_design": "对话设计缺少有效目标或字段，请检查指导员提示词。",
        "invalid_qa_director_skip": "指导员返回了无效的跳过说明，请检查节点提示词。",
        "invalid_dialogue_step": "后续互动计划无效，已保留成功轮次；请检查指导员提示词。",
        "dialogue_step_stopped_before_multiturn": "对话未形成完整多轮，已隔离该候选，不补写无效轮次。",
        "invalid_qa_director_batch_size": "每批指导任务数应为 1 到 50，请调整指导员节点。",
        "invalid_qa_director_history_limit": "相似历史参考数应为 0 到 20，请调整指导员节点。",
        "invalid_qa_director_type_weights": "题型配比应为 0 到 100，请按当前训练用途保留有效题型。",
        "invalid_qa_director_rules": "指导员规则不能为空或含无效字符，且每项最多 12,000 字符。",
        "invalid_qa_director_schedule": "指导员无法分配本批题型，请检查题型配比或复制配置后新建任务。",
        "qa_director_requires_qa_target": "请先选择对话或偏好训练目标，再开启对话指导员。",
        "invalid_qa_director_plan": "指导员返回的任务不符合本次规则，请重试当前批次。",
        "invalid_qa_director_batch": "指导员返回的任务数量或结构无效，请重试当前批次。",
        "invalid_qa_director_task": "指导员任务字段无效，请检查节点提示词后重试。",
        "invalid_question_separation": "问答角色配置无效，请复制配置并检查指导员节点后新建任务。",
        "invalid_question_brief": "无线索提问简报格式无效，请检查指导员提示词后重试。",
        "invalid_question_brief_assessment": "提问简报的资料隔离检查未返回有效结果，已阻止提问调用。请检查指导员节点的简报检查模板。",
        "question_brief_contains_private_source": "无线索提问简报含内部资料，已阻止传给提问模型。请检查指导员提示词后重试。",
        "private_context_in_question_request": "提问请求包含私有上下文，已阻止调用。请保留任务记录并检查指导员节点。",
        "invalid_visible_dialogue": "实际对话的角色或内容无效，请检查问题与对话来源后重试。",
        "invalid_question_output": "提问模型未返回有效的用户消息，已隔离该候选。请检查提问模板或输出上限。",
        "invalid_question_assessment": "问题适配检查没有返回有效结果，已隔离该候选。请检查指导员的问题适配模板。",
        "question_not_suitable": "独立问题与可用资料不匹配，已隔离该候选。请调整指导员简报或提问规则。",
        "qa_director_type_mismatch": "指导员返回的题型与本批分配不符，请调整指导员提示词后新建任务。",
        "qa_director_id_mismatch": "指导员返回的任务标识与来源不符，请检查指导员提示词并保留任务记录。",
        "qa_director_batch_id_mismatch": "指导员返回了重复或不匹配的任务标识，请调整指导员提示词后新建任务。",
        "invalid_qa_director_answer_policy": "指导员返回了不支持的回答策略，请检查指导员提示词要求的输出字段。",
        "qa_director_closed_book_contract": "无线索任务包含了可见资料，请调整指导员提示词，或选择有线索题型。",
        "qa_director_visible_evidence_required": "本题型缺少必要的可见线索，请补充来源资料或调整指导员提示词。",
        "qa_director_clean_source_required": "指导员需要合格的清洗资料，请检查 CPT 语料处理节点。",
        "source_context_model_capacity_too_small": "节点上下文容量不足，无法容纳清洗资料包和本次输出。请提高上下文上限或减小单次输出上限。",
        "source_context_pack_missing": "可复用清洗资料包缺失，请检查 CPT 语料处理节点后重试。",
        "source_context_pack_invalid": "可复用清洗资料包无法读取，请检查 CPT 语料处理节点并保留任务记录。",
        "source_context_pack_changed": "已保存清洗资料包发生变化。请检查 CPT 语料处理节点，并复制配置新建任务。",
        "source_context_requires_accepted_clean_text": "资料包需要核对合格的清洗正文，请检查 CPT 语料处理节点中的隔离原因。",
        "invalid_qa_director_evidence": "指导员返回的证据格式无效，请检查来源资料与指导员提示词。",
        "qa_director_multiple_evidence_required": "多线索任务需要至少两段不同的来源证据，请补充资料或调整题型配比。",
        "qa_director_recorded_conversation_changed": "已有对话不应交由指导员改写，请保留任务记录并复制配置后新建任务。",
        "invalid_qa_director_judge_schema": "契约评审没有返回有效结果，请检查评审提示词后重试。",
        "qa_director_context_too_small": "指导员上下文不足，请减小每批任务数或精简规则和提示词。",
        "qa_director_visible_context_not_in_source": "可见线索不在本次来源中，已阻止使用虚构资料。",
        "qa_director_evidence_not_in_source": "指导任务的引文无法在来源中找到，请重试当前批次。",
        "qa_director_evidence_not_visible": "所需证据没有加入样本的可见线索，请重试当前批次。",
        "qa_history_question_required": "历史问答缺少有效问题，请检查指导员任务与本机历史记录。",
        "qa_history_question_too_long": "历史问答的问题过长，请精简指导员的问题生成要求。",
        "qa_history_dimension_too_long": "历史问答的题型或策略字段过长，请检查指导员返回格式。",
        "qa_history_sample_id_required": "历史问答缺少有效样本标识，请保留任务记录并重新运行。",
        "qa_history_sample_id_conflict": "样本标识对应的历史问答已发生变化，请保留任务记录并新建任务。",
        "qa_history_dialogue_design_invalid": "历史互动的目标或意图无效，请检查指导员输出并保留任务记录。",
        "package_review_checkpoint_mismatch": "打包评审检查点与当前样本不一致，请保留任务记录并重新运行。",
        "web_search_not_configured": "网页检索服务未配置。设置检索密钥后可从断点重试。",
        "web_search_provider_error": "网页检索服务暂不可用。可从断点重试本次任务。",
        "web_search_no_safe_results": "没有找到可用的公开检索结果。可重试，或复制配置后调整检索词。",
        "web_search_connection_invalid": "本机检索连接无法读取。请检查本机存储后重新保存连接。",
        "model_stream_interrupted": "模型输出连接中断。可重试当前样本，已完成样本保留断点。",
        "model_stream_idle_timeout": "模型长时间没有返回文字或推理，已中断等待。请检查上游服务后从断点重试，已完成结果保留。",
        "model_stream_incomplete": "模型输出未完整结束。可重试，或复制配置后检查节点输出上限。",
        "model_stream_invalid_event": "模型返回的流式内容无效。请检查模型服务后重试。",
        "model_stream_storage_invalid": "实时输出缓存无法安全读写。请检查本机存储后重试。",
        "invalid_task_plan_duplicate_normalized_task": "规划批次包含重复任务，请重试当前批次。",
        "invalid_task_plan_task_too_long": "规划任务过长，请重试当前批次生成简洁任务。",
        "invalid_task_plan_wrong_task_count": "规划批次的任务数量不符，请重试当前批次。",
        "invalid_task_plan_empty_text": "规划批次包含空任务，请重试当前批次。",
        "invalid_task_plan_potential_secret": "规划批次可能包含密钥，已阻止继续生成。",
        "invalid_task_plan_potential_personal_data": "规划批次可能包含个人信息，已阻止继续生成。",
        "invalid_task_plan_invalid_encoding": "规划批次包含无效文本，请重试当前批次。",
        "model_context_window_exceeded": "输入超出节点设置的上下文窗口。请缩小单次输入，或新建任务调整节点限制。",
        "model_reasoning_prefill_unsupported": "原生推理续写需要官方 DeepSeek Chat 接口。请打开 CoT 节点检查连接或答案生成方式。",
        "model_reasoning_prefill_thinking_disabled": "原生推理续写需要开启模型思考。请打开 CoT 节点调整模型思考设置。",
        "model_reasoning_prefill_rejected": "上游拒绝了原生推理前缀。已保存已完成的推理，请在 CoT 节点检查模型与接口支持。",
        "model_reasoning_prefill_transport_unsupported": "当前模型客户端不支持原生推理续写。请检查 CoT 节点的模型连接。",
        "native_prefill_invalid_answer": "原生续写未返回完整答案。推理前缀已保存，可从当前任务重试。",
        "native_prefill_receipt_missing": "原生续写回执校验失败，候选未发布。请打开 CoT 节点查看失败详情。",
        "native_regeneration_reasoning_depth_control_mismatch": "当前推理深度与已封存样本的训练输入不一致。同任务返工不会修改用户或系统输入，请恢复原档位，或从新生成创建样本。",
        "reasoning_depth_input_control_mismatch": "当前推理深度与已封存样本的训练输入不一致。同任务返工不会修改用户或系统输入，请恢复原档位，或从新生成创建样本。",
        "reasoning_depth_history_control_mismatch": "历史对话已包含助手回复，不能通过修改开头的深度指令重新标注旧回复。请沿用历史原档位，或新建对话后重新生成。",
        "model_reasoning_prefill_tools_unsupported": "DeepSeek 前缀接口不支持实际工具对话。请在 CoT 节点选择同次生成，保留原工具记录。",
        "max_output_tokens_exceeds_context_window": "单次输出上限必须小于上下文窗口。请新建任务调整节点限制。",
        "workflow_node_service_not_configured": "节点选择的模型服务已不可用。请在该节点重新选择服务。",
        "workflow_endpoint_url_or_protocol_invalid": "模型服务地址或接口格式无效。请检查服务连接后重试。",
        "workflow_endpoint_models_invalid": "模型服务的模型列表无效。请检查服务连接后重试。",
        "workflow_endpoint_credential_ref_invalid": "模型服务的密钥引用无效。请在服务连接中填写环境变量名。",
        "model_budget_prices_required": "本地费用单价不再是运行前提，可从保存的断点继续。",
        "workflow_endpoint_pin_invalid": "本次任务的模型配置快照无效。请新建任务。",
        "workflow_endpoint_changed_create_new_run": "模型服务配置已改变。为避免任务使用不同服务，请新建任务。",
        "document_model_vision_not_confirmed": "模型尚未确认图片输入能力，请在输入节点核实并保存确认。",
        "visual_sft_vision_required": "图文问答需要支持图片输入的模型。请在相关节点核实并保存图片能力。",
        "invalid_visual_source": "配图缺失或校验失败，请检查本次任务的图片文件。",
        "invalid_document_images": "图片引用无效，请检查本次任务的来源记录。",
        "visual_sft_user_message_missing": "图文问答缺少用户消息，请检查本次任务的对话记录。",
        "visual_repair_parent_changed": "原任务的图文配置校验失败，请重新选择返工样本。",
        "visual_repair_incompatible_parents": "所选任务的图片解析配置不同，请分开返工。",
        "training_image_binding_mismatch": "样本配图与来源不一致，请检查本次任务的来源记录。",
        "training_image_placeholder_mismatch": "首轮提问的图片标记与配图数量不符，请检查样本。",
        "invalid_training_image_reference": "图片引用无效，请检查本次任务的来源记录。",
        "invalid_training_image_record": "图文样本结构无效，请检查本次任务的对话记录。",
        "document_vision_model_required": "请在输入节点选择多模态识别模型。",
        "document_text_model_required": "请在输入节点选择文档解析模型。",
        "document_text_requires_document_sources": "模型辅助解析需要文字文档；图片请使用多模态识别。",
        "document_text_requires_vision": "此页没有可读文字层，请在输入节点选择多模态识别。",
        "document_pdf_parse_failed": "PDF 解析失败，请检查文件是否完整或改用多模态识别。",
        "document_docx_parse_failed": "DOCX 无法读取，已隔离该文件，其余来源继续处理。请检查文件后重新导入。",
        "document_pdf_encrypted": "PDF 已加密，请上传可读取的文档。",
        "invalid_document_parse_schema": "模型解析结果结构不完整，此段已隔离。",
        "document_parse_uncertain": "模型无法确定该段的完整内容，请核对原文或使用多模态识别。",
        "invalid_cpt_processing": "CPT 清洗配置无效，请检查 CPT 节点。",
        "cpt_visual_review_model_required": "请在 CPT 节点选择并确认支持图片输入的评审模型。",
        "cpt_visual_review_requires_documents": "多模态原文评审需要上传文档或图片。",
        "cpt_visual_source_unavailable": "原始页图不可用，此段已隔离，请检查输入解析方式。",
        "cpt_clean_uncertain": "CPT 清洗存在不确定内容，此段已隔离。",
        "cpt_source_review_rejected": "CPT 原文核对未通过，此段已隔离。",
        "invalid_cpt_clean_schema": "CPT 清洗返回结构无效，请检查清洗提示词或模型。",
        "invalid_cpt_review_schema": "CPT 评审返回结构无效，请检查评审提示词或模型。",
        "document_source_image_changed": "原页图与解析记录不一致，请检查任务输入。",
        "document_source_page_invalid": "文档来源页码无效，请检查任务输入。",
        "latex_external_dependencies": "LaTeX 引用了外部文件；请先合并正文与参考文献，或上传包含图表的 PDF。不会读取本机引用路径。",
        "latex_unsupported_syntax": "LaTeX 修改了字符解析规则，无法安全提取。请上传整理后的源文档或 PDF。",
        "document_image_requires_vision_parser": "图片需要多模态识别，请在输入节点配置模型。",
        "document_vision_requires_document_sources": "多模态识别需要文档或图片来源。",
        "document_pdf_renderer_unavailable": "PDF 页面识别组件不可用，请重新安装项目依赖。",
        "document_vision_page_limit": "单份文档最多识别 200 页或图片，请先拆分文件。",
        "document_image_too_large": "图片尺寸过大，请缩小后重新上传。",
        "invalid_document_image": "图片无法读取，请检查格式后重新上传。",
        "document_pdf_page_invalid": "PDF 页面尺寸无效，请检查文件。",
        "document_docx_expansion_limit": "DOCX 展开内容过大，请先拆分文件。",
        "document_external_image_unsupported": "DOCX 包含外部图片，请将图片嵌入文件后再上传。",
        "invalid_node_generation": "生成风格配置无效，请检查所选节点的附加指令。",
        "invalid_reasoning_trim": "推理链修剪配置无效，请检查修剪节点的模板与指令。",
        "reasoning_trim_requires_reasoning_target": "请先选择 SFT 或 CoT 目标，再开启推理链修剪。",
        "invalid_style_judge_schema": "核验模型未返回有效评分。可从断点重试，或新建任务调整节点模型。",
        "model_visible_output_missing": "模型只返回推理通道，未返回所需的答案正文。请检查模型输出设置后重试。",
        "cot_sft_lineage_mismatch": "推理结果与上游样本未能对应，请检查 CoT 节点后重试。",
        "invalid_node_prompts": "节点提示词配置无效，请检查对应节点的处理步骤。",
        "invalid_node_prompt_id": "节点提示词与处理步骤不匹配，请重新选择或恢复内置提示词。",
        "invalid_node_prompt_text": "节点提示词正文无效，请填写有效文本或恢复内置提示词。",
        "invalid_node_prompt_snapshot": "本次任务的提示词快照无效，请复制配置后新建任务。",
        "invalid_agent_experience_snapshot": "本次任务的长期经验快照校验失败，请复制配置后检查节点经验。",
        "invalid_agent_experience": "长期经验内容无效，请打开节点提示词检查或恢复默认。",
    }.get(str(error), str(error))


def _missing_budget_prices(nodes, source_mode, bindings, endpoints, budget, *, node_generation=None, package_review=None, cpt_processing=None, review_repair=None):
    """Compatibility for callers predating the removal of local cost limits."""
    return []


ICONS = {"pending": "○", "queued": "○", "running": "◉", "completed": "✓", "failed": "!", "cancelled": "■", "skipped": "—"}
STAGE_STATUS = {"pending": "待处理", "queued": "待启动", "running": "执行中", "completed": "已完成",
                "failed": "失败", "cancelled": "已停止", "skipped": "已跳过"}


def _stage_configuration(key, recipe, state):
    targets = recipe.get("targets", [])
    if key == "review" and recipe.get("agent_trajectory_optimization_version") == 1 and set(targets) == {"agent"}:
        return {"检查方式": "程序一致性核对", "检查范围": "最终答案、工具参数、返回和顺序与原轨迹一致",
                "模型请求": "不调用独立评审模型；不代表任务已独立验证"}
    if key == "ingest":
        details = {"来源": [UntranslatedText(row.get("name", row.get("file", "未知来源"))) for row in recipe.get("sources", [])] or ["开放需求"],
                "最大处理单元": recipe.get("max_units"), "分块目标字符数": recipe.get("chunk_chars"),
                "隐私与结构规则": "疑似密钥、无效结构和超长单元进入隔离"}
        if recipe.get("open_qa"):
            details["已确认事实"] = UntranslatedText(recipe["open_qa"]["facts"])
        policy = recipe.get("conversation_reasoning")
        if policy:
            details["缺失推理处理"] = REASONING_POLICY_LABELS[policy["mode"]]
        binding = recipe.get("node_models", {}).get(key, {}).get("generation")
        if binding:
            details["生成模型"] = UntranslatedText(binding["backend"] + " / " + binding["model"])
            details["生成思考模式"] = UntranslatedText(reasoning_summary(binding,
                language=st.session_state.get("ui_language", "zh")))
            if "context_window_tokens" in binding and "max_output_tokens" in binding:
                details["生成上下文窗口"] = f"{binding['context_window_tokens']:,} tokens"
                details["生成单次输出上限"] = f"{binding['max_output_tokens']:,} tokens"
        return details
    if key in {"director", "cpt", "sft", "multiturn", "agent", "preference", "cot", "trim", "review", "jev", "package"}:
        details = {"启用目标": [target.upper() for target in targets]}
        mode = "文档资料" if recipe.get("sources") else "开放需求"
        # Old CoT runs only checked an existing explanation and had no writer.
        roles = (("jev",) if key == "cot" and not (recipe.get("node_generation") or {}).get("cot")
                 else node_roles(key, mode, node_generation=recipe.get("node_generation"), package_review=recipe.get("package_review"), cpt_processing=recipe.get("cpt_processing"), review_repair=recipe.get("review_repair"), recipe_version=recipe.get("version", 0),
                                 agent_trajectory_optimization=recipe.get("agent_trajectory_optimization_version") == 1, targets=targets))
        for role in roles:
            binding = recipe.get("node_models", {}).get(key, {}).get(role, {})
            prefix = "question_" if role == "question" else "" if role == "generation" else "jev_"
            label = ("无线索提问模型" if role == "question" else "对话指导员模型" if key == "director" and role == "generation" else ("修正模型" if (recipe.get("package_review") or {}).get("enabled") else "评分与修正模型") if key == "review" and role == "generation"
                     else "生成模型" if role == "generation" else "JEV 评分模型" if key in {"review", "jev"}
                     else "质量评审模型" if key == "package" else "过程核对模型")
            fallback = translate("旧版默认配置", st.session_state.get("ui_language", "zh"))
            details[label] = UntranslatedText((binding.get("backend") or recipe.get(prefix + "backend") or fallback)
                              + " / " + (binding.get("model") or recipe.get(prefix + "model") or fallback))
            if "context_window_tokens" in binding and "max_output_tokens" in binding:
                limit_label = "提问" if role == "question" else "指导员" if key == "director" and role == "generation" else "生成" if role == "generation" else "评审"
                details[limit_label + "上下文窗口"] = f"{binding['context_window_tokens']:,} tokens"
                details[limit_label + "单次输出上限"] = f"{binding['max_output_tokens']:,} tokens"
            reasoning_label = "提问" if role == "question" else "指导员" if key == "director" and role == "generation" else "生成" if role == "generation" else "评审"
            details[reasoning_label + "思考模式"] = UntranslatedText(reasoning_summary(binding,
                language=st.session_state.get("ui_language", "zh")))
        if roles:
            details.update({"流水线并发": recipe.get("concurrency", 1), "每批候选数": recipe.get("batch_size", 100)})
        if key == "director":
            config = recipe.get("qa_director") or {}
            adaptive = config.get("planning_mode") == "adaptive"
            details.update({"每批指导任务数": config.get("batch_size"),
                            "相似历史参考数": config.get("history_limit"),
                            "对话设计指令": UntranslatedText(config.get("question_rules") or "—"),
                            "回应与任务推进指令": UntranslatedText(config.get("answer_rules") or "—"),
                            "指导方式": "语言专家自适应" if adaptive else "按线索比例安排"})
            human = config.get("human_augmentation") or {}
            if lexicon := config.get("scene_lexicon"):
                details["情景触发概率"] = f"{lexicon['probability'] * 100:g}%"
                details["首问情景词库"] = [UntranslatedText(entry) for entry in lexicon["entries"]]
            if human.get("enabled"):
                details["人工设计数"] = len(human.get("seeds", []))
                details["增强依据"] = "人工问题、参考答案与两者的设计要求"
            if not adaptive:
                details.update({TYPE_LABELS.get(name, name): weight for name, weight in
                                config.get("type_weights", {}).items()})
        elif key == "cpt":
            details.update({"分块目标字符数": recipe.get("chunk_chars"), "去重": "精确去重与保守近重复检查"})
            config = recipe.get("cpt_processing") or {"mode": "native"}
            details["CPT 清洗方式"] = "模型清洗与评审" if config["mode"] == "model" else "仅本地检查"
            if config["mode"] == "model":
                details["原文核对方式"] = "多模态对照原页" if config.get("review_mode") == "vision" else "对照原文文字"
            if recipe.get("cpt_review_policy_version") == 1 and not recipe.get("repair_inputs") and "cpt" in targets:
                details["CPT 导出路径"] = "清洗与基础检查后直接打包"
        elif key == "sft" and recipe.get("adaptive_sft_version"):
            details["每段最多轮数"] = recipe["conversation_turns"]
        elif key == "multiturn":
            adaptive = (recipe.get("qa_director") or {}).get("planning_mode") == "adaptive"
            details.update({"每段最多轮数" if adaptive else "每段对话轮数": recipe.get("conversation_turns", 3),
                            "质检方式": "逐轮评审 + 全段一致性评审"})
        elif key == "agent":
            if recipe.get("agent_trajectory_optimization_version") == 1:
                details["处理方式"] = "流程与 CoT 优化"
                details["编辑范围"] = "仅最终助手 CoT；最终答案与工具证据固定"
                details["流程建议"] = "单独保存，不冒充已执行轨迹"
            else:
                details["验证方式"] = "隔离验证" if recipe.get("agent_sandbox_image") else "本地验证"
                details["轨迹剪枝"] = "已核对的相邻重复调用；原始记录保留"
                details["失败样本"] = "单独保存原因和执行证据，不混入训练样本"
        elif key == "preference":
            details["比较目标"] = [target.upper() for target in targets if target in {"dpo", "orpo", "rlaif"}]
            details["导出数据流"] = preference_route(key, recipe.get("review_repair"))
        if key in {"sft", "cot"}:
            generation = (recipe.get("node_generation") or {}).get(key)
            if generation:
                enabled = generation.get("enabled", True)
                details["生成方式"] = "风格化生成" if enabled else "已有推理核验" if key == "cot" else "普通蒸馏"
                if enabled:
                    details["生成风格"] = STYLE_LABELS.get(generation.get("style"), "遵循任务")
                    details["附加风格指令"] = (UntranslatedText(generation["instruction"])
                                                   if generation.get("instruction") else "未填写")
            elif key == "cot":
                details["生成方式"] = "旧版解释核验"
            if key == "sft" and "sft" in targets:
                details["SFT 训练文件格式"] = ("只保留答案" if recipe.get("sft_output_style") == "drop"
                                              else "分字段保留推理")
            route = reasoning_route_description(key, targets, recipe.get("version", 0), recipe.get("node_generation"))
            if route:
                details["导出数据流"] = route
        elif key == "review":
            review = recipe.get("review_repair") or {}
            details.update({"评分与修正方式": "人工评分与修正" if review.get("mode") == "human" else "自动评分与修正",
                            "通过分数": round(float(review.get("score_threshold", .8)) * 100),
                            "自动修正次数上限": review.get("max_rounds", 2),
                            "修正路径": "当前候选修正 → 再次评分；不返回生成节点"})
        elif key in {"jev", "package"}:
            review = recipe.get("package_review") or {}
            details.update({"输出目标": [target.upper() for target in targets],
                            "质检证据": "逐条记录、失败原因、来源指纹与 SHA-256 清单",
                            "发布状态": "自动检查候选，尚未完成人工审核"})
            has_review = review.get("enabled") and (key == "jev" if review.get("node") == "jev" else key == "package")
            if key == "jev" or review.get("node") != "jev":
                details["打包前 AI 评审"] = "已开启" if has_review else "未开启"
            if has_review:
                details["评审范围"] = "抽检" if review.get("mode") == "sample" else "全量评审"
                if review.get("mode") == "sample":
                    details["抽检比例（%）"] = review.get("sample_percent")
                    details["每类抽检上限"] = review.get("max_samples_per_target")
            details["失败样本"] = "单独保存原因和执行证据，不混入训练样本"
        elif key == "trim":
            trim = recipe.get("reasoning_trim") or {}
            details["修剪模板"] = TRIM_LABELS.get(trim.get("template"), "提示词与包装清理")
            details["处理范围"] = "仅处理推理，保留最终答案与必要知识"
            if trim.get("instruction"):
                details["附加修剪指令"] = UntranslatedText(trim["instruction"])
        return details
    if key == "gsm8k":
        return {"任务数": recipe.get("tasks"), "生成方式": "本地整数算术模板",
                "验证方式": "受限 AST 逐步计算，不调用模型"}
    return {"启用目标": [target.upper() for target in targets]}


STAGE_GLYPHS = {"review": "✦", "ingest": "▤", "director": "⌘", "cpt": "▥", "sft": "✎", "multiturn": "☷", "agent": "◇",
                "preference": "⚖", "gsm8k": "∑", "cot": "◈", "trim": "✂", "jev": "✓", "package": "▣"}
EVENT_LABELS = {"stage_started": "节点开始运行", "stage_completed": "节点处理完成",
                "model_queued": "等待模型共享额度",
                "item_retry": "当前记录正在重试", "production_round_completed": "本轮合格结果已保存",
                "production_plan_committed": "有效场景规划已保存",
                "model_started": "模型请求开始", "model_finished": "模型请求完成",
                "native_answer_empty": "模型没有返回答案 · 已保存空响应回执",
                "web_search_started": "开始查找公开资料", "web_search_completed": "公开资料检索完成",
                "run_finished": "工作流运行结束", "run_failed": "工作流运行失败",
                "run_cancelled": "工作流已停止"}


def _stage_numbers(stage):
    status = stage.get("status", "pending")
    status = status if status in ICONS else "pending"
    done = max(0, int(stage.get("done", 0) or 0))
    total = max(0, int(stage.get("total", 0) or 0))
    percent = min(100, round(done * 100 / total)) if total else (100 if status == "completed" else 0)
    return status, done, total, percent


def _config_html(configuration):
    rows = []
    english = st.session_state.get("ui_language", "zh") == "en"
    for label, value in configuration.items():
        if isinstance(value, list):
            rendered = (", " if english else "、").join(str(item) for item in value[:5]) or "—"
            if len(value) > 5:
                rendered += f", {len(value) - 5} more" if english else f"，另有 {len(value) - 5} 项"
        elif isinstance(value, dict):
            rendered = json.dumps(value, ensure_ascii=False)
        else:
            rendered = "—" if value is None else str(value)
        marker = (' data-user-content' if (isinstance(value, UntranslatedText)
                   or isinstance(value, list) and any(isinstance(item, UntranslatedText) for item in value)) else '')
        rows.append(f"<div><span>{html.escape(str(label))}</span><strong{marker}>{html.escape(rendered)}</strong></div>")
    return '<div class="df-run-config">' + "".join(rows) + "</div>"


def _events_html(events, *, limit=12, node_generation=None):
    if not events:
        return '<div class="df-run-empty">这个节点还没有运行事件。开始执行后会在这里持续更新。</div>'
    rows = []
    for event in reversed(events[-limit:]):
        kind = str(event.get("kind", "event"))
        label = EVENT_LABELS.get(kind, kind.replace("_", " "))
        moment = format_task_time(event.get("at"), seconds=True)
        stage_key = str(event.get("stage") or "")
        stage_label = (node_display_label(stage_key, GRAPH_LABELS, node_generation) if stage_key in GRAPH_LABELS
                       else "工作流" if not stage_key else stage_key)
        details = " · ".join(f"{key}: {value}" for key, value in event.items()
                             if key not in {"at", "stage", "kind"} and value is not None)
        if len(details) > 180:
            details = details[:177] + "..."
        rows.append(f'<div class="df-run-event" data-kind="{html.escape(kind, quote=True)}">'
                    '<i aria-hidden="true"></i><div class="df-run-event-body">'
                    f'<div class="df-run-event-head"><strong>{html.escape(label)}</strong>'
                    f'<time datetime="{html.escape(str(event.get("at") or ""), quote=True)}">{html.escape(moment)}</time></div>'
                    f'<div class="df-run-event-sub"><b>{html.escape(stage_label)}</b>'
                    + (f'<span>{html.escape(details)}</span>' if details else '') + '</div></div></div>')
    return '<div class="df-run-log">' + "".join(rows) + "</div>"


def _input_statistics_html(state):
    """Keep source-level index reuse distinct from chunk reuse and task checkpoints."""
    summary = state.get("input_summary") or {}
    stats = [(label, summary.get(key, 0)) for label, key in (
        ("解析单元", "units"), ("可处理", "ready"), ("输入隔离", "quarantined"), ("超出上限", "deferred"))]
    if "question_anchors" in summary:
        stats.extend([
            ("出题位置", summary["question_anchors"]),
            ("可检索片段", summary.get("ready_after_cleaning", 0)),
        ])
    if coverage := summary.get("answer_index"):
        if coverage["cleaning_limited"]:
            stats.append(("模型清洗受限", "仅检索已清洗片段"))
        else:
            stats.append(("仅供回答检索", coverage["indexed_extra"]))
            if coverage["excluded"]:
                stats.append(("检索补充未通过清洗", coverage["excluded"]))
    cleaned = (summary.get("source_cleaning") or {}).get("library_hits", 0)
    if cleaned:
        stats.append(("复用清洗片段", cleaned))
    reuse = (state.get("source_context") or {}).get("index_reuse") or {}
    if reuse.get("hits") or reuse.get("misses"):
        stats.append(("检索方式", "向量 + 全文" if reuse.get("embedding_model") else "全文"))
        stats.extend([("复用 RAG 索引", reuse.get("hits", 0)), ("新建 RAG 索引", reuse.get("misses", 0))])
        if reuse.get("units_reused"):
            stats.append(("复用索引片段", reuse["units_reused"]))
    return '<div class="df-run-input-summary">' + ''.join(
        f'<span><b>{html.escape(str(value))}</b><small>{label}</small></span>' for label, value in stats
    ) + '</div>'


def _quality_html(targets):
    cards = []
    for target, info in targets.items():
        reasons = info.get("reasons", {})
        issue_count = sum(int(count) for count in reasons.values())
        cards.append('<div class="df-run-quality-card">'
                     f'<small>{html.escape(TARGET_LABELS.get(target, target.upper()))}</small>'
                     f'<b>{max(0, int(info.get("eligible", 0)))}</b>'
                     f'<span>通过 / {max(0, int(info.get("total", 0)))} 候选 · {issue_count} 条需处理</span>'
                     '</div>')
    return '<div class="df-run-quality-grid">' + "".join(cards) + "</div>"


GRAPH_LABELS = {"ingest": "输入解析", "director": "对话指导员", "cpt": "CPT 语料处理", "sft": "SFT 生成",
                "multiturn": "多轮对话", "agent": "Agent 轨迹", "gsm8k": "模板算术题",
                "preference": "偏好评审", "cot": "CoT 推理核验", "trim": "推理链修剪", "review": "评分与修正", "jev": "JEV 评分", "package": "输出打包"}


def _missing_model_role_summary(issues, language, node_generation=None, *, source_cleaning=False, targets=None):
    pending_roles = {}
    for node, role in issues:
        pending_roles.setdefault(node, []).append(role)
    role_labels = {"generation": "生成模型", "jev": "质量评审模型", "vision": "多模态识别模型", "question": "无线索提问模型"}
    descriptions = []
    for node, roles in pending_roles.items():
        node_label = translate_label(node_display_label(node, GRAPH_LABELS, node_generation,
            source_cleaning=source_cleaning, recipe_version=19 if source_cleaning else None, targets=targets), language)
        missing = [translate_label(("JEV 评分模型" if node in {"review", "jev"} else "质量评审模型" if node == "package"
                                    else "过程核对模型") if role == "jev" else ("评分与修正模型" if node == "review" else "对话指导员模型" if node == "director" and role == "generation" else role_labels[role]), language) for role in roles]
        if language == "en":
            descriptions.append(f"{node_label}: missing {', '.join(missing)}")
        else:
            descriptions.append(f"{node_label}：缺少{'、'.join(missing)}")
    return " · ".join(descriptions)


def _workflow_dependency_summary_html(targets, nodes: tuple[str, ...], edges: tuple[tuple[str, str], ...]) -> str:
    """Describe the selected execution graph without inventing another progress bar."""
    if not targets:
        return ('<div class="df-wb-plan df-wb-plan-empty">'
                '<span>请从上方列表至少选择一类训练目标。</span></div>')
    intermediate = ('<span class="df-wb-plan-intermediate">SFT 中间候选</span>'
                    if "sft" in nodes and ("sft" not in targets or "cot" in nodes) else '')
    return ('<div class="df-wb-plan">'
            f'<small>{len(nodes)} 个阶段 · {len(edges)} 条数据依赖</small>'
            + intermediate + '</div>')


def _workflow_dependency_list_html(edges: tuple[tuple[str, str], ...], node_generation=None, *, source_cleaning=False, targets=None) -> str:
    """Render only the data-dependency edges supplied by execution_graph."""
    rows = []
    for origin, destination in edges:
        rows.append(
            f'<div class="df-wb-plan-edge" data-from="{origin}" data-to="{destination}">'
            f'<span>{html.escape(node_display_label(origin, GRAPH_LABELS, node_generation, source_cleaning=source_cleaning, recipe_version=19, targets=targets))}</span>'
            '<i aria-hidden="true">→</i>'
            f'<span>{html.escape(node_display_label(destination, GRAPH_LABELS, node_generation, source_cleaning=source_cleaning, recipe_version=19, targets=targets))}</span></div>')
    return ('<div class="df-wb-plan-detail">'
            '<p>箭头表示本次目标的真实数据依赖；各阶段仍按顺序执行。</p>'
            '<div class="df-wb-plan-edges">' + ''.join(rows) + '</div></div>')


def _open_sample_browser(run_id, target):
    from lib.presentation.streamlit.review_navigation import request_app_navigation
    st.session_state["workflow-open-preview"] = {
        "workspace": st.session_state["ws"], "run_id": run_id, "target": target}
    request_app_navigation(run_id)


def _open_package(run_id):
    st.session_state[f"package-run:{st.session_state['ws']}"] = run_id
    st.session_state["nav"] = "输出打包"


def _render_research_receipt(application, run_id, recipe, state):
    """Keep the public query and its planning leads visible on the run page."""
    config = recipe.get("web_research")
    if not isinstance(config, dict):
        return
    with st.container(border=True, key=f"web-research-receipt:{run_id}"):
        section_heading("联网资料", "仅用于开放需求的任务规划", "⌕")
        st.caption("公开检索主题")
        st.code(UntranslatedText("\n".join([str(config.get("query", "")),
                                           *[str(query) for query in config.get("more_queries", [])]])),
                language=None)
        try:
            document = application.web_research_results(run_id)
        except (OSError, ValueError, KeyError, TypeError):
            st.error("检索线索读取失败，请检查本次任务文件。")
            return
        if document is not None:
            results = document["results"]
            st.metric("公开线索", len(results))
            st.caption("网页摘要只用于规划任务，不等于事实核验；系统未抓取来源网页正文。")
            topic_times = document.get("topic_retrieved_at")
            if isinstance(topic_times, list) and topic_times:
                st.caption("各主题检索时间")
                st.html('<div class="df-research-topic-times">' + "".join(
                    '<div><strong data-user-content>' + html.escape(str(item["query"]))
                    + '</strong><span>' + html.escape(str(item["retrieved_at"]))
                    + ' UTC</span></div>'
                    for item in topic_times if isinstance(item, dict)
                    and "query" in item and "retrieved_at" in item
                ) + '</div>')
            with st.expander("查看检索线索"):
                for row in results:
                    if row.get("query"):
                        st.caption(UntranslatedText(row["query"]))
                    st.link_button(UntranslatedText(row["title"]), row["url"],
                                   help="在浏览器中打开公开来源")
                    st.caption(UntranslatedText(row["snippet"]))
            return
        research_state = state.get("web_research")
        if isinstance(research_state, dict) and research_state.get("status") == "completed":
            st.error("检索线索读取失败，请检查本次任务文件。")
            return
        if state.get("status") in {"failed", "cancelled"}:
            return
        if any(event.get("kind") == "web_search_started" for event in state.get("events", [])):
            st.info("正在检索公开资料。结果会在这里显示。")
        else:
            st.caption("运行开始后会先检索公开资料，并在此展示规划线索。")


def _open_run_failure(run_id: str, stage: str) -> None:
    """Inspect the persisted failure without starting work or changing its recipe."""
    st.session_state[f"workflow-stage:{run_id}"] = stage
    st.session_state[f"canvas-open:live-canvas:{run_id}"] = True
    st.session_state[f"canvas-pause:workflow-follow:{run_id}"] = True
    serial_key = f"workflow-run-reveal-sequence:{run_id}"
    serial = st.session_state.get(serial_key, 0) + 1
    st.session_state[serial_key] = serial
    st.session_state[f"workflow-run-reveal:{run_id}"] = {"node": stage, "serial": serial}


def _run_activity(state: dict, recipe: dict | None = None, *, active=True) -> dict | None:
    """Describe persisted work without inferring an overall completion percent."""
    if state.get("status") not in {"queued", "running"}:
        return None
    stages = state.get("stages") or {}
    stage = next((key for key, value in stages.items() if value.get("status") == "running"), None)
    if stage is None:
        return {"stage": "ingest" if "ingest" in stages else next(iter(stages), "ingest"),
                "title": "等待执行", "details": [], "source": "", "model": "",
                "hint": "工作已保存，等待执行进程开始。", "request_state": "", "calls": None}
    metrics = stages[stage]
    def count(value):
        return value if type(value) is int and value >= 0 else None
    source_library = state.get("source_library") or {}
    source_rows = source_library.get("sources") or []
    current_source = next((row for row in reversed(source_rows) if row.get("status") == "parsing"), {})
    source = str(metrics.get("current_source") or current_source.get("name") or "") if stage == "ingest" else ""
    details = []
    if stage == "ingest":
        parts = count(metrics.get("parsed_parts", source_library.get("parts")))
        text_chars = count(metrics.get("input_chars", source_library.get("text_chars")))
        if parts is not None:
            details.append(("已解析段", parts))
        if text_chars is not None:
            details.append(("已读取文字", text_chars))
        if count(metrics.get("total")) is not None:
            completed = count(metrics.get("parsed_sources", metrics.get("done"))) or 0
            details.append(("已解析文件", f"{completed:,} / {metrics['total']:,}"))
    else:
        done, total = count(metrics.get("done")), count(metrics.get("total"))
        if done is not None and total is not None and total > 0:
            details.append(("已处理单元", f"{done:,} / {total:,}"))
    usage = state.get("usage")
    if isinstance(usage, dict):
        counts = [count(value.get("calls")) for value in usage.values() if isinstance(value, dict)]
        calls = sum(value for value in counts if value is not None) if any(value is not None for value in counts) else None
    else:
        calls = count(state.get("model_calls"))
    # Historical model_finished is emitted in finally, including failures.
    # The latest event identifies activity; it is never called a passed result.
    roles = {}
    for event in state.get("events", ()):
        if event.get("stage") == stage and event.get("kind") in {"model_started", "model_finished", "model_queued"}:
            roles[event.get("role", "generation")] = event["kind"]
    if not active:
        request_state, hint = "执行已中断", "已保存的解析和输出保留，可从断点继续。"
    elif "model_queued" in roles.values():
        request_state, hint = "等待模型额度", "请求正在等待共享模型额度，节点中可查看输出和排队状态。"
    elif "model_started" in roles.values():
        request_state, hint = "模型正在处理", "模型正在逐段读取资料，文件完成后才计入已解析文件。" if stage == "ingest" else "节点正在请求模型，点击可查看实时输出。"
    else:
        request_state, hint = "正在处理", "解析和读取随实际结果更新，文件完成后才计入已解析文件。" if stage == "ingest" else "节点正在处理，进度随实际结果更新。"
    saved_models = state.get("models") or {}
    role = next((value for key, value in saved_models.items() if key.startswith(stage + ".")), None)
    if role is None and recipe is not None:
        role = next(iter((recipe.get("node_models") or {}).get(stage, {}).values()), None)
    return {"stage": stage, "title": node_display_label(stage, GRAPH_LABELS,
                source_cleaning=bool((recipe or {}).get("source_cleaning")), recipe_version=(recipe or {}).get("version"),
                targets=(recipe or {}).get("targets")), "details": details,
            "source": source, "model": str((role or {}).get("model") or ""),
            "calls": calls, "request_state": request_state, "hint": hint}


def _render_run_activity(state, recipe, run_id, *, active):
    activity = _run_activity(state, recipe, active=active)
    if activity is None:
        return
    st.html("""<style>
    .df-run-activity{padding:10px 14px;border:1px solid #cfe2f6;border-radius:12px;
      background:linear-gradient(115deg,#eef7ff,#fbfdff 74%);box-shadow:inset 0 1px 0 #fff,0 3px 9px #234f7810}
    .df-run-activity-head{display:flex;align-items:center;gap:9px;color:#2469b0;font-size:13px;line-height:1.6}
    .df-run-activity-head i{width:7px;height:7px;flex:none;border-radius:50%;background:#3489e9;box-shadow:0 0 0 4px #3489e915}
    .df-run-activity-head strong{font-size:14px;color:#1c426c}.df-run-activity-head small{margin-left:auto;color:#63819e}
    .df-run-activity-source{white-space:nowrap;overflow:hidden;text-overflow:ellipsis;color:#59708c;font-size:12px;margin:3px 0}
    .df-run-activity-stats{display:flex;flex-wrap:wrap;gap:5px 17px;color:#637b96;font-size:12px;line-height:1.7}
    .df-run-activity-stats b{color:#24496d;margin-left:5px;font-weight:650;font-variant-numeric:tabular-nums}
    .df-run-activity-hint{font-size:12px;color:#69829b;line-height:1.5;margin-top:4px}
    </style>""")
    details = list(activity["details"])
    if activity["calls"] is not None:
        details.append(("累计模型调用", activity["calls"]))
    statistics = "".join(f'<span>{html.escape(label)}<b>{html.escape(f"{value:,}" if type(value) is int else value)}</b></span>'
                         for label, value in details)
    source = (f'<div class="df-run-activity-source" data-user-content title="{html.escape(activity["source"], quote=True)}">'
              f'{html.escape(activity["source"])}</div>') if activity["source"] else ""
    model = f'<small data-user-content>{html.escape(activity["model"])}</small>' if activity["model"] else ""
    summary, action = st.columns([4.6, 1.25], gap="small", vertical_alignment="center")
    with summary:
        st.html('<div class="df-run-activity" role="status" aria-live="polite">'
                f'<div class="df-run-activity-head"><i aria-hidden="true"></i><strong>{html.escape(activity["title"])}</strong>'
                f'<span>{html.escape(activity["request_state"])}</span>{model}</div>{source}'
                f'<div class="df-run-activity-stats">{statistics}</div>'
                f'<div class="df-run-activity-hint">{html.escape(activity["hint"])}</div></div>')
    with action:
        st.button("查看当前节点输出", key=f"workflow-run-activity:{run_id}", width="stretch",
                  icon=":material/visibility:", on_click=_open_run_failure,
                  args=(run_id, activity["stage"]), disabled=state.get("status") == "queued",
                  help="打开正在处理的节点与真实流式输出，不启动新的模型请求。")


def _run_panel_keys(run_id: str) -> dict[str, str]:
    """Keep native positioning selectors safe and unique for arbitrary run IDs."""
    suffix = hashlib.sha256(run_id.encode("utf-8")).hexdigest()
    return {"canvas": f"workflow-run-canvas-{suffix}",
            "node": f"workflow-run-node-panel-{suffix}",
            "header": f"workflow-run-node-header-{suffix}"}


def _toggle_run_reader(run_id: str) -> None:
    key = f"canvas-wide:live-canvas:{run_id}"
    st.session_state[key] = not st.session_state.get(key, False)


def _open_human_correction(application, run_id):
    """Open a preserved result version; model work starts only on submission."""
    try:
        session_id = (application.review_session(run_id) if hasattr(application, "review_session") else
                      application.create_session(from_run_id=run_id, review_only=True))
        st.session_state["human-open-session"] = {"workspace": st.session_state["ws"], "session_id": session_id}
        st.rerun(scope="app")
    except (ValueError, OSError, Timeout) as error:
        st.error(_workflow_error(error))


def render_run(application, run_id, begin, *, embedded=False, draft_application=None, backend_application=None, human_application=None):
    """Keep finished reports stable while execution progress refreshes live."""
    from lib.presentation.streamlit.review_navigation import consume_app_navigation
    from lib.presentation.streamlit.workflow_report_panel import render_run_report_choice, render_workflow_report
    consume_app_navigation(run_id)
    if render_run_report_choice(application, run_id, embedded=embedded):
        render_workflow_report(application, run_id, embedded=embedded, human_application=human_application)
    elif st.session_state.get(f"workflow-result-view:{run_id}") == "工作对话":
        from lib.presentation.streamlit.workflow_conversation_view import render_workflow_conversation
        render_workflow_conversation(application, run_id)
    else:
        _render_run_progress(application, run_id, begin, embedded=embedded,
                             draft_application=draft_application, backend_application=backend_application,
                             human_application=human_application)


@st.fragment(run_every=2)
def _render_run_progress(application, run_id, begin, *, embedded=False, draft_application=None, backend_application=None, human_application=None):
    from lib.presentation.streamlit.review_navigation import consume_app_navigation
    consume_app_navigation(run_id)
    st.html(workflow_run_styles())
    try:
        # Inventory is only a snapshot. Read again inside the fragment so a
        # removed or damaged task file cannot turn a refresh into a traceback.
        state = application.state(run_id)
        recipe = application.recipe(run_id)
        active = application.is_active(run_id)
        if (not isinstance(state, dict) or not isinstance(recipe, dict) or
                not isinstance(state.get("name"), str) or not isinstance(state.get("status"), str) or
                not isinstance(state.get("stages"), dict) or not state["stages"] or
                any(not isinstance(stage, dict) for stage in state["stages"].values()) or
                not isinstance(recipe.get("targets"), list)):
            raise ValueError("unreadable_task_record")
        attempt = int(state.get("attempt", 0))
        reasoning_trim_enabled = bool((recipe.get("reasoning_trim") or {}).get("enabled"))
        graph_nodes, _ = execution_graph(recipe["targets"], reasoning_trim=reasoning_trim_enabled,
                                         sft_reanswer_version=recipe.get("sft_reanswer_version", 0),
                                         node_generation=recipe.get("node_generation"),
                                         qa_director=recipe.get("qa_director"), package_review=recipe.get("package_review"),
                                         recipe_version=recipe.get("version", 0), repair_only=bool(recipe.get("repair_inputs")),
                                         source_cleaning=recipe.get("source_cleaning", False), review_repair=recipe.get("review_repair"),
                                         arithmetic_seed_protocol_version=recipe.get("arithmetic_seed_protocol_version", 0),
                                         cpt_review_policy_version=recipe.get("cpt_review_policy_version", 0))
    except (OSError, ValueError, TypeError, KeyError):
        st.warning("历史任务仍已保留，暂时无法读取完整运行记录。请检查任务文件。")
        return
    updated = format_task_time(state.get("updated_at"), seconds=True) or "—"
    status = state["status"]
    stage_keys = list(state["stages"])
    active_stages = set(graph_nodes)
    selection_key = f"workflow-stage:{run_id}"
    selected_stage = st.session_state.get(selection_key)
    if selected_stage not in stage_keys:
        selected_stage = (next((key for key in stage_keys if state["stages"][key].get("status") == "running"), None)
                          or next((key for key in stage_keys if state["stages"][key].get("status") == "failed"), None)
                          or ("package" if status in {"completed", "needs_attention"} and "package" in stage_keys else stage_keys[0]))
        st.session_state[selection_key] = selected_stage
    completed_stages, total_stages = stage_progress({"stages": state["stages"], "scheduled_stages": list(graph_nodes)})
    display_status = "interrupted" if status == "running" and not active else status
    display_label = status_label({"status": display_status, "active": active})
    st.html('<div class="df-run-summary"><div class="df-run-summary-title">'
            f'<h3 data-user-content>{html.escape(state["name"])}</h3>'
            f'<span class="df-run-status" data-status="{html.escape(display_status, quote=True)}">{html.escape(display_label)}</span>'
            f'<span class="df-run-stage-count">已完成节点 <b>{completed_stages} / {total_stages}</b></span>'
            '</div><div class="df-run-meta">'
            f'<span>任务编号 <b>{html.escape(run_id[:8])}</b></span><i>·</i>'
            f'<span>第 {attempt} 次运行</span><i>·</i>'
            f'<span>本次目标 <b>{len(delivery_goals(recipe))}</b></span><i>·</i>'
            f'<span>更新于 {html.escape(updated)}</span></div></div>')
    if status == "running" and not active:
        st.warning("执行进程已中断。可从已完成的逐条断点继续。")
    elif status == "failed":
        failure_stage = (next((key for key in stage_keys if state["stages"][key].get("status") == "failed"), None)
                         or next((key for key in stage_keys if state["stages"][key].get("error")), None)
                         or selected_stage)
        error_code = state.get("error")
        if (isinstance(error_code, str) and error_code.startswith(("arithmetic_", "invalid_arithmetic_"))
                and "gsm8k" in stage_keys):
            failure_stage = "gsm8k"
        elif error_code == "source_context_model_capacity_too_small":
            failure_stage = "director" if "director" in stage_keys else "sft" if "sft" in stage_keys else failure_stage
        elif error_code in KNOWLEDGE_AGENT_ERRORS and "director" in stage_keys:
            failure_stage = "director"
        elif isinstance(error_code, str) and error_code.startswith("knowledge_agent_archive_") and "director" in stage_keys:
            failure_stage = "director"
        elif isinstance(error_code, str) and error_code.startswith("document_docling_") and "ingest" in stage_keys:
            failure_stage = "ingest"
        elif error_code in {"qa_director_clean_source_required", "source_context_pack_missing",
                            "source_context_pack_invalid", "source_context_pack_changed",
                            "source_context_requires_accepted_clean_text"} and "cpt" in stage_keys:
            failure_stage = "cpt"
        message = f"运行失败：{_workflow_error(state.get('error', 'unknown'))}"
        with st.container(key=f"workflow-run-issue:{run_id}"):
            st.button(UntranslatedText(translate_label(message, st.session_state.get("ui_language", "zh"))),
                      key=f"workflow-run-failure:{run_id}", icon=":material/error_outline:",
                      width="stretch", on_click=_open_run_failure, args=(run_id, failure_stage))
    elif status == "completed":
        st.success("生产已结束，按实际合格数量交付；训练文件与质量报告已生成。")
    elif status == "needs_attention":
        from lib.presentation.streamlit.workflow_reanswer_controls import render_review_recovery
        inputs = state.get("input_summary", {})
        if inputs.get("units") and not inputs.get("ready") and inputs.get("quarantined"):
            st.warning("没有可用的资料正文，生成未执行。请查看输入隔离记录，再复制配置调整来源或解析方式。")
        elif not active and render_review_recovery(application, run_id, state, recipe):
            pass  # The actionable recovery notice takes precedence over a generic quota warning.
        elif (state.get("production") or {}).get("version", 1) >= 2:
            st.warning("本次生产有未完成的处理，请查看停止原因与质量报告；已合格结果仍可导出。")
        elif state.get("production"):
            st.warning("运行已结束，部分合格目标尚未达到。已合格结果可导出；调整配置后可创建新任务。")
        elif any(row.get("package_review", {}).get("rejected", 0)
               for row in state.get("quality", {}).get("targets", {}).values()):
            st.warning("本次 AI 打包评审隔离了部分样本；通过检查的样本仍可导出，评审证据保留在 ZIP 中。")
        else:
            st.warning("运行已结束；有目标没有合格样本，或输入超过本次处理上限。查看下方质量报告。")
    render_delivery_progress(state)
    _render_run_activity(state, recipe, run_id, active=active)
    console_job = st.session_state.get(f"job:{st.session_state.get('ws', '')}:{run_id}")
    if console_job is not None and status == "queued":
        exit_code, _ = console_job.snapshot()
        if exit_code not in (None, 0):
            st.error("任务进程未能启动。请检查本机运行环境后从断点重试。")
    _render_research_receipt(application, run_id, recipe, state)
    resumable = not active and status in {"queued", "running", "failed", "cancelled"}
    if active or resumable:
        with st.container(key=f"workflow-run-actions:{run_id}"):
            action, copy_action = (st.columns(2, gap="small") if draft_application is not None
                                   else (st.container(), None))
        with action:
            if active:
                if st.button("停止后续步骤", key=f"stop:{run_id}", width="stretch"):
                    application.cancel(run_id)
                    st.info("已请求停止；排队与退避会及时结束，正在输出的请求在下一段输出或请求返回后停止。已保存断点保留。")
            elif st.button("开始执行" if status == "queued" else "继续执行 / 从断点重试",
                           type="primary", key=f"resume:{run_id}", width="stretch",
                           help="继续执行沿用本次来源快照与节点配方。已保存的逐条断点会校验后复用；修改模型或生成参数，请创建新任务。"):
                begin(["workflow", "--action", "resume", "--run-id", run_id])
    elif draft_application is not None:
        with st.container(key=f"workflow-run-actions:{run_id}"):
            copy_action = st.container()
    if (recipe.get("version", 0) < 19 and not recipe.get("repair_inputs")
            and uses_shared_source_cleaning(recipe["targets"], recipe.get("sources", ()))):
        st.caption("此旧任务按原配方执行，生成前未接入共享语料处理。新建任务可使用“CPT 语料处理 → 对话指导员 → SFT”；点击“复制配置并修改”可沿用来源和节点设置。"
                   if draft_application is not None else
                   "此旧任务按原配方执行，生成前未接入共享语料处理。新建任务可使用“CPT 语料处理 → 对话指导员 → SFT”。")
    if draft_application is not None:
        from lib.presentation.streamlit.workflow_reuse import reuse_run_as_draft
        workspace = st.session_state["ws"]
        with copy_action:
            if st.button("复制配置并修改", key=f"workflow-reuse:{run_id}", width="stretch",
                         help="保留当前未完成草稿，复制本次配置后调整；不会修改或启动原任务。"):
                if reuse_run_as_draft(application, draft_application, workspace, run_id):
                    st.rerun(scope="app")
        if error := st.session_state.pop(f"workflow-reuse-error:{workspace}", None):
            st.error(error)
    panel_keys = _run_panel_keys(run_id)
    reveal_key = f"workflow-run-reveal:{run_id}"
    # Build the complete runtime surface in one contiguous container scope.
    # Re-entering an old DeltaGenerator around nested fragment calls can append
    # later siblings at different paths during a timed fragment refresh.
    with st.container(key=f"workflow-run-layout:{run_id}"):
        with st.container(key=panel_keys["canvas"]):
            follow_key = f"workflow-follow:{run_id}"
            if st.session_state.pop(f"canvas-pause:{follow_key}", False):
                st.session_state[follow_key] = False
            with st.container(key=f"workflow-run-canvas-toolbar:{run_id}"):
                heading, follow_control = st.columns([3, 1], gap="small", vertical_alignment="center")
                with heading:
                    st.html('<div class="df-run-section"><div><strong>工作流运行图</strong>'
                            '<small>点击节点，展开模型的实时输出；配置与日志保留在当前页。</small></div></div>')
                with follow_control:
                    follow = st.toggle("跟随执行节点", value=None if follow_key in st.session_state else True, key=follow_key,
                                       help="自动定位正在执行、失败或完成后的打包节点；点击节点会暂停跟随。")
            if follow:
                focus_node = (next((key for key in graph_nodes if state["stages"][key].get("status") == "running"), None)
                              or next((key for key in graph_nodes if state["stages"][key].get("status") == "failed"), None)
                              or ("package" if status in {"completed", "needs_attention"} else None))
                if focus_node:
                    selected_stage = focus_node
                    st.session_state[selection_key] = focus_node
            canvas_targets = recipe["targets"]
            canvas_stages = state["stages"]
            canvas_selection = selected_stage
            shared_dialogue = recipe.get("adaptive_sft_version") and "multiturn" in graph_nodes
            if shared_dialogue:
                canvas_targets = [target for target in canvas_targets if target != "multiturn"]
                if canvas_selection == "multiturn":
                    canvas_selection = "sft"
                if canvas_stages["sft"]["status"] == "completed":
                    canvas_stages = {**canvas_stages, "sft": canvas_stages["multiturn"]}
            render_canvas(canvas_spec(canvas_targets, canvas_stages, canvas_selection,
                                      GRAPH_LABELS, STAGE_GLYPHS, recipe.get("node_models"),
                                      language=st.session_state.get("ui_language", "zh"), live=True,
                                      adaptive_turns=recipe.get("conversation_turns") if recipe.get("adaptive_sft_version") else None,
                                      preference_design=recipe.get("preference_design"),
                                      revision_preference_version=(recipe.get("revision_preference") or {}).get("version", 0),
                                      review_advisory_policy_version=recipe.get("review_advisory_policy_version"),
                                      native_sft_review_evolution_version=recipe.get("native_sft_review_evolution_version"),
                                      agent_trajectory_optimization=recipe.get("agent_trajectory_optimization_version") == 1,
                                      sft_reanswer_version=recipe.get("sft_reanswer_version", 0),
                                      reasoning_trim=reasoning_trim_enabled,
                                      node_generation=recipe.get("node_generation"), package_review=recipe.get("package_review"),
                                      qa_director=recipe.get("qa_director"), cpt_processing=recipe.get("cpt_processing"), review_repair=recipe.get("review_repair"),
                                      recipe_version=recipe.get("version", 0), repair_only=bool(recipe.get("repair_inputs")),
                                      source_cleaning=recipe.get("source_cleaning", False),
                                      arithmetic_seed_protocol_version=recipe.get("arithmetic_seed_protocol_version", 0),
                                      cpt_review_policy_version=recipe.get("cpt_review_policy_version", 0),
                                      feedback_branch=(project_feedback_branch(recipe, state, {"active": active},
                                          target=next((target for target in recipe["targets"]
                                              if target != "cpt" or recipe.get("cpt_review_policy_version") != 1
                                              or recipe.get("repair_inputs")), None))
                                          if human_application is not None and "review" in graph_nodes else None),
                                      source_mode=("补全对话推理" if (recipe.get("conversation_reasoning") or {}).get("mode") == "fill_missing"
                                          else "多模态文档" if (recipe.get("document_parser") or {}).get("mode") == "vision"
                                          else "模型辅助文档" if (recipe.get("document_parser") or {}).get("mode") == "model"
                                          else "文档资料" if recipe.get("sources") else "开放需求")),
                          selection_key, key=f"live-canvas:{run_id}", follow_key=follow_key,
                          inspector_key=panel_keys["node"], expanded=True,
                          reveal_key=reveal_key, reveal_target_key=panel_keys["canvas"])
            if st.session_state.pop(f"canvas-feedback:live-canvas:{run_id}", None) is not None and human_application is not None:
                _open_human_correction(human_application, run_id)
        if shared_dialogue and canvas_selection == "sft" and not follow:
            en = st.session_state.get("ui_language", "zh") == "en"
            phases = {"sft": "Opening" if en else "首轮", "multiturn": "Follow-ups" if en else "后续对话"}
            selected_stage = st.radio("SFT", tuple(phases), index=list(phases).index(selected_stage),
                                      format_func=phases.get, horizontal=True, key=f"workflow-phase:{run_id}")
        selected_metrics = state["stages"][selected_stage]
        selected_status, done, total, percent = _stage_numbers(selected_metrics)
        if selected_stage not in active_stages:
            selected_status, done, total, percent = "skipped", 0, 0, 0
        selected_label = (node_display_label(selected_stage, GRAPH_LABELS, recipe.get("node_generation"),
                          source_cleaning=bool(recipe.get("source_cleaning")), recipe_version=recipe.get("version"), targets=recipe["targets"],
                          agent_trajectory_optimization=recipe.get("agent_trajectory_optimization_version") == 1,
                          language=st.session_state.get("ui_language", "zh"))
                          if selected_stage in {"cot", "cpt", "preference", "agent"}
                          else str(selected_metrics.get("label", selected_stage)))
        if selected_stage == 'ingest' and selected_metrics.get('phase') == 'planning':
            passed, quarantined = done, max(0, total - done)
            passed_label, quarantined_label = '已规划任务', '待规划任务'
        elif selected_stage == "ingest":
            passed = int(state.get("input_summary", {}).get("ready", selected_metrics.get('eligible', 0)) or 0)
            quarantined = int(state.get("input_summary", {}).get("quarantined", selected_metrics.get('quarantined', 0)) or 0)
            passed_label, quarantined_label = "可处理输入", "隔离输入"
        elif selected_stage == "director":
            passed, quarantined = done, max(0, total - done)
            passed_label, quarantined_label = "已规划任务", "待规划任务"
        elif selected_stage in {"review", "jev"}:
            passed = int(selected_metrics.get("eligible", 0) or 0)
            quarantined = int(selected_metrics.get("quarantined", 0) or 0)
            passed_label, quarantined_label = "AI 通过", "AI 隔离"
        elif selected_stage == "package":
            review = recipe.get("package_review") or {}
            if (review.get("enabled") and review.get("node") != "jev" and selected_status == "running"
                    and selected_metrics.get("phase") in {"ai_review", "writing_artifacts"}):
                passed = int(selected_metrics.get("eligible", 0) or 0)
                quarantined = int(selected_metrics.get("quarantined", 0) or 0)
                passed_label, quarantined_label = "AI 通过", "AI 隔离"
            else:
                target_quality = state.get("quality", {}).get("targets", {})
                passed = sum(int(row.get("eligible", 0) or 0) for row in target_quality.values())
                quarantined = sum(sum(int(count) for count in row.get("reasons", {}).values())
                                  for row in target_quality.values())
                passed_label, quarantined_label = "导出样本", "需关注记录"
        else:
            passed = int(selected_metrics.get("eligible", 0) or 0)
            quarantined = int(selected_metrics.get("quarantined", 0) or 0)
            passed_label, quarantined_label = "通过质检", "隔离记录"
        output_open_key = f"canvas-open:live-canvas:{run_id}"
        wide_reader = bool(st.session_state.get(f"canvas-wide:live-canvas:{run_id}", False))
        # The canvas positions this native container without moving its widgets
        # out of Streamlit. Keep it mounted so closing does not discard readers.
        with st.container(key=panel_keys["node"]):
            with st.container(key=panel_keys["header"]):
                st.html('<div class="df-run-inspector-head">'
                        f'<b>{html.escape(STAGE_GLYPHS.get(selected_stage, "◈"))}</b><div>'
                        f'<strong>{html.escape(selected_label)}</strong>'
                        f'<small><span>{html.escape(STAGE_STATUS.get(selected_status, selected_status))}</span> · {percent}%</small>'
                        '</div></div>')
                reading, close = st.columns(2, gap="small")
                reading.button("收窄阅读" if wide_reader else "展开阅读",
                               key=f"workflow-wide-output:{run_id}", width="stretch",
                               icon=":material/open_in_full:", on_click=_toggle_run_reader, args=(run_id,))
                close.button("关闭窗口", key=f"close-node-output:{run_id}", width="stretch",
                             icon=":material/close:", on_click=st.session_state.pop, args=(output_open_key, None))
            st.progress(percent / 100, text=f"{done} / {total} 单元")
            route = reasoning_route_description(selected_stage, recipe["targets"], recipe.get("version", 0), recipe.get("node_generation"))
            if route:
                st.caption(route)
            if selected_stage in {"preference", "review", "package"} and selected_preferences(recipe["targets"]):
                st.caption(preference_route(selected_stage, recipe.get("review_repair")))
            if selected_metrics.get("error"):
                st.error(f"节点错误：{_workflow_error(selected_metrics['error'])}")
            st.html('<div class="df-run-section df-run-reader-heading"><div><strong>实时输出</strong></div></div>')
            render_stream_output(application, run_id, selected_stage, reader_height=380 if wide_reader else 220)
            if selected_stage == 'ingest' and selected_metrics.get('phase') == 'planning':
                st.caption("开放需求任务规划：按批完成后再进入生成节点。")
            if selected_stage == "ingest" and (source_library := state.get("source_library")):
                reused, parsed = st.columns(2)
                reused.metric("复用资料解析", source_library.get("hits", 0))
                parsed.metric("本次新解析", source_library.get("misses", 0))
                st.caption("解析结果长期保存，供后续任务复用；资料内容或解析配置改变时另存新版本。")
            if selected_stage in {"jev", "package"} and selected_status == "running":
                phase_label = {"deterministic_checks": "正在核对结构、去重与打包规则。",
                               "preparing_candidates": "正在整理可评审样本，核对结构与去重结果。",
                               "ai_review": "正在逐条 AI 评审；通过和隔离数量实时更新。",
                               "writing_artifacts": ("正在写入训练文件、报告与清单。" if (recipe.get("package_review") or {}).get("node") == "jev" else
                                                     "AI 评审已结束，正在写入训练文件、报告与清单。")}.get(selected_metrics.get("phase"))
                if phase_label:
                    st.caption(phase_label)
            if "cached" in selected_metrics:
                cached = min(done, max(0, int(selected_metrics.get("cached", 0) or 0)))
                with st.container(key=f"workflow-run-cache-statistics:{run_id}"):
                    reused, processed = st.columns(2)
                reused.metric("已复用断点", f"{cached:,}")
                processed.metric("本次新处理", f"{max(0, done - cached):,}")
                st.caption("处理进度包含已校验并复用的断点；新处理单元也可能复用此前保存的模型响应。")
            if selected_metrics.get("batches_total"):
                st.caption(f"批次 {selected_metrics.get('batches_done', 0)} / {selected_metrics['batches_total']}")
                rate = selected_metrics.get("rate_per_minute")
                st.metric("候选 / 分钟", f"{rate:,.0f}" if rate is not None else "—")
                eta = selected_metrics.get("eta_seconds")
                if selected_status == "running" and eta is not None:
                    st.caption(f"预计剩余 {math.ceil(eta / 60):,} 分钟")
                    st.caption("按本次处理速度估算，不计已复用的单元断点；剩余单元仍可能复用模型响应。")
            if passed or quarantined or selected_status in {"completed", "failed", "cancelled"}:
                st.html('<div class="df-run-stat-grid">'
                        f'<div class="df-run-stat"><b>{max(0, passed)}</b><span>{passed_label}</span></div>'
                        f'<div class="df-run-stat"><b>{max(0, quarantined)}</b><span>{quarantined_label}</span></div>'
                        '</div>')
            if selected_stage == "director":
                render_knowledge_memory_summary(state, st.session_state.get("ui_language", "zh"))
            if selected_stage == "director" and state.get("qa_director", {}).get("coverage"):
                language = st.session_state.get("ui_language", "zh")
                coverage = state["qa_director"]["coverage"]
                st.dataframe([
                    {translate_label("问答类型", language): translate_label(TYPE_LABELS.get(kind, kind), language),
                     **{translate_label(label, language): counts.get(field, 0) for field, label in
                        (("planned", "已规划任务"), ("assigned", "已调度"),
                         ("accepted", "生成通过"), ("rejected", "生成隔离"))}}
                    for kind, counts in coverage.items()
                ], hide_index=True, width="stretch")
                st.caption("规划数按任务统计；调度与生成验收数包含 SFT 和多轮目标。最终导出数量另见打包结果。")
            st.html('<div class="df-run-section df-run-recipe-heading"><div><strong>本次节点配方</strong>'
                    '<small>本次运行使用的模型、参数与提示词；修改时请复制为新任务。</small></div></div>')
            render_run_scheduling(backend_application, recipe.get("node_models", {}).get(selected_stage, {}))
            if selected_stage in {"preference", "package"} and selected_preferences(recipe["targets"]):
                st.html(preference_details_html(recipe["targets"], language=st.session_state.get("ui_language", "zh")))
            st.html(_config_html(_stage_configuration(selected_stage, recipe, state)))
            render_run_node_prompts(selected_stage, recipe, run_id)
            if (selected_stage == "review" and (recipe.get("review_repair") or {}).get("mode") == "human"
                    and not (recipe.get("agent_trajectory_optimization_version") == 1 and set(recipe["targets"]) == {"agent"})):
                st.caption("人工评分和内容修正在本节点完成。未评分候选不会导出。")
                if human_application is not None and not active and st.button("打开人工评分与修正",
                        key=f"workflow-human-review:{run_id}", type="primary", width="stretch"):
                    _open_human_correction(human_application, run_id)
    summary = state.get("input_summary") or {}
    if summary:
        with st.container(key=f"workflow-run-input-statistics:{run_id}"):
            st.html(_input_statistics_html(state))
    tabs = st.tabs(["产物与质量", "节点日志", "全部事件", "来源与配方"])
    with tabs[0]:
        render_live_artifacts(application, run_id, state=state, recipe=recipe)
        quality = state.get("quality")
        if quality:
            st.html('<div class="df-run-section"><div><strong>训练产物与质量</strong>'
                    '<small>每个目标只会导出通过对应检查的样本。</small></div></div>')
            st.html(_quality_html(quality["targets"]))
            if quality.get("human_review") == "performed":
                st.caption("本版本包含人工评分和内容修正；未通过要求的候选单独保留。")
            elif (recipe.get("review_repair") or {}).get("mode") == "human":
                st.caption("候选等待人工评分与修正；未评分或未通过的内容不会导出。")
            else:
                st.caption("自动质检候选版本 · 未进行人工审核。开放需求生成的数据依赖模型评审，不能视为已核实的事实。")
            with st.expander("查看未通过原因明细"):
                st.dataframe([{"目标": target.upper(), "通过": info["eligible"], "候选总数": info["total"],
                               "未通过原因": json.dumps(info["reasons"], ensure_ascii=False)}
                              for target, info in quality["targets"].items()], hide_index=True, width="stretch")
            if (human_application is not None and not active and status in {"completed", "needs_attention"}
                    and any(item.get("total", 0) > 0 for target, item in quality["targets"].items() if target in TARGETS)):
                if st.button("打开评分与修正", key=f"workflow-human-reflow:{run_id}", width="stretch",
                    help="打开评分与修正节点。人工评分和编辑内容在同一窗口完成；自动修正只处理选中候选，再次评分，不返回 SFT。"):
                    _open_human_correction(human_application, run_id)
            if has_deliverable_results(state):
                from lib.presentation.streamlit.review_navigation import (
                    review_choices, open_verified_review, open_package,
                )
                review_targets = dict(review_choices(state, {
                    "counts": {target: item.get("eligible", 0)
                               for target, item in quality["targets"].items()},
                    "negative_counts": {"agent": quality["targets"].get("agent", {}).get("negative", 0)},
                }))
                with st.container(key=f"workflow-run-delivery-actions:{run_id}"):
                    package_action, review_action = (st.columns(2, gap="small") if review_targets
                                                      else (st.container(), None))
                with package_action:
                    st.button("查看并打包本次训练数据", on_click=open_package, args=(run_id,),
                              kwargs={"from_fragment": True},
                              type="primary", key=f"zip:{run_id}", width="stretch")
                    if (state.get("production") or {}).get("partial_export"):
                        st.caption("当前为部分交付，只包含已提交轮次的结果。任务仍可恢复，未完成轮次不会计入本次导出。")
                if review_targets:
                    with review_action:
                        if len(review_targets) == 1:
                            review_target = next(iter(review_targets))
                        else:
                            review_target = st.selectbox(
                                "选择审核目标", list(review_targets),
                                format_func=review_targets.__getitem__, key=f"workflow-review-target:{run_id}")
                        st.button("进入当前任务的人工审核", on_click=open_verified_review,
                                  args=(application, run_id, review_target), key=f"workflow-review:{run_id}",
                                  kwargs={"from_fragment": True},
                                  width="stretch")
                if st.session_state.pop(f"workflow-review-error:{run_id}", False):
                    st.error("无法读取或校验任务产物，请检查本次任务文件后重试。")
                st.caption("按目标进入完整样本浏览，支持序号定位与连续翻阅。")
                for target in state["targets"]:
                    eligible = int(quality["targets"].get(target, {}).get("eligible", 0))
                    st.button(TARGET_LABELS.get(target, target.upper()),
                              disabled=eligible <= 0, on_click=_open_sample_browser,
                              args=(run_id, target), key=f"browse-preview:{run_id}:{target}")
                negative_count = int(quality.get("targets", {}).get("agent", {}).get("negative", 0))
                if "agent" in state["targets"] and negative_count:
                    st.caption("失败轨迹单独保存原因和执行证据，不混入通过验证的训练样本。")
                    st.button("浏览 Agent 失败轨迹", on_click=_open_sample_browser,
                              args=(run_id, "agent_negative"), key=f"browse-negative:{run_id}")
            with st.expander("产物保存位置"):
                st.code(application.artifact_location(run_id))
        else:
            st.caption("最终质量汇总在评分与打包完成后出现；已保存的阶段结果可在上方持续查看。")
        if summary.get("quarantined"):
            with st.expander(f"输入隔离记录 · {summary['quarantined']}", expanded=not summary.get("ready")):
                try:
                    rejected = [{"ID": u["id"], "定位": u.get("location", ""), "原因": _workflow_error(u.get("reason", ""))}
                                for u in application.quarantined_inputs(run_id, limit=100)]
                except (OSError, ValueError, KeyError):
                    st.error("无法读取输入隔离记录，请检查本次任务文件。")
                else:
                    st.caption("最多显示前 100 条；完整记录保留在本次产物中。")
                    st.dataframe(rejected, hide_index=True)
    with tabs[1]:
        selected_events = [event for event in state.get("events", []) if event.get("stage") == selected_stage]
        st.html('<div class="df-run-section"><div><strong>运行日志</strong>'
                f'<small>当前筛选：{html.escape(selected_label)} · 最近 {min(len(selected_events), 12)} 条事件</small>'
                '</div><span class="df-run-section-tag">所选节点</span></div>')
        st.html(_events_html(selected_events, node_generation=recipe.get("node_generation")))
    with tabs[2]:
        st.html('<div class="df-run-section"><div><strong>全部运行事件</strong>'
                '<small>按时间倒序展示最近的处理与模型调用事件。</small></div></div>')
        st.html(_events_html(state.get("events", []), limit=60, node_generation=recipe.get("node_generation")))
        with st.expander("技术详情：原始事件与模型用量"):
            st.dataframe(list(reversed(state.get("events", [])[-100:])), hide_index=True, width="stretch")
            st.json({"模型": state.get("models", {}), "调用与 token": state.get("usage", {})})
    with tabs[3]:
        st.html('<div class="df-run-section"><div><strong>来源与运行配方</strong>'
                '<small>配方和来源快照已固定，可用于核对与重新运行。</small></div></div>')
        st.html(_config_html({"来源文件": [UntranslatedText(source.get("name", source.get("file", "")))
                                                for source in recipe.get("sources", [])] or ["开放需求"],
                              "开放需求": (UntranslatedText(recipe["brief"][:180] + "…" if len(recipe["brief"]) > 180
                                                       else recipe["brief"]) if recipe.get("brief") else "未填写"),
                              "训练目标": [TARGET_LABELS.get(target, target.upper()) for target in recipe.get("targets", [])],
                              "任务数": recipe.get("tasks"), "处理上限": recipe.get("max_units")}))
        with st.expander("技术详情：完整配方 JSON"):
            from lib.presentation.streamlit.workflow_recipe_controls import render_recipe_download
            render_recipe_download(recipe, run_id)

    reveal = st.session_state.get(reveal_key)
    if isinstance(reveal, dict) and reveal.get("node") == selected_stage:
        # The existing canvas bridge waits for this fragment's complete native
        # layout. Its matched receipt survives extra reruns, then completes or
        # cancels once; ordinary follow updates never request page scrolling.
        st.html('<span class="df-workflow-setup-reveal" data-serial="'
                + html.escape(str(reveal["serial"]), quote=True) + '" hidden></span>')


def _commit_draft_fields(workspace, changes, *, expected=None):
    """Persist explicit edits and their recovery snapshot before publishing them."""
    draft_key = f"workflow-form-draft:{workspace}"
    candidate = {**st.session_state.get(draft_key, {}), **deepcopy(changes)}
    application = st.session_state.get(f"workflow-draft-application:{workspace}")
    try:
        if application is not None:
            if expected is None:
                application.replace(candidate)
            else:
                candidate = application.compare_update(changes, expected)
    except CreationDraftConflict:
        try:
            st.session_state[draft_key] = application.load()
        except (OSError, ValueError, Timeout):
            pass  # Keep the edit and report the conflict when refresh is unavailable.
        raise
    except (OSError, ValueError, Timeout):
        return False
    st.session_state[draft_key] = candidate
    for key, value in changes.items():
        st.session_state[key] = deepcopy(value)
    st.session_state.pop(f"workflow-draft-error:{workspace}", None)
    return True


def _save_draft_value(workspace, key):
    draft_key = f"workflow-form-draft:{workspace}"
    previous = st.session_state.get(draft_key, {})
    if st.session_state[key] is None and not key.startswith("workflow-agent-experience-parent:"):
        if key in previous:
            st.session_state[key] = previous[key]
        return
    if (key in previous and previous[key] == st.session_state[key]
            and not st.session_state.get(f"workflow-draft-error:{workspace}")):
        return
    st.session_state[draft_key] = {
        **previous, key: deepcopy(st.session_state[key])}
    application = st.session_state.get(f"workflow-draft-application:{workspace}")
    if application is not None:
        try:
            # A previous autosave may have failed. Flush the whole validated
            # session form before clearing its error, rather than silently
            # dropping that earlier edit when an unrelated field saves.
            application.replace(st.session_state[draft_key])
            st.session_state.pop(f"workflow-draft-error:{workspace}", None)
        except (OSError, ValueError, Timeout):
            st.session_state[f"workflow-draft-error:{workspace}"] = True


def _creation_selection(workspace):
    """Snapshot entry choices only; sources, models and prompts stay shared."""
    draft = st.session_state.get(f"workflow-form-draft:{workspace}", {})
    def current(key, default):
        return deepcopy(st.session_state.get(key, draft.get(key, default)))
    preset = current(f"workflow-preset:{workspace}", "自动推荐")
    return {
        "workflow-preset": preset,
        "workflow-targets": current(f"workflow-targets:{workspace}:{preset}", list(PRESETS.get(preset, ()))),
        "workflow-source-mode": current(f"workflow-source-mode:{workspace}", "文档资料"),
        "workflow-director-enabled": current(f"workflow-director-enabled:{workspace}", True),
        "workflow-director-mode": current(f"workflow-director-mode:{workspace}", "adaptive"),
    }


def _remember_creation_selection(workspace, mode):
    mode_id = {"自动生成": "auto", "人工问答增强": "human"}.get(mode)
    if mode_id is None:
        return
    # These remain ordinary validated draft fields. No run recipe or storage
    # version changes; legacy drafts simply lack the optional scoped values.
    for field, value in _creation_selection(workspace).items():
        key = f"{field}:{workspace}:creation:{mode_id}"
        st.session_state[key] = value
        _save_draft_value(workspace, key)


def _restore_creation_selection(workspace, mode):
    mode_id = {"自动生成": "auto", "人工问答增强": "human"}.get(mode)
    if mode_id is None:
        return
    draft = st.session_state.get(f"workflow-form-draft:{workspace}", {})
    selection = _creation_selection(workspace)
    if f"workflow-preset:{workspace}:creation:{mode_id}" in draft:
        selection = {field: deepcopy(draft.get(f"{field}:{workspace}:creation:{mode_id}", value))
                     for field, value in selection.items()}
    elif mode == "人工问答增强":
        selection.update({
            "workflow-director-enabled": True,
            "workflow-director-mode": "adaptive",
            "workflow-preset": "自选目标",
            "workflow-targets": [target for target in selection["workflow-targets"] if target in HUMAN_QA_TARGETS] or ["sft"],
            "workflow-source-mode": "开放需求",
        })
    for field, value in selection.items():
        key = f"{field}:{workspace}" + (f":{selection['workflow-preset']}" if field == "workflow-targets" else "")
        st.session_state[key] = value
        _save_draft_value(workspace, key)


def _change_creation_mode(workspace):
    key = f"workflow-creation-mode:{workspace}"
    draft = st.session_state.get(f"workflow-form-draft:{workspace}", {})
    if st.session_state[key] is None:
        st.session_state[key] = draft.get(key, "自动生成")
        return
    previous_mode = draft.get(key, "自动生成")
    mode = st.session_state[key]
    if previous_mode != mode:
        _remember_creation_selection(workspace, previous_mode)
    _save_draft_value(workspace, key)
    enabled_key = f"workflow-human-enabled:{workspace}"
    st.session_state[enabled_key] = mode == "人工问答增强"
    _save_draft_value(workspace, enabled_key)
    if previous_mode != mode:
        _restore_creation_selection(workspace, mode)
    if mode == "人工问答增强":
        st.session_state[f"canvas-open:setup-canvas:{workspace}"] = False


def _use_repair_route(workspace, pairing_preset):
    changes = repair_route_settings(workspace, only_real=not pairing_preset)
    if not review_repair_snapshot(workspace, ["sft"]).get("guided_rounds"):
        changes[f"workflow-review-repair-guided-rounds:{workspace}"] = 2
    if not _commit_draft_fields(workspace, changes):
        st.session_state[f"workflow-draft-error:{workspace}"] = True


def _change_workflow(workspace, key):
    _save_draft_value(workspace, key)
    st.session_state[f"canvas-open:setup-canvas:{workspace}"] = False


def _select_candidate_count(workspace, count):
    key = f"workflow-count:{workspace}"
    st.session_state[key] = count
    _save_draft_value(workspace, key)


def _draft_number(label, minimum, maximum, default, *, key, **options):
    """Keep inputs when Streamlit removes a conditional or off-page widget."""
    workspace = st.session_state["ws"]
    draft = st.session_state.get(f"workflow-form-draft:{workspace}", {})
    if key not in st.session_state:
        st.session_state[key] = draft.get(key, default)
    return st.number_input(label, minimum, maximum, value=None, key=key,
                           on_change=_save_draft_value, args=(workspace, key), **options)


def _draft_name(default, workspace):
    key = f"workflow-name:{workspace}"
    draft = st.session_state.get(f"workflow-form-draft:{workspace}", {})
    if key not in st.session_state:
        st.session_state[key] = draft.get(key, default)
    if key not in draft:
        _save_draft_value(workspace, key)
    return st.text_input("任务名称", value=None, key=key, max_chars=100,
                         on_change=_save_draft_value, args=(workspace, key))


def _draft_brief(label, *, key, **options):
    workspace = st.session_state["ws"]
    draft = st.session_state.get(f"workflow-form-draft:{workspace}", {})
    if key not in st.session_state:
        st.session_state[key] = draft.get(key, "")
    return st.text_area(label, value=None, key=key, max_chars=20000,
                        on_change=_save_draft_value, args=(workspace, key), **options)


def _save_web_connection(workspace, application):
    key = f"workflow-web-api-key:{workspace}"
    value = st.session_state.get(key, "").strip()
    if not value:
        st.session_state[f"workflow-web-save-result:{workspace}"] = "empty"
        return
    try:
        application.save_web_research_connection(value)
    except (OSError, ValueError, Timeout):
        st.session_state[f"workflow-web-save-result:{workspace}"] = "error"
    else:
        st.session_state[f"workflow-web-save-result:{workspace}"] = "saved"
        st.session_state.pop(f"workflow-web-check-result:{workspace}", None)
    finally:
        # The widget is a temporary entry field, not a second credential store.
        st.session_state[key] = ""


def _draft_web_control(workspace, application: WorkflowApplication, *, configured: bool,
                       connection: dict | None = None):
    """Explicit public topics, never an implicit copy of the private brief."""
    draft = st.session_state.get(f"workflow-form-draft:{workspace}", {})
    enabled_key = f"workflow-web-research-enabled:{workspace}"
    consent_key = f"workflow-web-research-session-consent:{workspace}"
    if enabled_key not in st.session_state:
        st.session_state[enabled_key] = st.session_state.get(consent_key, False)
    connection = connection or {}
    revision = connection.get("connection_revision", configured)
    section_heading("联网资料", "输入解析节点的可选规划线索", "⌕")
    status_column, check_column = st.columns([2, 1], vertical_alignment="center", gap="small")
    with status_column:
        if configured:
            st.caption("Brave Search · 已保存本机检索连接" if connection.get("key_source") == "local"
                       else "Brave Search · 已检测到运行环境中的检索密钥")
        else:
            st.caption("Brave Search · 未配置，可在下方保存检索连接。")
    with check_column:
        check_clicked = st.button("检查 Brave 连接", key=f"workflow-web-check:{workspace}",
                                  use_container_width=True,
                                  disabled=not configured,
                                  help="仅在点击时向 Brave 发送固定公开词 Brave Search；不会发送需求、上传资料或下方检索词。")
    with st.expander("配置检索连接", expanded=bool(st.session_state[enabled_key] and not configured)):
        secret_key = f"workflow-web-api-key:{workspace}"
        st.text_input("Brave Search API 密钥", type="password", key=secret_key,
                      help="仅保存在本机连接中，不进入工作草稿、任务配方或导出文件。")
        st.button("保存检索连接", key=f"workflow-web-save:{workspace}",
                  on_click=_save_web_connection, args=(workspace, application), width="stretch")
        st.caption("保存后立即生效，无需重启。保存不会发起检索。")
    save_result = st.session_state.pop(f"workflow-web-save-result:{workspace}", None)
    if save_result == "saved":
        st.success("检索连接已保存，可检查连接或继续配置任务。")
    elif save_result == "error":
        st.error("检索连接未保存。请检查密钥与本机存储后重试。")
    elif save_result == "empty":
        st.warning("请先填写 Brave Search API 密钥。")
    if connection.get("connection_error"):
        st.warning("本机检索连接无法读取，请检查本机存储后重试。")
    result_key = f"workflow-web-check-result:{workspace}"
    if check_clicked:
        with st.spinner("正在检查 Brave 连接…"):
            st.session_state[result_key] = (revision, application.check_web_research_connection())
    prior = st.session_state.get(result_key)
    if isinstance(prior, tuple) and len(prior) == 2 and prior[0] == revision:
        if prior[1] == "ready":
            st.success("上次检查：Brave Search 连接可用。")
        elif prior[1] == "not_configured":
            st.warning("上次检查：未检测到检索密钥。")
        elif prior[1] == "unavailable":
            st.error("上次检查未通过；请检查密钥、网络或 Brave 服务状态。")
    enabled = st.checkbox("联网查找公开资料", key=enabled_key,
                          on_change=_save_web_consent, args=(workspace, enabled_key),
                          help="仅将你填写的公开检索主题发送给网页检索服务；需求全文和上传资料不会作为检索词发送。检索结果只作规划线索，不代表事实已核验。")
    if not enabled:
        return None, False
    st.caption("仅将你填写的公开检索主题发送给网页检索服务；需求全文和上传资料不会作为检索词发送。检索结果只作规划线索，不代表事实已核验。")
    query_key = f"workflow-web-research-query:{workspace}"
    if query_key not in st.session_state:
        st.session_state[query_key] = draft.get(query_key, "")
    query = st.text_input("公开检索词", value=None, key=query_key, max_chars=160,
                          placeholder="例如：设备维护安全规范",
                          on_change=_save_draft_value, args=(workspace, query_key))
    count_key = f"workflow-web-research-count:{workspace}"
    with st.expander("更多检索设置（可选）"):
        count = _draft_number("检索结果上限", 1, 5, 3, key=count_key)
        more_key = f"workflow-web-research-more:{workspace}"
        if more_key not in st.session_state:
            st.session_state[more_key] = draft.get(more_key, "")
        more_text = st.text_area("补充公开检索主题（每行一个，最多 4 个）", value=None,
                                 key=more_key, max_chars=700,
                                 placeholder="例如：设备检修风险\n维护记录质量规范",
                                 on_change=_save_draft_value, args=(workspace, more_key))
        st.caption("每个主题最多保留所设数量的结果；大任务会轮换线索，不会把需求全文自动发送出去。")
    more_queries = [line.strip() for line in more_text.splitlines() if line.strip()]
    too_many = len(more_queries) >= MAX_QUERIES
    if too_many:
        st.warning("补充公开主题最多 4 个。请合并或删减后再开始。")
    unavailable = not query.strip() or not configured or too_many
    if not configured:
        st.warning("请先展开配置检索连接，保存 Brave Search 密钥。")
    elif not query.strip():
        st.warning("请填写可公开的检索词，不要粘贴需求全文或私有资料。")
    config = {"provider": "brave", "query": query.strip(), "count": int(count)}
    if more_queries:
        config["more_queries"] = more_queries
    return config, unavailable


def _save_web_consent(workspace, key):
    # Consent is deliberately session-only; a new browser session starts offline.
    st.session_state[f"workflow-web-research-session-consent:{workspace}"] = bool(st.session_state[key])


def _restore_selection(workspace, key, default, choices):
    draft = st.session_state.get(f"workflow-form-draft:{workspace}", {})
    value = st.session_state.get(key, draft.get(key, default))
    if isinstance(default, list):
        value = [item for item in value if item in choices] if isinstance(value, list) else list(default)
    elif value not in choices:
        value = default
    st.session_state[key] = value
    _save_draft_value(workspace, key)


def _uploader_key(workspace, source_mode):
    serial = st.session_state.get(f"upload-batch:{workspace}:{source_mode}", 0)
    base = f"workflow-upload:{workspace}:{source_mode}"
    return f"{base}:{serial}" if serial else base


def _select_batch_sources(workspace, sources_key, paths):
    st.session_state[sources_key] = list(paths)
    _save_draft_value(workspace, sources_key)


def _cache_source_uploads(cache, workspace, source_mode):
    """Save dropped files once, then select their durable paths for this task."""
    key = _uploader_key(workspace, source_mode)
    error_key = f"workflow-upload-error:{workspace}:{source_mode}"
    uploads = st.session_state.get(key) or []
    st.session_state.pop(error_key, None)
    if not uploads:
        return
    single_source = source_mode == "自定义分支"
    if single_source:
        uploads = [uploads]
    try:
        rows = cache.store((upload.name, upload.getvalue()) for upload in uploads)
    except (ValueError, OSError, Timeout) as error:
        st.session_state[error_key] = str(error)
        return
    sources_key = f"workflow-sources:{workspace}:{source_mode}"
    selected = [] if single_source else st.session_state.get(sources_key, [])
    paths = list(dict.fromkeys(row["path"] for row in rows))
    _select_batch_sources(workspace, sources_key, dict.fromkeys([*selected, *paths]))
    # Streamlit otherwise sends all previous uploads again on the next drop,
    # reselecting files the operator explicitly removed from this batch.
    st.session_state[f"latest-upload:{workspace}:{source_mode}"] = paths
    serial = f"upload-batch:{workspace}:{source_mode}"
    st.session_state[serial] = st.session_state.get(serial, 0) + 1


def _upload_cache_error(error):
    if error in {"upload_too_large", "upload_batch_too_large"}:
        return "资料未保存：单文件最多 50 MiB，一次上传合计最多 200 MiB。"
    if error in {"empty_upload", "empty_upload_batch"}:
        return "资料未保存：文件内容为空，请选择有内容的文件。"
    if error in {"invalid_upload_name", "unsupported_upload_type", "invalid_upload_content"}:
        return "资料未保存：请检查文件名和格式，支持 PDF、DOCX、TXT、Markdown、TeX、JSON、JSONL 和图片。"
    return "资料未保存：无法写入本机缓存，请检查存储位置后重新上传。"


def render_workbench(application: WorkflowApplication, begin, model_application, *,
                     draft_application: CreationDraftApplication | None = None,
                     backend_application=None, input_cache=None, manual_application=None, document_preview=None,
                     knowledge_application=None, prompt_library=None, human_application=None,
                     conversation_importer=None, control_suggestions=None, branch_root: Path | None = None):
    page_header("数据生成工作台", "选择数据源和任务，按工作流生成所需的训练数据。")
    en = st.session_state.get("ui_language") == "en"
    st.html(workbench_style(st.session_state.get("ui_language", "zh")))
    ws = st.session_state["ws"]
    # Restore before the mode selector so a human-design draft opens in its
    # actual mode on a new browser session.
    if draft_application is not None:
        st.session_state[f"workflow-draft-application:{ws}"] = draft_application
        draft_key = f"workflow-form-draft:{ws}"
        if not st.session_state.get(f"workflow-draft-loaded:{ws}"):
            try:
                saved = draft_application.load()
                st.session_state[draft_key] = {**saved, **st.session_state.get(draft_key, {})}
                st.session_state[f"workflow-draft-loaded:{ws}"] = True
            except (OSError, ValueError):
                st.session_state[f"workflow-draft-error:{ws}"] = True
    initialize_agent_processing(ws, save_field=_save_draft_value)
    with st.container(key="workbench-entry-bar"):
        mode_column, navigation_column = st.columns([3, 1], gap="medium", vertical_alignment="center")
    with mode_column:
        creation_key = f"workflow-creation-mode:{ws}"
        modes = ["自动生成", "人工问答增强"] + (["人工制作图文"] if manual_application is not None else [])
        saved = st.session_state.get(f"workflow-form-draft:{ws}", {})
        if creation_key not in st.session_state:
            st.session_state[creation_key] = saved.get(creation_key, "人工问答增强" if saved.get(f"workflow-human-enabled:{ws}") else "自动生成")
        if st.session_state[creation_key] not in modes:
            st.session_state[creation_key] = "自动生成"
        # Home shortcuts set the entry mode before this widget is rendered.
        # Keep that explicit choice durable even when an older mode is saved.
        _save_draft_value(ws, creation_key)
        human_key = f"workflow-human-enabled:{ws}"
        st.session_state[human_key] = st.session_state[creation_key] == "人工问答增强"
        _save_draft_value(ws, human_key)
        creation_mode = st.segmented_control(
            "制作方式", modes, default=None, key=creation_key,
            label_visibility="collapsed", on_change=_change_creation_mode, args=(ws,),
        )
    if creation_mode == "人工制作图文" and manual_application is not None:
        from lib.presentation.streamlit.manual_dataset_page import render_manual_datasets
        render_manual_datasets(manual_application, ws, show_title=False)
        return
    if notice := st.session_state.pop(f"workflow-reuse-notice:{ws}", None):
        st.success("已复制到新草稿，可直接修改后运行。联网检索需重新开启。")
        if notice.get("missing_sources"):
            st.warning("部分来源无法匹配本机文件，请重新选择或上传。")
            st.caption(UntranslatedText("、".join(notice["missing_sources"][:5])))
        if notice.get("evaluation_references_omitted"):
            st.info("评测参照未复制，请在需要时重新添加。")
    if draft_application is not None:
        if st.session_state.get(f"workflow-draft-error:{ws}"):
            st.warning("配置草稿未能保存或恢复。当前修改仍保留在会话中。")
    entry_target = st.session_state.pop(f"workflow-entry-target:{ws}", None)
    if entry_target in TARGETS:
        # A named entry chooses that exact output. Old edits to a quick plan
        # must not silently override the goal the user has just selected.
        entry_values = {f"workflow-preset:{ws}": "自选目标",
                        f"workflow-targets:{ws}:自选目标": [entry_target]}
        if entry_target in {"cpt", "agent"}:
            entry_values[f"workflow-source-mode:{ws}"] = "文档资料" if entry_target == "cpt" else "Agent 上下文"
        elif st.session_state.get(f"workflow-source-mode:{ws}", saved.get(f"workflow-source-mode:{ws}")) == "自定义分支":
            entry_values[f"workflow-source-mode:{ws}"] = "文档资料"
        for entry_key, entry_value in entry_values.items():
            st.session_state[entry_key] = entry_value
            _save_draft_value(ws, entry_key)
    preset_key = f"workflow-preset:{ws}"
    previous_draft = st.session_state.get(f"workflow-form-draft:{ws}", {})
    if st.session_state.get(preset_key, previous_draft.get(preset_key)) == "多轮对话":
        # Keep the user's other target choices when reopening an older draft.
        legacy_targets = f"workflow-targets:{ws}:多轮对话"
        st.session_state[preset_key] = "自选目标"
        st.session_state[f"workflow-targets:{ws}:自选目标"] = st.session_state.get(
            legacy_targets, previous_draft.get(legacy_targets, ["sft"]))
    _restore_selection(ws, preset_key, "自动推荐", PRESETS)
    source_key = f"workflow-source-mode:{ws}"
    source_modes = ("文档资料", "Agent 上下文", "知识库检索", "开放需求")
    if branch_root is not None and creation_mode == "自动生成":
        source_modes += ("自定义分支",)
    _restore_selection(ws, source_key, "文档资料", source_modes)
    def source_label(mode):
        name = {"开放需求": "开放问答与需求", "文档资料": "文档与图片"}.get(mode, mode)
        label = translate_label(name, "en" if en else "zh")
        return label + " · TXT / Markdown" if mode == "自定义分支" else label

    source_mode = st.segmented_control(
        "选择来源类型", source_modes, required=True, label_visibility="collapsed",
        format_func=source_label,
        default=None, key=source_key, on_change=_change_source_mode, args=(ws, source_key),
        help="按来源选择合适的输入；文档或 Agent 记录还可以附加生成要求。",
    ) or "文档资料"
    source_scope = source_mode
    document_branch = None
    embeddings_ready = True
    if source_mode == "自定义分支":
        from lib.contexts.workflows.application.document_branches import knowledge_sft_options
        from lib.presentation.streamlit.workflow_branches import render_branches
        selection = render_branches(application, ws, branch_root, save_field=_save_draft_value)
        if selection is None:
            return
        document_branch, embeddings_ready = selection
        if not embeddings_ready:
            st.warning(_workflow_error("document_embeddings_unavailable"))
        # Keep the branch's selection separate from the ordinary document draft.
        source_mode = "文档资料"
    recorded_conversations = False
    conversation_import_unavailable = False
    # Keep the actual source selection before its processing graph. Populate
    # this slot after parser settings are known without duplicating inputs.
    source_slot = st.container(key="workbench-source-entry")
    source_extensions = ({".txt", ".md"} if document_branch else
                         {".pdf", ".docx", ".txt", ".md", ".tex", ".latex", ".png", ".jpg", ".jpeg", ".webp"} if source_mode == "文档资料"
                         else {".json", ".jsonl"} if source_mode == "Agent 上下文" else set())
    files = application.source_files(ws, suffixes=frozenset(source_extensions), limit=5000) if source_extensions else []
    file_labels = {row["path"]: row["label"] for row in files}
    sources_key = f"workflow-sources:{ws}:{source_scope}"
    saved_sources = st.session_state.get(sources_key, st.session_state.get(f"workflow-form-draft:{ws}", {}).get(sources_key, []))
    unavailable_sources = 0
    # The bounded inventory must not silently erase valid selections from a
    # saved draft or a library handoff beyond its first 5,000 files.
    for saved_source in saved_sources if isinstance(saved_sources, list) and source_extensions and document_preview is not None else []:
        if isinstance(saved_source, str) and saved_source not in file_labels:
            try:
                safe_source = document_preview.describe(saved_source, frozenset(source_extensions))
                file_labels[saved_source] = safe_source["label"]
            except (OSError, ValueError):
                unavailable_sources += 1
    with st.container(border=True, key="workbench-targets"):
        task_column, target_preset = st.columns([2, 1], gap="medium", vertical_alignment="top")
        with task_column:
            name = render_task(ws, application, render_name=_draft_name, save=_save_draft_value)
        allowed = available_targets(TARGETS, source_mode, creation_mode)
        # Keep incompatible legacy selections visible for correction, without
        # silently overwriting a saved draft when its source changes.
        workflows = [key for key, defaults in PRESETS.items()
                     if set(defaults) <= set(allowed) or key == st.session_state[preset_key]]
        preset_labels = {value: _preset_label(value, ws) for value in workflows}
        with target_preset:
            if document_branch:
                preset = "自动推荐"
                st.selectbox("工作流", ["知识应用 · 多轮 SFT"], disabled=True, key=f"document-preset:{ws}")
            else:
                preset = st.selectbox("工作流", workflows, key=preset_key,
                    format_func=preset_labels.__getitem__,
                    on_change=_change_workflow, args=(ws, preset_key),
                    help="按来源选择工作流，可增减入库格式。切换回来会恢复该流程上次选择的格式。")
        target_key = f"workflow-targets:{ws}:{source_scope if document_branch else preset}"
        target_defaults = [target for target in PRESETS[preset] if target in TARGETS]
        _restore_selection(ws, target_key, target_defaults, TARGETS)
        if "multiturn" in st.session_state[target_key]:
            st.session_state[target_key] = list(dict.fromkeys(
                "sft" if target == "multiturn" else target for target in st.session_state[target_key]))
            _save_draft_value(ws, target_key)
        target_options = [target for target in TARGETS if target != "multiturn"
                          and (target in allowed and target != "cot" or target in st.session_state[target_key])]
        if document_branch:
            target_options = ["sft"]
            st.session_state[target_key] = target_options
        targets = st.pills(
            "入库格式", target_options, default=None, disabled=bool(document_branch),
            format_func=lambda target: translate_label(TARGET_LABELS.get(target, target.upper()), "en" if en else "zh"),
            key=target_key, selection_mode="multi", wrap=True,
            on_change=_save_draft_value, args=(ws, target_key),
            help="可同时入库多种数据。未选中的中间产物不单独入库。百炼、TRL 等平台格式可在输出打包时转换。",
        ) or []
        invalid_targets = set(targets) - set(allowed)
        if invalid_targets:
            mismatch = ", ".join(translate_label(TARGET_LABELS[target], "en" if en else "zh")
                                 for target in targets if target in invalid_targets)
            st.caption(("Incompatible with this source or authoring mode" if en else "当前来源或制作方式不支持") +
                       " · " + mismatch)
        if invalid_targets or (set(targets) != set(target_defaults) and preset != "自选目标"):
            compatible = [target for target in targets if target in allowed]
            with st.container(horizontal=True, gap="small"):
                if invalid_targets:
                    st.button("仅保留兼容的格式" if compatible else "改用 SFT 指令对话",
                              key=f"launch-compatible:{ws}", on_click=_commit_draft_fields,
                              args=(ws, {target_key: compatible or ["sft"]}))
                    if "agent" in invalid_targets and creation_mode == "自动生成":
                        st.button("Agent 轨迹需要上下文记录，切换输入类型 ↗",
                                  key=f"workflow-agent-source-fix:{ws}",
                                  on_click=_choose_source_mode, args=(ws, "Agent 上下文"))
                if (target_defaults and set(target_defaults) <= set(allowed)
                        and (not invalid_targets or set(compatible or ["sft"]) != set(target_defaults))):
                    st.button("恢复工作流默认格式", key=f"launch-reset:{ws}", on_click=_commit_draft_fields,
                              args=(ws, {target_key: target_defaults}), icon=":material/undo:")
        if "cot" in targets:
            en = st.session_state.get("ui_language", "zh") == "en"
            st.caption("This draft uses a separate CoT stage. Merge its style into SFT and multi-turn generation to return reasoning and answers together. Saved runs stay unchanged."
                       if en else "此草稿仍有独立 CoT 节点。可将其风格并入 SFT / 多轮生成，让推理和答案同次输出；已有任务不受影响。")
            st.button("Merge CoT into generation" if en else "将 CoT 并入生成节点",
                      key=f"workflow-integrate-cot:{ws}", on_click=integrate_cot_draft,
                      args=(ws, target_key, _save_draft_value))
        receipt = st.session_state.get(f"conversation-import:{ws}:confirmed")
        if source_mode == "Agent 上下文" and creation_mode == "自动生成":
            import_target = "agent" if set(targets) == {"agent"} else "sft"
            references = st.session_state.get(f"workflow-form-draft:{ws}", {}).get(
                f"workflow-conversation-imports:{ws}", {})
            selected_references = {path: references[path] for path in saved_sources if path in references}
            if selected_references and conversation_importer is not None:
                try:
                    conversation_importer.authenticate_sources(selected_references, target=import_target)
                    recorded_conversations = set(saved_sources) <= set(selected_references)
                except (OSError, ValueError, RuntimeError, Timeout):
                    conversation_import_unavailable = True
            elif isinstance(receipt, dict) and receipt.get("target") == import_target:
                recorded_paths = {row["path"] for row in receipt.get("rows", []) if isinstance(row, dict) and "path" in row}
                recorded_conversations = bool(saved_sources) and set(saved_sources).issubset(recorded_paths)
        arithmetic_only = set(targets) == {"gsm8k"}
        cpt_only = set(targets) == {"cpt"}
        adaptive_sft = "sft" in targets and source_mode != "Agent 上下文"
        conversation_turns = 1
        controls = st.columns([1.1, 1, 1, 1], gap="medium", vertical_alignment="bottom")
        style_column, turn_control, count_column, trim_option = controls
        if not adaptive_sft:
            count_column = turn_control if "sft" in targets else style_column
        if adaptive_sft:
            en = st.session_state.get("ui_language", "zh") == "en"
            with turn_control:
                conversation_turns = _draft_number(
                    "每段最多轮数", 2 if document_branch else 1, 10, 3,
                    key=f"workflow-turns:{ws}:自定义分支" if document_branch else f"workflow-turns:{ws}",
                    help=("对话从实际回答出发逐轮追问，每段对话计一条样本。" if document_branch else
                          "One turn is one user message and its reply. Set 1 for single-turn only. "
                          "With a higher limit, follow-ups depend on the actual reply. Each dialogue counts once."
                          if en else "一次用户发言和一次回答算一轮。设为 1 只生成单轮。上限更高时，用户根据实际回答决定是否追问，整段对话只计一次。"))
        if "gsm8k" in targets and not arithmetic_only:
            st.caption("模板算术题独立生成，不使用解析后的正文。文档中的数学问题请使用 SFT / CoT。")
        if cpt_only and source_mode != "开放需求":
            st.caption("CPT 清洗完成后直接打包，仍执行结构、隐私与去重检查；不再进入生成后的评分与修正。")
        if set(targets).intersection({"sft", "cot"}):
            with trim_option:
                reasoning_trim = render_trim_toggle(ws, targets, save_field=_save_draft_value)
        else:
            reasoning_trim = trim_snapshot(ws, eligible=False)
        if recorded_conversations:
            qa_director = {"enabled": False}
            st.caption("导入对话保留原有问题与轮次，无需配置对话指导员。")
        else:
            qa_director = render_director_requirement(ws, targets, save_field=_save_draft_value, explain=False)
        if creation_mode == "人工问答增强":
            qa_director = {**qa_director, "human_augmentation": {"enabled": False}}
        pairing_preset = preset == "问答与返修偏好" and "dpo" in targets
        preferences = (preference_design_snapshot(ws, real_revisions=pairing_preset)
                       if selected_preferences(targets) else None)
        review_targets = targets if source_mode != "Agent 上下文" else ()
        draft_generation = generation_snapshot(ws, ["sft"])
        document_qa = (uses_shared_source_cleaning(targets, source_mode=source_mode) and not recorded_conversations
                       and not selected_preferences(targets) and "sft" in review_targets
                       and (document_branch or draft_generation["sft"].get("answer_mode") == "native_joint")
                       and builtin_document_review(ws, source_scope))
        review_repair = review_repair_snapshot(ws, review_targets, documents=document_qa)
        if document_branch:
            # Show the same graph and model roles as create_run without replacing
            # the user's normal document-generation, review or director settings.
            if document_branch["id"] == "zhouyi":
                qa_director["user_languages"] = ["zh"]
            if st.session_state.get(f"workflow-director-recitation:{ws}",
                                    previous_draft.get(f"workflow-director-recitation:{ws}", False)):
                qa_director["recitation"] = True
            branch_options = knowledge_sft_options(
                node_generation=draft_generation, qa_director=qa_director, review_repair=review_repair)
            qa_director = branch_options["qa_director"]
            draft_generation = branch_options["node_generation"]
            review_repair = branch_options["review_repair"]
            if document_qa:
                review_repair.update(document_review_snapshot(ws))
        package_review = (package_review_snapshot(ws) if not cpt_only and review_repair["mode"] == "auto"
                          else {"enabled": False, "node": "jev"})
        source_cleaning = uses_shared_source_cleaning(targets, source_mode=source_mode)
        native_generation_version = int(any(config.get("answer_mode") == "native_joint" for config in draft_generation.values()))
        native_cot_conflict = "cot" in targets and draft_generation.get("sft", {}).get("answer_mode") == "native_joint"
        draft_recipe_version = 42 if native_generation_version else 20 if qa_director.get("question_separation") is True else 19
        graph_nodes, graph_edges = execution_graph(targets, reasoning_trim=reasoning_trim["enabled"],
                                                   node_generation=draft_generation,
                                                   native_generation_version=0 if native_cot_conflict else native_generation_version,
                                                   qa_director=qa_director, package_review=package_review, recipe_version=draft_recipe_version,
                                                   source_cleaning=source_cleaning, review_repair=review_repair,
                                                   arithmetic_seed_protocol_version=1, cpt_review_policy_version=1)
        if not targets:
            st.html(_workflow_dependency_summary_html(targets, graph_nodes, graph_edges))
        if native_cot_conflict:
            st.warning("Choose “Merge CoT into generation” above, or restore standard SFT generation. An existing independent CoT configuration cannot be silently replaced."
                       if st.session_state.get("ui_language", "zh") == "en" else
                       "请点击上方「将 CoT 并入生成节点」，或把 SFT 改回普通生成。旧的独立 CoT 配置不能被静默覆盖，处理后才能启动。")
        if "agent" in targets and "agent" in allowed:
            st.caption("Agent 优化保留最终答案与工具证据；处理方式、模型和指令在 Agent 节点配置。"
                       if agent_optimization_snapshot(ws) else
                       "Agent 正例需要完整的已记录工具轨迹；请在 Agent 节点选择验证方式并查看支持范围。")
        if qa_director["enabled"] and source_mode == "Agent 上下文":
            st.caption("已有完整对话保留原文并绕过指导员；指导员只设计文档与开放需求生成的新互动。")
    model_issues = []
    review_agent_runtime = None
    sft_output_style = None
    if "sft" in targets:
        style_key = f"workflow-sft-output-style:{ws}"
        draft_key = f"workflow-sft-output-style-draft:{ws}"
        if draft_key not in st.session_state:
            saved = st.session_state.get(f"workflow-form-draft:{ws}", {})
            st.session_state[draft_key] = saved.get(style_key, application.default_sft_output_style())
        if style_key not in st.session_state:
            st.session_state[style_key] = st.session_state[draft_key]
        with style_column:
            sft_output_style = st.selectbox(
                "SFT 训练文件格式", ("separated", "drop"), key=style_key,
                on_change=_save_sft_output_style, args=(ws,),
                format_func=lambda value: translate_label(
                    "分字段保留推理" if value == "separated" else "只保留答案", "en" if en else "zh"),
                help="只改变 SFT 主文件。审核证据、原始推理和单独生成的双模式副本保持不变。",
            )
    agent_trajectory_optimization = "agent" in targets and agent_optimization_snapshot(ws)
    agent_only_optimization = agent_trajectory_optimization and set(targets) == {"agent"}
    agent_capabilities = application.agent_replay_capabilities() if "agent" in targets and not agent_trajectory_optimization else {}
    document_parser = {"mode": "native"}
    if not document_branch and not arithmetic_only and source_mode == "文档资料" and document_parser_mode(ws) == "docling":
        document_parser = docling_snapshot(ws)
    if not document_branch and not arithmetic_only and source_mode == "文档资料" and document_parser_mode(ws) in {"model", "vision"}:
        parser_mode = document_parser_mode(ws)
        document_parser = {"mode": parser_mode}
        parser_role = "vision" if parser_mode == "vision" else "generation"
        saved_binding = st.session_state.get(f"workflow-node-bindings:{ws}", {}).get("ingest", {}).get(parser_role)
        if saved_binding:
            document_parser["binding"] = saved_binding
    conversation_reasoning = (conversation_reasoning_snapshot(ws) if source_mode == "Agent 上下文" else None)
    cpt_processing = (cpt_processing_snapshot(ws) if "cpt" in graph_nodes and source_mode != "开放需求" and not document_branch
                      else {"mode": "native"} if "cpt" in graph_nodes else None)
    if targets:
        node_generation = draft_generation if document_branch else generation_snapshot(ws, graph_nodes)
        selection_key = f"workflow-setup-node:{ws}"
        selected_node = st.session_state.get(selection_key, "sft" if "sft" in graph_nodes else "ingest")
        if selected_node not in graph_nodes:
            selected_node = graph_nodes[0]
        st.session_state[selection_key] = selected_node
        model_source_mode = "多模态文档" if document_parser.get("mode") == "vision" or document_parser.get("assistance") else "模型辅助文档" if document_parser.get("mode") == "model" else source_mode
        if (conversation_reasoning and conversation_reasoning["mode"] == "fill_missing"
                and not (agent_trajectory_optimization and set(targets) == {"agent"})):
            model_source_mode = "补全对话推理"
        if source_mode == "开放需求" and creation_mode == "人工问答增强":
            # The run snapshots these designs as input units. It never calls
            # the open-brief planning model to parse an existing human QA.
            model_source_mode = "人工设计"
        bindings, endpoints = node_bindings(model_application, graph_nodes, model_source_mode, ws,
                                           node_generation=node_generation, package_review=package_review, cpt_processing=cpt_processing, review_repair=review_repair,
                                           source_cleaning=source_cleaning, agent_trajectory_optimization=agent_trajectory_optimization,
                                           targets=targets)
        parser_role = "vision" if document_parser.get("mode") == "vision" else "generation"
        if document_parser.get("mode") in {"model", "vision"} and bindings.get("ingest", {}).get(parser_role):
            document_parser["binding"] = bindings["ingest"][parser_role]
        if document_parser.get("mode") == "vision" and document_parser.get("binding"):
            from lib.domain.document_parser import supports_vision
            vision_binding = document_parser["binding"]
            if not supports_vision(endpoints.get(vision_binding["backend"], {}), vision_binding["model"]):
                document_parser["unconfirmed"] = True
        if document_parser.get("assistance"):
            from lib.domain.document_parser import supports_vision
            vision_binding=bindings.get("ingest",{}).get("vision")
            if vision_binding:
                document_parser["assistance"]["binding"]=vision_binding
                if not supports_vision(endpoints.get(vision_binding["backend"],{}),vision_binding["model"]):
                    document_parser["unconfirmed"]=True
        model_issues = missing_bindings(graph_nodes, model_source_mode, bindings, endpoints,
                                        node_generation=node_generation, package_review=package_review, cpt_processing=cpt_processing, review_repair=review_repair,
                                        agent_trajectory_optimization=agent_trajectory_optimization, targets=targets)
    setup_col = st.container(key="workbench-plan-entry")
    launch_issues = st.container(key="workbench-launch-issues")
    submit_slot = st.container(key="workbench-launch")
    workbench = st.container(key="workbench-layout")
    if targets:
        # A real page shortcut replaces the static wizard: it never changes
        # the draft or selected node, and remains available after every rerun.
        navigation_column.html('<a class="df-wb-canvas-shortcut" href="#workflow-node-configuration">'
                               '工作流节点配置 <span aria-hidden="true">↓</span></a>')
        with workbench, st.container(border=True, key="workbench-canvas-panel"):
            st.html('<div id="workflow-node-configuration" class="df-wb-canvas-heading">'
                    '<div><strong>工作流节点配置</strong>'
                    '<small>点击节点，就近配置模型、提示词与处理方式。</small></div>'
                    + _workflow_dependency_summary_html(targets, graph_nodes, graph_edges) + '</div>')
            render_canvas(canvas_spec(targets, {node: {"status": "configuration_required",
                                       "missing_roles": [role for issue_node, role in model_issues if issue_node == node]}
                                       for node, _ in model_issues}, selected_node, GRAPH_LABELS, STAGE_GLYPHS,
                                      snapshot_available_bindings(graph_nodes, model_source_mode, bindings, endpoints,
                                                                  node_generation=node_generation, package_review=package_review, cpt_processing=cpt_processing, review_repair=review_repair,
                                                                  agent_trajectory_optimization=agent_trajectory_optimization, targets=targets),
                                      language=st.session_state.get("ui_language", "zh"), source_mode=model_source_mode,
                                      adaptive_turns=conversation_turns if adaptive_sft else None,
                                      preference_design=preferences,
                                      review_advisory_policy_version=1 if review_repair["mode"] == "auto" else None,
                                      agent_trajectory_optimization=agent_trajectory_optimization,
                                      native_sft_review_evolution_version=(1 if review_repair["mode"] == "auto"
                                          and ("sft" in targets or preferences and (
                                              "guided_rounds" in review_repair or preferences.get("reviewed_only")))
                                          and qa_director.get("enabled") is True
                                          and node_generation.get("sft", {}).get("enabled") is True
                                          and node_generation.get("sft", {}).get("answer_mode") == "native_joint" else None),
                                      reasoning_trim=reasoning_trim["enabled"], node_generation=node_generation, package_review=package_review, cpt_processing=cpt_processing, review_repair=review_repair,
                                      qa_director=qa_director, recipe_version=draft_recipe_version, source_cleaning=source_cleaning,
                                      native_generation_version=0 if native_cot_conflict else native_generation_version,
                                      arithmetic_seed_protocol_version=1, cpt_review_policy_version=1,
                                      feedback_branch=(project_feedback_branch({"targets": targets, "package_review": package_review, "review_repair": review_repair, "version": draft_recipe_version}, {},
                                          target=next((target for target in targets if target != "cpt"), None))
                                          if "review" in graph_nodes else None)),
                          selection_key, key=f"setup-canvas:{ws}",
                          inspector_key="workbench-node-panel", expanded=True,
                          reveal_key=f"workflow-setup-reveal:{ws}")
            selected_node = st.session_state[selection_key]
            if graph_edges:
                with st.expander(f"查看完整数据依赖 · {len(graph_edges)} 条"):
                    st.html(_workflow_dependency_list_html(graph_edges, node_generation,
                                                           source_cleaning=source_cleaning, targets=targets))
                    if "sft" in graph_nodes and "sft" not in targets:
                        st.caption("仅用于下游目标的 SFT 中间候选不会单独导出。")
        with workbench, st.container(border=True, key="workbench-node-panel"):
            with st.container(key="workbench-node-header"):
                title, expand, close = st.columns([4, 2, 1], gap="small", vertical_alignment="center")
                with title:
                    section_heading(node_display_label(selected_node, GRAPH_LABELS, node_generation,
                        source_cleaning=source_cleaning, recipe_version=draft_recipe_version, targets=targets,
                        agent_trajectory_optimization=agent_trajectory_optimization,
                        language=st.session_state.get("ui_language", "zh")), UntranslatedText("Node settings" if st.session_state.get("ui_language") == "en" else "节点配置"), STAGE_GLYPHS[selected_node])
                with expand:
                    wide_key = f"canvas-wide:setup-canvas:{ws}"
                    st.button("收窄编辑" if st.session_state.get(wide_key) else "展开编辑",
                              key=f"workflow-wide-config:{ws}", width="stretch",
                              on_click=st.session_state.update,
                              args=({wide_key: not st.session_state.get(wide_key, False)},))
                with close:
                    st.button("✕", key=f"workflow-close-config:{ws}", help="收起节点配置",
                              on_click=st.session_state.update,
                              args=({f"canvas-open:setup-canvas:{ws}": False},), width="stretch")
                with st.container(key="workbench-node-navigation"):
                    node_index = graph_nodes.index(selected_node)
                    previous_node, next_node = st.columns(2, gap="small")
                    previous_node.button("上一个节点", icon=":material/arrow_back:",
                        key=f"workflow-previous-node:{ws}", width="stretch", disabled=node_index == 0,
                        on_click=_select_setup_node,
                        args=(selection_key, graph_nodes[max(0, node_index - 1)]))
                    next_node.button("下一个节点", icon=":material/arrow_forward:",
                        key=f"workflow-next-node:{ws}", width="stretch", disabled=node_index == len(graph_nodes) - 1,
                        on_click=_select_setup_node,
                        args=(selection_key, graph_nodes[min(len(graph_nodes) - 1, node_index + 1)]))
            route = reasoning_route_description(selected_node, targets, draft_recipe_version, node_generation)
            if route:
                st.caption(route)
            has_prompts = not (agent_only_optimization and selected_node == "review") and bool(active_node_prompt_ids(selected_node, model_source_mode,
                                                      node_generation=node_generation, package_review=package_review, cpt_processing=cpt_processing, review_repair=review_repair,
                                                      qa_director=qa_director, agent_trajectory_optimization=agent_trajectory_optimization))
            node_tabs = _setup_node_tabs(ws, selected_node, has_prompts=has_prompts)
            with node_tabs["settings"]:
                if document_branch and selected_node == "sft":
                    st.caption("原生推理和答案同次生成，后续追问根据每轮实际回答调整。")
                else:
                    render_generation_mode(selected_node, ws, save_field=_save_draft_value)
                if (selected_node in {"sft", "multiturn"} and selected_node in review_targets
                        and node_generation[selected_node].get("answer_mode") == "native_joint" and "guided_rounds" in review_repair):
                    st.caption("Both training files share the same reply. Only one includes reasoning."
                               if st.session_state.get("ui_language") == "en" else
                               "入库后另存两份训练文件。两份正式回答完全相同，直答版只去掉推理。")
                if selected_node == "agent":
                    render_agent_processing(ws, agent_capabilities, getattr(application, "check_agent_sandbox", None),
                                            save_field=_save_draft_value)
                if selected_node in {"preference", "review", "package"} and selected_preferences(targets):
                    st.caption(preference_route(selected_node, review_repair))
                    if selected_node == "package":
                        st.html(preference_details_html(targets, language=st.session_state.get("ui_language", "zh")))
                    if selected_node == "preference":
                        render_preference_settings(ws, save_field=_save_draft_value, real_revisions=pairing_preset)
                        st.button("配置评分与修正 →", key=f"preference-open-review:{ws}", width="stretch",
                                  on_click=_select_setup_node, args=(selection_key, "review"))
                    if selected_node == "package":
                        st.caption("这里生成训练数据；ORPO 训练与 RLAIF 强化学习训练在外部完成。")
                if selected_node == "review" and not agent_only_optimization:
                    review_role = "jev" if package_review.get("enabled") else "generation"
                    reviewer = bindings.get("review", {}).get(review_role) or {}
                    visual_reviewer = reviewer.get("model") if document_parser.get("mode") == "vision" else None
                    if document_branch:
                        if document_qa:
                            document_review_setting(ws, save_field=_save_draft_value)
                    else:
                        review_repair = render_review_repair_settings(ws, package_review, save_field=_save_draft_value,
                            targets=review_targets, visual_reviewer=visual_reviewer or "", documents=document_qa)
                    if "rlaif" in targets:
                        st.caption("RLAIF 的 AI 评分、评语与评价维度在这里生成，并随结果保存。")
                    if review_repair["mode"] == "auto":
                        render_package_review_toggle(ws, save_field=_save_draft_value)
                        package_review = package_review_snapshot(ws)
                if (adaptive_sft and creation_mode == "自动生成" and review_repair["mode"] == "auto"
                        and qa_director.get("enabled") and document_parser.get("mode") != "vision"
                        and node_generation.get("sft", {}).get("answer_mode") == "native_joint"):
                    review_agent_runtime = codex_review_setting(ws, render=selected_node == "review",
                        available=supports_codex_review(bindings, package_review, endpoints), save_field=_save_draft_value)
                if selected_node == "director":
                    st.caption("对话指导员 · 新生成问答的必需步骤，模型与提示词在节点内配置。")
                    if document_branch:
                        st.caption("知识应用 · 出题条件只供指导员拟题，训练用户消息不附教师资料或结论。")
                        render_scene_lexicon(ws, save_field=_save_draft_value)
                        recitation_key = f"workflow-director-recitation:{ws}"
                        st.session_state[recitation_key] = bool(qa_director.get("recitation"))
                        st.toggle("穿插原文背诵题", key=recitation_key, on_change=_save_draft_value,
                                  args=(ws, recitation_key), help="额外背诵题逐字照录答案，不占普通 SFT 数量。")
                        render_knowledge_edit(ws, save_field=_save_draft_value)
                    else:
                        render_director_settings(ws, save_field=_save_draft_value)
                if selected_node == "ingest" and source_mode == "Agent 上下文":
                    conversation_reasoning = render_conversation_reasoning(ws, save_field=_save_draft_value,
                        agent_trajectory_optimization=agent_trajectory_optimization and set(targets) == {"agent"})
                if selected_node == "ingest" and document_branch:
                    st.caption("按 UTF-8 读取一份完整 TXT 或 Markdown 底本，保留原文位置并检索全文。")
                elif selected_node == "ingest" and source_mode == "文档资料":
                    document_parser = render_document_parser(ws, bindings, endpoints,
                        backend_application=backend_application)
                    model_source_mode = "多模态文档" if document_parser.get("mode") == "vision" or document_parser.get("assistance") else "模型辅助文档" if document_parser.get("mode") == "model" else source_mode
                elif selected_node == "ingest" and source_mode == "知识库检索" and knowledge_application is not None:
                    from lib.presentation.streamlit.knowledge_page import render_knowledge_settings
                    render_knowledge_settings(knowledge_application, ws)
                elif selected_node == "cpt" and document_branch:
                    st.caption("本地检查原文结构、隐私和重复内容，保留底本用于全文索引和引文核验。")
                elif selected_node == "cpt":
                    cpt_processing = render_cpt_settings(ws, source_mode, bindings, endpoints,
                        save_field=_save_draft_value, backend_application=backend_application,
                        source_cleaning=source_cleaning, targets=targets)
                else:
                    render_node_models(selected_node, model_source_mode, ws, bindings, endpoints,
                                       backend_application=backend_application, node_generation=node_generation, package_review=package_review, cpt_processing=cpt_processing, review_repair=review_repair)
                if selected_node == "jev":
                    render_package_review_settings(ws, save_field=_save_draft_value)
                if selected_node == "ingest" and source_mode != "知识库检索" and not document_branch:
                    st.caption("输入解析保留来源位置；开放需求按每批最多 50 个任务规划。")
                elif selected_node == "package":
                    st.caption("检查结构、去重并导出训练文件、报告与清单。")
            with node_tabs.get("prompts", nullcontext()):
                if selected_node in {"sft", "cot", "multiturn"}:
                    render_generation_settings(selected_node, ws, save_field=_save_draft_value, prompt_library=prompt_library)
                elif selected_node == "trim":
                    render_trim_settings(ws, save_field=_save_draft_value, prompt_library=prompt_library)
                elif selected_node == "director":
                    render_director_rules(ws, save_field=_save_draft_value, prompt_library=prompt_library)
                if not (agent_only_optimization and selected_node == "review"):
                    render_node_prompts(selected_node, model_source_mode, ws,
                                        adaptive_followups=adaptive_sft and conversation_turns > 1,
                                        save_field=_save_draft_value, node_generation=node_generation if document_branch else generation_snapshot(ws, graph_nodes), package_review=package_review, cpt_processing=cpt_processing, review_repair=review_repair,
                                        qa_director=qa_director, prompt_library=prompt_library,
                                        agent_trajectory_optimization=agent_trajectory_optimization)
            if "control_text" in node_tabs:
                with node_tabs["control_text"]:
                    render_control_text_settings(selected_node, ws, save_fields=_commit_draft_fields,
                        suggestions=control_suggestions if node_tabs["control_text"].open else None)
            with node_tabs["guide"]:
                if agent_only_optimization and selected_node == "review":
                    st.caption("程序核对最终答案、工具参数、观察与顺序是否保留。不会调用评审模型，也不将一致性核对视为工具重放或任务成功认证。"
                               if st.session_state.get("ui_language", "zh") != "en" else
                               "The program checks preservation of the final answer, tool arguments, observations and order. No review model is called. Consistency is not tool replay or task-success verification.")
                else:
                    render_node_guide(selected_node)
        with launch_issues:
            if "rlaif" in targets and review_repair.get("mode") == "human":
                _render_setup_issue(ws, "review", _workflow_error("rlaif_generation_requires_ai_review"),
                                    kind="rlaif-feedback", full_label=True)
            if model_issues:
                pending_nodes = list(dict.fromkeys(node for node, _ in model_issues))
                for index, node in enumerate(pending_nodes):
                    if index % 2 == 0:
                        row = st.columns(min(2, len(pending_nodes) - index), gap="small")
                    description = _missing_model_role_summary(
                        [(issue_node, role) for issue_node, role in model_issues if issue_node == node],
                        st.session_state.get("ui_language", "zh"), node_generation, source_cleaning=source_cleaning, targets=targets)
                    with row[index % 2]:
                        _render_setup_issue(ws, node, description, kind="model", full_label=True)
    source_previews = st.container(key="workbench-source-previews")
    # Source previews and common run controls stay in normal document flow.
    # Only the node-local form follows the selected graph node.
    if not document_branch:
        node_generation = generation_snapshot(ws, graph_nodes) if targets else {}
    generation_invalid = generation_issues(node_generation)
    node_control_text_configs = {}
    control_text_invalid = []
    for node in graph_nodes if targets else ():
        try:
            node_control_text_configs.update(control_text_snapshot(ws, (node,)))
        except ValueError:
            control_text_invalid.append(node)
    reasoning_trim = trim_snapshot(ws, eligible=bool(set(targets).intersection({"sft", "cot"})))
    trim_invalid = trim_has_issue(reasoning_trim)
    director_invalid = director_has_issue(qa_director)
    human_enabled = creation_mode == "人工问答增强"
    human_mode_unavailable = human_enabled and (not qa_director.get("enabled") or not set(targets) <= HUMAN_QA_TARGETS)
    human_ready = human_enabled and not director_invalid and not human_mode_unavailable
    human_source_compatible = human_ready and set(targets) <= HUMAN_QA_TARGETS
    node_prompts = node_prompt_snapshot(ws, [node for node in graph_nodes if not (agent_only_optimization and node == "review")], model_source_mode,
                                       adaptive_followups=adaptive_sft and conversation_turns > 1,
                                       node_generation=node_generation, package_review=package_review, cpt_processing=cpt_processing, review_repair=review_repair,
                                       qa_director=qa_director, agent_trajectory_optimization=agent_trajectory_optimization) if targets else {}
    prompts_invalid = node_prompt_has_issue(node_prompts)
    from lib.presentation.streamlit.workflow_experience_controls import experience_configuration, experience_has_issue
    agent_experience = experience_configuration(ws)
    experience_invalid = experience_has_issue(agent_experience)
    prompts_invalid = prompts_invalid or experience_invalid
    # Pair source input with either its preview or the common run settings.
    # Node forms have no influence on the height of these normal-flow columns.
    preview_in_input = bool(targets and selected_node == "ingest" and source_mode == "文档资料"
                            and document_parser.get("mode") in {"native", "model"} and document_preview is not None)
    with st.container(key=f"workbench-create:{ws}"):
        web_research, web_unavailable = None, False
        open_qa_facts = ""
        open_dialogue = source_mode == "开放需求" and not human_enabled and qa_director.get("enabled")
        knowledge_source_names = {}
        with source_slot, st.container(border=True, key="workbench-source-panel"):
            st.html('<span id="workflow-source-entry" aria-hidden="true"></span>')
            if open_dialogue:
                section_heading("开放式问答", "指导员设计提问，助手根据用户的语言、语气和对话历史逐轮作答。", "▤")
            elif arithmetic_only:
                section_heading("模板算术题", "未填写时使用默认主题。此分支不读取或解析上传资料。")
            if document_parser.get("unconfirmed"):
                _render_setup_issue(ws, "ingest", "图片输入能力尚未确认，点击核实模型能力", kind="vision")
            if arithmetic_only:
                uploaded, selected = [], []
                brief = _draft_brief("题目主题（可选）", key=f"workflow-math-theme:{ws}")
                st.caption("跨任务查重记录保存在本机；生成空间用尽后停止。")
            elif source_mode == "开放需求":
                uploaded, selected = [], []
                if not open_dialogue:
                    st.caption("启动后进入人工增强窗口，在同一页面反复设计问答、检查结果并提交修正意见。" if human_enabled else
                               "描述任务、领域和使用场景，系统会规划并生成候选。")
                if human_enabled:
                    with st.popover("回流限制"):
                        st.number_input("同一结果的回流次数上限", min_value=1, max_value=10, value=3,
                                        key=f"human-revision-limit:{ws}")
                        st.caption("每次回流都需人工提交。达到上限后停止修订，避免反复消耗模型额度。")
                if open_dialogue:
                    goal, background = st.columns(2)
                    with goal:
                        brief = _draft_brief("对话目标", key=f"workflow-open-brief:{ws}", height=126,
                            placeholder="例如，模拟不同用户询问助手的来历，追问它与开发团队、底层模型的关系。")
                    with background:
                        open_qa_facts = _draft_brief("已确认事实（可选）", key=f"workflow-open-facts:{ws}", height=126,
                            placeholder="填写名称、归属和已知边界。例如，谁开发了助手，谁发布了基座，哪些信息尚未公开。").strip()
                    st.caption("只填事实，无需标准回答。填写后，规划、回答与评审共用这些事实，模拟用户不会收到事实清单。")
                else:
                    brief = _draft_brief("补充生成要求（可选）" if human_enabled else "开放性需求", key=f"workflow-open-brief:{ws}", placeholder="例如：为设备维护助手生成中文训练数据，覆盖故障诊断、多轮追问与操作解释。")
                with (st.expander("联网资料（可选）", expanded=bool(st.session_state.get(
                        f"workflow-web-research-enabled:{ws}"))) if human_enabled or open_dialogue else
                      st.container(border=True, key=f"workbench-web-research:{ws}")):
                    search_connection = application.web_research_capabilities()
                    web_research, web_unavailable = _draft_web_control(
                        ws, application,
                        configured=bool(search_connection.get("brave_configured")),
                        connection=search_connection)
                    if web_research and web_research["query"]:
                        try:
                            validate_web_research(web_research, brief=brief, targets=targets)
                        except ValueError as error:
                            messages = {
                                "web_research_requires_open_brief": "请先填写开放性需求，再开启联网检索。",
                                "web_research_requires_planning_target": "联网检索只为开放任务规划提供线索；仅选 Agent 轨迹等目标时，请先选择可规划的训练目标。",
                                "web_research_query_private_or_invalid": "检索词疑似包含私有信息或超过长度限制，请改用可公开的简短主题。",
                            }
                            st.warning(messages.get(str(error), "联网检索配置无效，请检查公开检索词与目标。"))
                            web_unavailable = True
            elif source_mode == "知识库检索":
                uploaded = []
                if knowledge_application is None:
                    st.error("知识库服务未加载，请重新打开应用。")
                    selected = []
                else:
                    from lib.presentation.streamlit.knowledge_page import render_knowledge_source
                    knowledge_files = application.source_files(ws, suffixes=frozenset({".md", ".txt", ".pdf", ".docx", ".tex", ".latex"}), limit=5000)
                    selected, knowledge_source_names = render_knowledge_source(knowledge_application, ws,
                        knowledge_files, input_cache=input_cache, save_field=_save_draft_value)
                brief = _draft_brief("补充生成要求（可选）", key=f"workflow-source-brief:{ws}:{source_mode}")
            else:
                # Conversation history needs reading width. Optional instructions
                # must not leave an empty column beside the import preview.
                if source_mode == "Agent 上下文":
                    files_column = st.container()
                    brief_key = f"workflow-source-brief:{ws}:{source_mode}"
                    brief_column = st.expander("补充生成要求（可选）",
                        expanded=bool(st.session_state.get(brief_key,
                            st.session_state.get(f"workflow-form-draft:{ws}", {}).get(brief_key, ""))))
                else:
                    files_column, brief_column = st.columns([1.5, 1], gap="large")
                upload_options = ({"on_change": _cache_source_uploads, "args": (input_cache, ws, source_scope)}
                                  if input_cache is not None else {})
                upload_types = sorted(e[1:] for e in source_extensions)
                upload_label = ("上传完整底本（TXT 或 Markdown）" if document_branch else
                                "导入文档或图片" if source_mode == "文档资料"
                                else "导入 JSON / JSONL 上下文记录")
                with files_column:
                    use_dsh = False
                    if source_mode == "Agent 上下文" and conversation_importer is not None:
                        format_key = f"workflow-conversation-format:{ws}"
                        formats = ["标准 JSON / JSONL", "DSH 会话库"]
                        _restore_selection(ws, format_key, "标准 JSON / JSONL", formats)
                        intake = st.segmented_control("对话文件格式", formats,
                            default=None, key=format_key, on_change=_save_draft_value, args=(ws, format_key))
                        use_dsh = intake == "DSH 会话库"
                    if use_dsh:
                        from lib.presentation.streamlit.conversation_import_controls import render_conversation_import
                        def select_imported_sources(rows):
                            source_key = f"workflow-sources:{ws}:{source_mode}"
                            selected_paths = st.session_state.get(source_key, [])
                            reference_key = f"workflow-conversation-imports:{ws}"
                            references = st.session_state.get(f"workflow-form-draft:{ws}", {}).get(reference_key, {})
                            import_id = st.session_state[f"conversation-import:{ws}:preview"]["import_id"]
                            changes = {source_key: list(dict.fromkeys([
                                *selected_paths, *(row["path"] for row in rows)])),
                                reference_key: {**{path: references[path] for path in selected_paths if path in references},
                                                **{row["path"]: import_id for row in rows}}}
                            if not _commit_draft_fields(ws, changes):
                                raise OSError("conversation_import_confirmation_not_saved")
                        render_conversation_import(conversation_importer, ws, select_imported_sources, targets=targets,
                            selected_paths=st.session_state.get(f"workflow-sources:{ws}:{source_mode}", []))
                        uploaded = []
                    else:
                        uploaded = st.file_uploader(upload_label, type=upload_types,
                                                accept_multiple_files=not document_branch, max_upload_size=50,
                                                help="上传一份 UTF-8 文本，最多 50 MiB。" if document_branch else
                                                     "选择文件或拖入此处。单文件最多 50 MiB，本次来源合计最多 200 MiB。",
                                                key=_uploader_key(ws, source_scope), **upload_options)
                        if document_branch:
                            uploaded = [uploaded] if uploaded else []
                        if source_mode == "Agent 上下文":
                            st.caption("也可导入 NeMo 的 problem / generation 结果及 OpenThoughts 的带推理对话 JSON / JSONL；只拆分明确的推理标记。缺失推理在输入节点选择处理方式。")
                if input_cache is not None:
                    # The callback already persisted and selected these uploads.
                    uploaded = []
                sources_key = f"workflow-sources:{ws}:{source_scope}"
                if len(files) >= 5000:
                    st.caption("仅列出前 5,000 份来源，已选资料会保留；更多文件可从资料库搜索后添加。")
                if unavailable_sources:
                    st.warning(f"有 {unavailable_sources} 份已选资料已失联、超限或不属于本机来源目录，已移出本次选择；请重新添加。")
                _restore_selection(ws, sources_key, [], file_labels)
                if file_labels:
                    with files_column:
                        selected = st.multiselect("本次使用的资料", list(file_labels),
                                                  format_func=lambda path: file_labels[path],
                                                  max_selections=1 if document_branch else None,
                                                  key=sources_key, on_change=_save_draft_value, args=(ws, sources_key),
                                                  placeholder="选择本次资料")
                        language = st.session_state.get("ui_language", "zh")
                        if len(selected) > 1:
                            st.caption(UntranslatedText(f"{len(selected):,} sources selected for this run"
                                       if language == "en" else f"本次已选 {len(selected):,} 份资料"))
                            latest = st.session_state.get(f"latest-upload:{ws}:{source_scope}", [])
                            if not use_dsh and latest and set(latest) < set(selected):
                                st.button(f"Use only the {len(latest)} latest uploads" if language == "en"
                                          else f"仅使用刚上传的 {len(latest)} 份资料",
                                          key=f"workflow-only-latest:{ws}:{source_mode}",
                                          on_click=_select_batch_sources, args=(ws, sources_key, latest))
                else:
                    selected = []
                upload_error = None if use_dsh else st.session_state.get(f"workflow-upload-error:{ws}:{source_scope}")
                if conversation_import_unavailable:
                    st.error("导入确认记录未能恢复，请重新导入并确认。当前资料选择仍保留。")
                if upload_error:
                    st.error(_upload_cache_error(upload_error))
                with brief_column:
                    brief = _draft_brief("补充生成要求（可选）", height=120,
                                         placeholder="例如：重点覆盖故障诊断、证据引用与清晰的分步回答。",
                                         key=f"workflow-source-brief:{ws}:{source_scope}")
                    if document_branch:
                        st.caption("请上传或选择一份完整底本。可补充对话情境和语言风格要求，进度与结果在任务管理中查看。")
                    elif source_mode == "Agent 上下文":
                        st.caption("导入完整对话；工具轨迹需要真实观测。是否补充缺失推理，请在输入节点设置。")
                        if use_dsh:
                            st.caption("DSH 会话预览确认后加入资料，关闭或重启后仍可使用。")
                    elif input_cache is not None:
                        st.caption("上传后自动选中，解析结果可跨批次复用。图片和扫描件可在输入节点设置识别方式。")
            image_parser_required = (source_mode == "文档资料" and document_parser.get("mode") != "vision"
                and any(Path(path).suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}
                        for path in [*selected, *(upload.name for upload in uploaded or [])]))
            if image_parser_required:
                if targets:
                    _render_setup_issue(ws, "ingest", "图片需要多模态识别，点击配置输入模型", kind="image-parser")
                else:
                    st.warning("图片需要多模态识别，请在输入解析节点选择并确认图片输入模型。")
        if preview_in_input:
            from lib.presentation.streamlit.document_preview import render_document_preview
            with source_previews, st.container(border=True, key="workbench-source-preview"):
                chunk_chars = _draft_number(
                    "文档分块目标字符数", 200, 20000, 2000,
                    key=f"workflow-chunk-chars:{ws}")
                native_sources = [path for path in selected if Path(path).suffix.lower() in {".md", ".txt", ".pdf", ".docx", ".tex", ".latex"}]
                if document_parser.get("mode") in {"model", "vision"}:
                    st.caption("此处展示本地提取文字；模型解析结果在运行时的输入节点实时展示。")
                render_document_preview(document_preview, ws, native_sources, file_labels, int(chunk_chars))
        if targets and not arithmetic_only and source_mode == "知识库检索":
            from lib.presentation.streamlit.knowledge_page import render_knowledge_preview
            with source_previews, st.container(border=True, key="workbench-knowledge-preview"):
                render_knowledge_preview(ws)
        with setup_col, st.expander("批量与高级设置", icon=":material/tune:"):
            scale_col, batch_col = st.columns([1.1, 1], gap="large")
            with scale_col:
                if any(target != "agent" and (target != "cpt" or source_mode == "开放需求") for target in targets):
                    st.caption("快捷上限 · 仍可输入自定义数量")
                    for size_column, count in zip(st.columns(3, gap="small"), (1000, 10000, 50000)):
                        with size_column:
                            st.button(f"{count:,}", key=f"workflow-count-preset:{ws}:{count}",
                                      use_container_width=True, on_click=_select_candidate_count,
                                      args=(ws, count))
                sample_count, production = render_delivery_goal(
                    ws, targets, source_mode, TARGET_LABELS, _draft_number, _save_draft_value,
                    count_slot=count_column, notice_slot=launch_issues)
                tasks = sample_count
            with batch_col:
                a, b = st.columns(2, gap="small")
                with a:
                    concurrency = _draft_number("流水线并发", 1, MAX_CONCURRENCY, 4, key=f"workflow-concurrency:{ws}",
                                              help="本任务同时处理的样本数；模型调用仍需取得节点配置的共享并发额度。阶段按数据依赖顺序执行。")
                with b:
                    batch_size = _draft_number("每批候选数", 1, MAX_BATCH_SIZE, 100, key=f"workflow-batch-size:{ws}",
                                             help="只将当前批次送入执行队列，完成后再读取下一批；每条结果单独保存断点。")
                if arithmetic_only:
                    maximum = MAX_PRODUCTION_GOAL if production else MAX_CANDIDATES
                    chunk_chars = 2000
                elif document_branch:
                    maximum = MAX_PRODUCTION_GOAL if production else MAX_CANDIDATES
                    if not preview_in_input:
                        chunk_chars = _draft_number("文档分块目标字符数", 200, 20000, 2000,
                                                    key=f"workflow-chunk-chars:{ws}")
                else:
                    with st.expander("输入范围（可选）" if preview_in_input else "输入范围与文档分块（可选）"):
                        range_col, chunk_col = (st.columns(2, gap="small") if source_mode == "文档资料" and not preview_in_input
                                                else (nullcontext(), nullcontext()))
                        with range_col:
                            input_limit = MAX_PRODUCTION_GOAL if production else MAX_CANDIDATES
                            input_key = f"workflow-max-units:{ws}"
                            if st.session_state.get(input_key, st.session_state.get(
                                    f"workflow-form-draft:{ws}", {}).get(input_key, input_limit)) > input_limit:
                                st.session_state[input_key] = input_limit
                                _save_draft_value(ws, input_key)
                            maximum = _draft_number("本次最多处理单元", 1, input_limit, input_limit, key=input_key,
                                                    help="限制来源解析后的处理范围。开放需求规划也受此上限约束。")
                        if not preview_in_input:
                            with chunk_col:
                                chunk_chars = (_draft_number("文档分块目标字符数", 200, 20000, 2000, key=f"workflow-chunk-chars:{ws}")
                                               if source_mode == "文档资料" else 2000)
                if not production and source_mode == "开放需求" and maximum < sample_count:
                    st.warning("处理上限低于候选规模。本次开放需求只规划到处理上限；其余候选不会在本次运行中生成。")
                if not cpt_only and review_repair["mode"] == "auto":
                    review_coverage_hint(production, package_review)
                evaluation_uploads = []
                if "cpt" in targets:
                    with st.expander("预训练评测集去污染（可选）"):
                        st.caption("上传自备 JSON / JSONL 评测参照，每条记录格式为 {\"text\": \"...\"}。"
                                   "只在本机对 CPT 候选查重，不作为训练来源，也不发送给模型；未上传时报告会标记未配置。")
                        evaluation_uploads = st.file_uploader(
                            "上传评测集参照", type=["json", "jsonl"], accept_multiple_files=True,
                            max_upload_size=5, key=f"workflow-evaluations:{ws}")
        reviewed_manual = bool(preferences and preferences.get("reviewed_only") and review_repair["mode"] == "human")
        visual = document_parser.get("mode") == "vision"
        visual_pair = visual and "dpo" in targets
        # A native, single review can also supply a real failure. Only the
        # dedicated revision workflow opts into guided, multi-axis pairing.
        can_review_source = ("sft" in targets or preferences and preferences.get("reviewed_only")
                             or "guided_rounds" in review_repair)
        needs_repair_route = (visual_pair or pairing_preset) and (
            review_repair["mode"] != "auto" or not preferences["reuse_reviewed_failures"]
            or not can_review_source or reasoning_trim["enabled"] or generation_mode(ws, "sft") != "native_joint"
            or pairing_preset and not review_repair.get("guided_rounds"))
        with launch_issues:
            if needs_repair_route:
                st.warning("真实返修配对需要原生 SFT、自动逐步复核和失败稿复用。独立修剪会推迟配对所需的评审。"
                           if pairing_preset else "图片 DPO 需要先评审原生 SFT 并复用真实返修稿。可启用配对，或取消 DPO。")
                st.button("启用真实返修配对", key=f"launch-repair:{ws}",
                          on_click=_use_repair_route, args=(ws, pairing_preset),
                          help="启用原生推理、自动评审和至少一次返修机会，仅用真实失败稿，关闭独立修剪。保留模型和提示词。")
            elif reviewed_manual:
                _render_setup_issue(ws, "preference", "仅复用真实失败稿需要自动评审，点击修改偏好设置",
                                    kind="manual-preference", full_label=True)
            elif visual_pair or pairing_preset:
                st.caption("仅将同一上文中经核实有改进的返修稿配成 DPO。没有合适的返修时，已合格的 SFT 仍可入库。")
            if visual and set(targets).intersection({"orpo", "rlaif", "cot"}):
                st.warning("带原图的对话支持 SFT 和 DPO。ORPO、RLAIF 与独立 CoT 不能保留原图。")
        with submit_slot, st.container(border=True, key="workbench-submit"):
            source_limit_exceeded = len(selected) + len(uploaded or []) > (1 if document_branch else 200)
            source_unavailable = False
            try:
                source_bytes = sum(Path(path).stat().st_size for path in selected)
                source_bytes += sum(upload.size for upload in uploaded or [])
            except OSError:
                source_unavailable = True
                source_bytes = 0
            source_size_exceeded = source_bytes > 200 * 1024 * 1024
            if source_limit_exceeded or source_size_exceeded or source_unavailable:
                language = st.session_state.get("ui_language", "zh")
                source_copy = ("来源文件已失联，请重新选择或上传。" if source_unavailable else
                               "此分支每次只使用一份完整底本，请移除多余文件。" if document_branch else
                               "本次来源总计超过 200 MiB，请减少选择或拆分文档。" if source_size_exceeded else
                               "一次最多使用 200 份来源，请减少本次选择。")
                st.html('<a class="df-source-issue" href="#workflow-source-entry">' +
                        html.escape(translate_label(source_copy, language)) + ' ' +
                        html.escape(translate_label("返回来源设置", language)) + ' ↗</a>')
            facts_issue = text_issue(open_qa_facts) if open_qa_facts else None
            brief_issue = facts_issue or (text_issue(brief) if brief else None)
            if brief_issue:
                issue_copy = {
                    "potential_secret": "需求可能包含密钥，请检查并移除后继续。",
                    "potential_personal_data": "需求可能包含个人信息，请检查并移除后继续。",
                    "invalid_encoding": "需求含损坏字符，请修正后继续。",
                }.get(brief_issue, "请填写有效的需求文本，或清空可选补充要求。")
                if facts_issue:
                    issue_copy = "已确认事实可能含有密钥、个人信息或损坏字符，请检查后继续。"
                language = st.session_state.get("ui_language", "zh")
                st.html('<a class="df-source-issue" href="#workflow-source-entry">' +
                        html.escape(translate_label(issue_copy, language)) + ' ' +
                        html.escape(translate_label("返回来源设置", language)) + ' ↗</a>')
            agent_mode = st.session_state.get(f"workflow-agent-mode:{ws}", "local")
            agent_unavailable = ("agent" in targets and agent_mode == "isolated"
                                 and not agent_trajectory_optimization
                                 and not agent_capabilities.get("isolated_configured"))
            if agent_unavailable:
                _render_setup_issue(ws, "agent", "Agent 隔离验证环境未配置，点击检查节点", kind="agent")
            if generation_invalid:
                for node in generation_invalid:
                    _render_setup_issue(ws, node, "风格配置尚未完成，点击填写自定义指令", kind="style", tab="prompts")
            for node in control_text_invalid:
                _render_setup_issue(ws, node,
                    "Output rules need attention. Open the node to fix them." if st.session_state.get("ui_language") == "en"
                    else "控制文字规则尚未完成，点击节点检查并修正", kind="control-text", tab="control_text")
            if trim_invalid:
                _render_setup_issue(ws, "trim", "修剪配置尚未完成，点击填写自定义模板", kind="trim", tab="prompts")
            if director_invalid:
                from lib.domain.workflow_qa_director import validate_qa_director
                director_tab = "settings"
                issue = ("人工设计尚未完成，点击填写问题、参考答案和设计要求" if human_enabled else
                         "指导员配置尚未完成，点击检查指导方式与指令")
                try:
                    validate_qa_director(qa_director)
                except (ValueError, TypeError) as error:
                    director_tab = "prompts" if str(error) == "invalid_qa_director_rules" else "settings"
                    if str(error) == "invalid_scene_lexicon":
                        issue = _workflow_error(error)
                _render_setup_issue(ws, "director", issue, kind="director", tab=director_tab)
            if prompts_invalid:
                if experience_invalid:
                    from lib.domain.agent_experience import experience_scope
                    from lib.presentation.streamlit.workflow_experience_controls import (
                        LABELS as EXPERIENCE_LABELS, invalid_experience_scopes, render_inactive_experience_issue)

                    for scope in invalid_experience_scopes(agent_experience):
                        routes = [(node, prompt_id) for node, prompts in node_prompts.items()
                                  for prompt_id in prompts if experience_scope(prompt_id) == scope]
                        route = next((pair for pair in routes if pair[0] == selected_node),
                                     routes[0] if routes else None)
                        if route is None:
                            render_inactive_experience_issue(ws, scope, save_field=_save_draft_value)
                        else:
                            st.caption(EXPERIENCE_LABELS[scope])
                            node, prompt_id = route
                            _render_setup_issue(ws, "sft" if node == "multiturn" and adaptive_sft else node, "长期经验内容无效，点击编辑或恢复默认",
                                                kind=f"experience:{scope}", tab="prompts", prompt_id=prompt_id)
                for node, prompts in node_prompts.items():
                    invalid_prompt = next((prompt_id for prompt_id, body in prompts.items()
                                           if node_prompt_has_issue({node: {prompt_id: body}})), None)
                    if invalid_prompt is not None:
                        _render_setup_issue(ws, "sft" if node == "multiturn" and adaptive_sft else node, "节点提示词尚未完成，点击编辑或恢复默认模板",
                                            kind="prompt", tab="prompts", prompt_id=invalid_prompt)
            cpt_vision_blocked = cpt_vision_unconfirmed(
                cpt_processing or {}, bindings if targets else {}, endpoints if targets else {})
            if cpt_vision_blocked and bindings.get("cpt", {}).get("jev"):
                _render_setup_issue(ws, "cpt", "CPT 图片评审能力尚未确认，点击核实评审模型", kind="cpt-vision")
            style_summary = (translate("分字段保留推理" if sft_output_style == "separated"
                                       else "只保留答案",
                                       st.session_state.get("ui_language", "zh"))
                             if "sft" in targets else "")
            language = st.session_state.get("ui_language", "zh")
            summary_source = "模板算术题" if arithmetic_only else source_scope
            if production:
                goal_text = ", ".join(f"{target.upper()} {count:,}" for target, count in production["goals"].items())
                source_targets = [target.upper() for target in targets if target not in production["goals"]]
                if source_targets:
                    goal_text += (" · " if goal_text else "") + " / ".join(source_targets) + " " + translate("按实际来源处理", language)
                run_summary = (translate_label(summary_source, language) + " · " +
                               (translate("数量上限", language) + " " if production["goals"] else "") + goal_text)
            else:
                run_summary = translate(
                    f"{summary_source} · 已选 {len(targets)} 类目标 · 候选规模 {int(sample_count):,}"
                    f" · 并发 {int(concurrency)} · 每批 {int(batch_size)}", language)
            if "sft" in targets:
                run_summary += f" · SFT {style_summary}"
            run_summary += (" · " + (f"{int(concurrency)} concurrent · {int(batch_size)} per batch" if en else
                                     f"并发 {int(concurrency)} · 每批 {int(batch_size)}"))
            if document_parser.get("mode") == "vision" and {"sft", "multiturn"}.intersection(targets):
                run_summary += " · " + translate("图文问答随包导出配图", language)
            if node_generation:
                run_summary += " · " + generation_summary(node_generation, language)
            if reasoning_trim["enabled"]:
                run_summary += " · " + translate("推理链修剪", language)
            if qa_director["enabled"]:
                run_summary += " · " + translate("人工问答增强" if human_enabled else "对话指导员", language)
            review_summary = ("CPT 清洗后直接打包" if cpt_only else
                              "人工评分与修正" if review_repair["mode"] == "human" else
                              ("Single document review" if language == "en" else "文档集中评审")
                              if review_repair.get("document_review") == "single" else
                              ("Guided review" if language == "en" else "逐步引导与复核") if "guided_rounds" in review_repair else
                              "One advisory review" if language == "en" else "一次建议评审，随后输出")
            run_summary += " · " + translate(review_summary, language)
            if review_agent_runtime:
                run_summary += " · " + ("Local Codex CLI review" if language == "en" else "本地 Codex CLI 评审")
            if review_repair.get("document_tools"):
                run_summary += " · " + ("Evidence tools" if language == "en" else "原文查证工具")
            if evaluation_uploads:
                run_summary += (f" · {len(evaluation_uploads)} evaluation references" if language == "en"
                                else f" · 评测参照 {len(evaluation_uploads)} 份")
            summary_col, action_col = st.columns([3, 1], vertical_alignment="center", gap="large")
            with summary_col:
                st.html('<div class="df-wb-submit-summary"><b>运行配置摘要</b><strong>' +
                        html.escape(name or translate("未命名任务", language)) +
                        '</strong><span>' + html.escape(run_summary) + '</span></div>')
                if human_enabled:
                    st.caption("启动只打开工作窗口；在窗口中提交设计后才调用模型，可反复生成、查看与回流修正。")
                if "cot" in targets and not node_generation.get("cot", {}).get("enabled"):
                    st.button("CoT 当前只核验已有推理 · 配置增强", key=f"workflow-cot-mode:{ws}",
                              icon=":material/tune:", on_click=_select_setup_node,
                              args=(f"workflow-setup-node:{ws}", "cot", "prompts"),
                              help="当前不会重新撰写增强解释。点击进入 CoT 节点，可开启风格化生成并设置推理深度、语言和完整模板。")
            with action_col:
                source_missing = (not brief.strip() if source_mode == "开放需求"
                                  else not (selected or uploaded)) and not human_source_compatible and not arithmetic_only
                human_needs_real_source = human_ready and bool(set(targets) - HUMAN_QA_TARGETS) and not (selected or uploaded)
                source_missing = source_missing or human_needs_real_source
                source_suffixes = {Path(path).suffix.lower() for path in selected}
                source_suffixes.update(Path(upload.name).suffix.lower() for upload in uploaded or [])
                parser_unavailable = (document_parser.get("mode") in {"model", "vision"} and
                    (not document_parser.get("binding") or document_parser.get("unconfirmed")))
                docling_issue = (docling_setup_issue(document_parser, require_dependencies=".pdf" in source_suffixes)
                    if document_parser.get("mode") == "docling" else None)
                parser_unavailable = parser_unavailable or bool(docling_issue)
                if docling_issue:
                    st.caption(DOCLING_ERRORS.get(docling_issue, DOCLING_ERRORS["invalid_document_parser"]))
                parser_unavailable = parser_unavailable or image_parser_required
                if source_missing:
                    st.caption("人工设计不能替代 CPT 等目标的真实资料，请切换来源并上传文档。" if human_needs_real_source else
                               "先补全指导员节点中的人工问题与参考答案。" if human_enabled and not human_ready else
                               "先填写上方的对话目标。" if open_dialogue else
                               "先填写上方的开放性需求。" if source_mode == "开放需求" else
                               "先在上方上传或选择本次资料。")
                if not name:
                    st.caption("请填写任务名称或选择已有任务。")
                if human_mode_unavailable:
                    st.caption("人工增强需要对话或偏好目标，并开启对话指导员；也可切回自动生成。")
                elif not targets:
                    st.caption("先选择至少一类训练目标。")
                submitted = st.button("启动人工增强窗口" if human_enabled else "开始自动生成", type="primary", disabled=not name or reviewed_manual or needs_repair_route
                                      or native_cot_conflict or source_missing or bool(brief_issue)
                                      or human_mode_unavailable
                                      or ("rlaif" in targets and review_repair.get("mode") == "human")
                                      or bool(invalid_targets) or source_limit_exceeded or source_size_exceeded
                                      or source_unavailable or conversation_import_unavailable or not targets or bool(model_issues)
                                      or agent_unavailable or web_unavailable or not embeddings_ready
                                      or bool(generation_invalid) or bool(control_text_invalid) or trim_invalid or prompts_invalid or director_invalid
                                      or parser_unavailable or cpt_vision_blocked
                                      or (not arithmetic_only
                                          and not (source_mode == "Agent 上下文" and
                                              st.session_state.get(f"workflow-conversation-format:{ws}") == "DSH 会话库")
                                          and bool(st.session_state.get(f"workflow-upload-error:{ws}:{source_scope}"))),
                                      key=f"workflow-create:{ws}", width="stretch")
                if draft_application is not None:
                    if st.button("保存为独立草稿", key=f"workflow-save-draft:{ws}", width="stretch", disabled=not name,
                                 help="保留这份配置，稍后可从工作管理打开。不会开始生成。"):
                        try:
                            draft_application.save_snapshot(
                                name, values=st.session_state.get(f"workflow-form-draft:{ws}", {}))
                            st.success("独立草稿已保存，可从工作管理继续。")
                        except (ValueError, OSError, Timeout):
                            st.error("草稿未能保存，当前配置仍在。请检查本机存储后重试。")
        if submitted:
            try:
                # Upload filenames never become filesystem paths; preserve only their extension.
                with tempfile.TemporaryDirectory(prefix="dataforge-upload-") as temporary:
                    sources = [Path(path) for path in selected]
                    source_names = dict(knowledge_source_names)
                    for index, upload in enumerate(uploaded or []):
                        path = Path(temporary) / f"upload-{index}{Path(upload.name).suffix.lower()}"
                        path.write_bytes(upload.getvalue())
                        sources.append(path)
                        source_names[str(path.resolve())] = upload.name
                    evaluation_sources = []
                    evaluation_source_names = {}
                    for index, upload in enumerate(evaluation_uploads or []):
                        path = Path(temporary) / f"evaluation-{index}{Path(upload.name).suffix.lower()}"
                        path.write_bytes(upload.getvalue())
                        evaluation_sources.append(path)
                        evaluation_source_names[str(path.resolve())] = upload.name
                    if source_mode != "开放需求" and not sources and not human_source_compatible and not arithmetic_only:
                        raise ValueError(f"请先上传或选择{source_mode}来源。")
                    if source_mode == "开放需求" and not brief.strip() and not human_source_compatible and not arithmetic_only:
                        raise ValueError("请描述开放性需求。")
                    create = human_application.create_session if human_enabled and human_application is not None else application.create_run
                    if human_enabled and human_application is None:
                        raise ValueError("human_workspace_unavailable")
                    from lib.presentation.streamlit.human_augmentation_controls import human_snapshot
                    human_options = {"initial_draft": human_snapshot(ws),
                                     "max_revision_depth": int(st.session_state.get(f"human-revision-limit:{ws}", 3))} if human_enabled else {}
                    run_id = create(**human_options, sources=sources, brief=brief, name=name, targets=targets,
                                        **({"review_agent_runtime": review_agent_runtime} if review_agent_runtime else {}),
                                        **({"document_branch": document_branch} if document_branch else {}),
                                        **({"open_qa_facts": open_qa_facts} if open_qa_facts else {}),
                                        node_models=model_application.snapshot(graph_nodes, model_source_mode, bindings,
                                                                               node_generation=node_generation, package_review=package_review, cpt_processing=cpt_processing, review_repair=review_repair,
                                                                               agent_trajectory_optimization=agent_trajectory_optimization, targets=targets),
                                        sample_count=int(sample_count), production=production,
                                        concurrency=int(concurrency), batch_size=int(batch_size),
                                        max_units=int(maximum), chunk_chars=int(chunk_chars), tasks=int(tasks),
                                        conversation_turns=int(conversation_turns),
                                        **({"adaptive_sft": True} if adaptive_sft else {}),
                                        agent_replay_mode=agent_mode,
                                        agent_trajectory_optimization=agent_trajectory_optimization,
                                        sft_output_style=sft_output_style,
                                        conversation_reasoning=conversation_reasoning,
                                        node_generation=node_generation,
                                        node_control_text_configs=node_control_text_configs or None,
                                        qa_director=qa_director,
                                        knowledge_edit=knowledge_edit_enabled(ws),
                                        native_answer_examples=bool(st.session_state.get(
                                            f"workflow-native-answer-examples:{ws}",
                                            st.session_state.get(f"workflow-form-draft:{ws}", {}).get(
                                                f"workflow-native-answer-examples:{ws}", True))),
                                        dialogue_style_contexts=bool(st.session_state.get(
                                            f"workflow-dialogue-style-contexts:{ws}",
                                            st.session_state.get(f"workflow-form-draft:{ws}", {}).get(
                                                f"workflow-dialogue-style-contexts:{ws}", True))),
                                        package_review={"enabled": False} if cpt_only else package_review,
                                        cpt_processing=cpt_processing, review_repair=None if cpt_only else review_repair,
                                        preference_design=preferences,
                                        node_prompts=node_prompts,
                                        agent_experience=agent_experience,
                                        reasoning_trim=reasoning_trim,
                                        web_research=web_research,
                                        document_parser=document_parser,
                                        knowledge_retrieval=(st.session_state.get(f"knowledge-result:{ws}", (None, None))[1]
                                                             if source_mode == "知识库检索" and not arithmetic_only else None),
                                        source_names=source_names,
                                        evaluation_sources=evaluation_sources,
                                        evaluation_source_names=evaluation_source_names)
                if human_enabled:
                    st.session_state["human-open-session"] = {"workspace": ws, "session_id": run_id}
                    st.rerun()
                st.session_state[f"workflow-selected:{ws}"] = run_id
                begin(["workflow", "--action", "resume", "--run-id", run_id])
                # Show the actual running graph immediately instead of leaving the
                # operator above the long creation form.  The app consumes this
                # handoff before its sidebar navigation widget is instantiated.
                st.session_state["workflow-open-run"] = {"workspace": ws, "run_id": run_id}
                st.rerun()
            except (ValueError, OSError, Timeout) as error:
                st.error(_workflow_error(error))
    # A normal field edit, canvas click, or refresh never asks to move the page.
    # Keep the request until the canvas bridge acknowledges it. This plain HTML
    # receipt marks the end of the committed form without relying on a one-shot
    # JavaScript effect that Streamlit can remove during an additional rerun.
    reveal = st.session_state.get(f"workflow-setup-reveal:{ws}")
    if targets and isinstance(reveal, dict) and reveal.get("node") == selected_node:
        serial = html.escape(str(reveal["serial"]), quote=True)
        st.html(f'<span class="df-workflow-setup-reveal" data-serial="{serial}" hidden></span>')
