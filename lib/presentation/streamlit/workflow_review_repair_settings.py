"""Keep scoring and repair controls together on their workflow node."""
from __future__ import annotations

import streamlit as st

from lib.contexts.workflows.domain.production_goal import requested_goal
from lib.domain.workflow_node_prompts import is_builtin_node_prompt
from lib.presentation.streamlit.i18n import translate_label


def _field(workspace, name, default):
    key = f"workflow-review-repair-{name}:{workspace}"
    return st.session_state.get(key, st.session_state.get(
        f"workflow-form-draft:{workspace}", {}).get(key, default))


def _default_guidance(workspace, targets):
    from .workflow_generation_settings import generation_mode
    return any(generation_mode(workspace, node) == "native_joint"
               for node in (targets or ()) if node in {"sft", "multiturn"})


def codex_review_setting(workspace, *, available, render, save_field):
    """Keep the optional runtime separate from the review and repair contract."""
    enabled = available and _field(workspace, "codex-cli", False) is True
    if render:
        en = st.session_state.get("ui_language", "zh") == "en"
        key = f"workflow-review-repair-codex-cli:{workspace}"
        st.session_state[key] = enabled
        st.toggle("Local Codex CLI review" if en else "使用本地 Codex CLI 评审",
                  key=key, disabled=not available, on_change=save_field, args=(workspace, key),
                  help=("Requires Codex CLI and Qwen4 on local Strata. The review checks the service and "
                        "tool support at runtime. Generation settings stay unchanged." if en else
                        "仅用于文本评审。需安装 Codex CLI 并选择本机 Strata 的 Qwen4。"
                        "执行时会核对服务和工具调用能力，生成配置保持不变。"))
    return "codex_cli" if enabled else None


def builtin_document_review(workspace, source_scope):
    """Custom scoring and /goal tasks use their own review protocols."""
    draft = st.session_state.get(f"workflow-form-draft:{workspace}", {})
    prompt_key = f"workflow-node-prompt:{workspace}:review:workflow.review_score"
    prompt = draft.get(prompt_key, st.session_state.get(prompt_key))
    if prompt is not None and not is_builtin_node_prompt("workflow.review_score", prompt):
        return False
    brief_key = f"workflow-source-brief:{workspace}:{source_scope}"
    try:
        return not requested_goal(st.session_state.get(brief_key, draft.get(brief_key)))
    except ValueError:
        return False  # Still typing the /goal command.


def document_review_snapshot(workspace):
    policy = _field(workspace, "document", "single")
    options = {"document_review": policy}
    if policy == "single" and _field(workspace, "document-tools", False) is True:
        options["document_tools"] = True
    return options


def review_repair_snapshot(workspace: str, targets=(), *, documents=False) -> dict:
    mode = _field(workspace, "mode", "auto")
    guided = mode == "auto" and _field(workspace, "guided", _default_guidance(workspace, targets))
    # New drafts use guided_rounds for model revisions. The old automatic
    # retry limit can remain in a copied draft but never applies to manual work.
    return {"mode": mode, "max_rounds": 0,
            **({"guided_rounds": int(_field(workspace, "guided-rounds", 2))} if guided else {}),
            **(document_review_snapshot(workspace) if guided and documents else {}),
            **({"qwen4_visual_repetition": False} if guided and not _field(workspace, "qwen4-repetition", True) else {}),
            "score_threshold": float(_field(workspace, "threshold", 80)) / 100}


def document_review_setting(workspace, *, save_field):
    en = st.session_state.get("ui_language", "zh") == "en"
    key = f"workflow-review-repair-document:{workspace}"
    st.session_state[key] = _field(workspace, "document", "single")
    labels = {"single": "Single review" if en else "集中评审", "independent": "Independent reading" if en else "独立盲读复核"}
    policy = st.segmented_control("Text document QA" if en else "文档问答 · 纯文本", tuple(labels), required=True,
                                  key=key, format_func=labels.get, on_change=save_field, args=(workspace, key))
    if policy == "single":
        st.caption("One assessment for the entire dialogue. If revisions are enabled, one correction is exported "
                   "as unreviewed without a grade. It is excluded from verified examples."
                   if en else "整段对话集中核对一次。允许修订时最多重答一次，标注「修订后未复审」，不评级，不作已验证经验。")
        tools = f"workflow-review-repair-document-tools:{workspace}"
        st.session_state[tools] = _field(workspace, "document-tools", False)
        st.checkbox("Search the source and mark evidence (experimental)" if en else "查阅原文并标记证据（实验性）",
                    key=tools, on_change=save_field, args=(workspace, tools),
                    help=("The reviewer can look up passages, mark evidence and check calculations in isolated Python. "
                          "Reading questions use only the visible excerpt. This may add model calls." if en else
                          "评审模型可检索原文、标记证据，并在隔离的 Python 环境中验算。阅读题的检索范围限于题面节选。"
                          "启用后可能增加模型调用次数。"))
    else:
        st.caption("Read the evidence independently, then check the answer by paragraph. Recheck each revision."
                   if en else "主审通过后，独立读题、查阅原文，再逐段核对正式答案。修改后重新复核。")
    return policy


def render_review_repair_settings(workspace: str, package_review: dict, *, save_field, targets=(),
                                  visual_reviewer="", documents=False) -> dict:
    language = st.session_state.get("ui_language", "zh")
    en = language == "en"
    native = _default_guidance(workspace, targets)
    for name, default in (("mode", "auto"), ("threshold", 80), ("guided", native), ("guided-rounds", 2)):
        key = f"workflow-review-repair-{name}:{workspace}"
        # A field that was hidden on the last run can have a saved value but
        # no mounted widget. Send that value when the editor becomes visible.
        st.session_state[key] = _field(workspace, name, default)
    mode_key = f"workflow-review-repair-mode:{workspace}"
    mode = st.segmented_control("Review mode" if language == "en" else "评审方式", ("auto", "human"), required=True,
        key=mode_key, format_func=lambda value: translate_label(
            ("Automatic" if en else "自动评审") if value == "auto" else "人工评分与修正", language),
        on_change=save_field, args=(workspace, mode_key))
    if mode == "auto":
        guided = f"workflow-review-repair-guided:{workspace}"
        if st.toggle("Guided revision" if en else "引导修订",
                     key=guided, on_change=save_field, args=(workspace, guided)):
            single = documents and document_review_setting(workspace, save_field=save_field) == "single"
            if native and not single:
                st.caption("For document-reading SFT, the editor chooses a grade and decides whether to admit the draft. "
                           "The score threshold applies to scored reviews. You can exclude B from both versions in Export."
                           if en else "资料阅读 SFT 由主审决定等级和是否入库。最低分只用于打分评审。可在「输出打包」同时排除含推理版和直答版中的 B 级。")
            elif not single:
                st.caption("Only approved drafts can be exported." if en else "通过复核的稿件才可导出。")
            limit = f"workflow-review-repair-guided-rounds:{workspace}"
            threshold = f"workflow-review-repair-threshold:{workspace}"
            left, right = st.columns(2, gap="small")
            with left:
                label = ("Max revisions · text QA capped at 1" if en else "最多引导次数（纯文档上限 1 次）") if single else (
                    "Max revisions" if en else "最多引导次数")
                count = st.number_input(label, min_value=0, max_value=10,
                                        key=limit, on_change=save_field, args=(workspace, limit))
            with right:
                st.number_input("Score per dimension (%)" if en else "各项最低分（%）", min_value=0,
                                max_value=100, step=5, key=threshold, on_change=save_field, args=(workspace, threshold),
                                help="Minimum 4/5. For grade B, only reasoning may score 3/5." if en else "各项至少 4/5。仅 B 级允许推理单项为 3/5。")
            if single:
                st.caption("Set revisions to 0 to disable corrections. Image QA and /goal keep independent checks."
                           if en else "设为 0 可关闭返修。图文和 /goal 任务仍按各自流程复核，次数上限按上方设置。")
            else:
                st.caption((f"Up to {count} targeted revisions. Each revised draft is checked again.") if en else
                           f"最多定点重答 {count} 次，每稿重新核对。")
            if native and "qwen4" in visual_reviewer.lower():
                penalty = f"workflow-review-repair-qwen4-repetition:{workspace}"
                st.session_state[penalty] = _field(workspace, "qwen4-repetition", True)
                st.toggle("Local Qwen4 · repetition penalty" if en else "本地 Qwen4 · 重复惩罚",
                          key=penalty, on_change=save_field, args=(workspace, penalty),
                          help=("Strata joint image reviews only. Applies 1.05 over the last 512 tokens. "
                                "Switch off to use 1.0. Author and preference sampling stay unchanged." if en else
                                "仅对 Strata 图文联合评审生效。最近 512 个 token 使用 1.05，关闭为 1.0。"
                                "不影响作者和偏好对比较。"))
            if native and count and not single:
                st.caption("After the last revision, the reading editor can make one local edit or undo a change. "
                           "The final check is read-only." if en else
                           "最后一次重答后，阅读主审还可局部修改或撤回一次。随后只读复核，决定入库或暂存。")
            return review_repair_snapshot(workspace, targets, documents=documents)
        st.caption("Review once. For native SFT, accept the first answer or improve it once if needed, without another review. "
                   "The same review can also supply reusable experience. Other formats retain advisory delivery."
                   if language == "en" else "只评审一次。原生 SFT 首稿通过就交付；有实质问题才优化一次，第二稿不复审。通用经验由同次评审给出，其余格式保留建议评审后输出。")
        return review_repair_snapshot(workspace)
    threshold_key = f"workflow-review-repair-threshold:{workspace}"
    st.number_input("Passing score (%)" if en else "通过分数（%）", min_value=0, max_value=100,
                    step=5, key=threshold_key, on_change=save_field, args=(workspace, threshold_key))
    st.caption("You score and edit the drafts. Submission saves a separate version without a model rewrite."
               if en else "生成后由你评分并修改，提交后保留独立版本，不调用模型改写。")
    return review_repair_snapshot(workspace)
