"""Contrastive design controls live on the preference node."""
import streamlit as st
from lib.contexts.workflows.contracts import validate_preference_design
from lib.presentation.streamlit.i18n import translate_label
from lib.presentation.streamlit.workflow_review_repair_settings import review_repair_snapshot


def _value(workspace, name, default):
    key = f"workflow-preference-{name}:{workspace}"
    return st.session_state.get(f"workflow-form-draft:{workspace}", {}).get(key, st.session_state.get(key, default))


def preference_design_snapshot(workspace, *, real_revisions=False):
    return validate_preference_design({"mode": _value(workspace, "mode", "associative_drift_short"),
        **({"reviewed_only": True} if real_revisions or _value(workspace, "reviewed-only", False) else {}),
        "reuse_reviewed_failures": bool(_value(workspace, "reuse-failures", True)),
        "negative_reasoning_max_chars": int(_value(workspace, "negative-chars", 160)),
        "negative_reasoning_max_ratio": float(_value(workspace, "negative-ratio", 25)) / 100})


def render_preference_settings(workspace, *, save_field, real_revisions=False):
    language = st.session_state.get("ui_language", "zh")
    en = language == "en"
    st.markdown("**" + translate_label("负例设计", language) + "**")
    scope = st.session_state.get(f"workflow-node-scope:{workspace}", {})
    targets = scope.get("targets", ())
    review = scope.get("review_repair") or review_repair_snapshot(workspace, targets)
    automatic = review["mode"] == "auto"
    if real_revisions:
        st.caption("This workflow uses real failed drafts only. Choose a custom workflow to configure synthetic alternatives."
                   if en else "此工作流只使用真实返修。需要另行生成负例时，请选择自定义流程。")
        return
    only_key = f"workflow-preference-reviewed-only:{workspace}"
    st.session_state[only_key] = _value(workspace, "reviewed-only", False)
    # After switching to manual scoring a previously checked option must
    # remain reachable so the user can resolve the conflict in this node.
    reviewed_only = st.checkbox("Use only reviewed failures" if en else "仅复用真实失败稿",
        key=only_key, disabled=not automatic and not st.session_state[only_key],
        on_change=save_field, args=(workspace, only_key))
    if not automatic:
        if reviewed_only:
            st.warning("Clear this option or select automatic review in the review node."
                       if en else "当前为人工评分。请取消「仅复用真实失败稿」，或到评审节点切换为自动评审。")
            return
        st.caption("To use only reviewed failures, select automatic review in the review node."
                   if en else "如需只用真实失败稿，请在评审节点切换为自动评审。")
    elif "dpo" in targets and "guided_rounds" in review and (reviewed_only or _value(workspace, "reuse-failures", True)):
        st.caption("DPO compares real revisions against the same history and images. One dimension must improve by "
                   "at least two points with a verified fix and no regression. Unpaired SFT records keep their grades."
                   if en else "DPO 在相同上文和原图下盲比真实返修。确认修复且没有退步后，正确性、依据、"
                   "推理或指令遵循中的主改进项至少提升 2 分才配对。未配对不影响已合格的 SFT。")
    if reviewed_only:
        st.caption("Each pair retains the original failed answer and its reasoning. Unpaired answers are skipped."
                   if en else "保留同题失败稿的回答和完整推理。没有合适原稿时自动跳过，不生成替代稿。")
        return
    reuse_key = f"workflow-preference-reuse-failures:{workspace}"
    st.session_state[reuse_key] = bool(_value(workspace, "reuse-failures", True))
    st.checkbox("优先复用评审失败稿", key=reuse_key, on_change=save_field, args=(workspace, reuse_key))
    if automatic and "dpo" in targets and scope.get("source_mode") == "多模态文档":
        st.caption("Visual DPO requires a real revision. Disabling reuse produces no image pairs."
                   if en else "图文 DPO 只取核实过的真实返修，关闭复用将不产生图文偏好对。")
    key = f"workflow-preference-mode:{workspace}"
    st.session_state[key] = _value(workspace, "mode", "associative_drift_short")
    st.radio("负例类型", ("associative_drift_short", "opposite_short", "off_topic_short"), horizontal=True, key=key,
        format_func=lambda mode: {"associative_drift_short": "错误联想渐进跑题", "off_topic_short": "完全无关话题（旧模式）",
                                  "opposite_short": "相反结论＋短推理"}[mode],
        on_change=save_field, args=(workspace, key))
    left, right = st.columns(2)
    for column, name, label, default, minimum, maximum, step in (
        (left, "negative-chars", "负例推理字符上限", 160, 20, 1000, 5),
        (right, "negative-ratio", "负例与正例推理长度比上限（%）", 25.0, 5.0, 50.0, 5.0),
    ):
        key = f"workflow-preference-{name}:{workspace}"
        st.session_state[key] = _value(workspace, name, default)
        column.number_input(label, min_value=minimum, max_value=maximum, step=step,
            key=key, on_change=save_field, args=(workspace, key))
    st.caption("Type and length limits apply only to synthetic negatives. Real failures retain their full reasoning."
               if en else "类型和长度只约束合成负例，真实失败稿保留完整推理。")
