"""Contrastive design controls live on the preference node."""
import streamlit as st
from lib.contexts.workflows.contracts import validate_preference_design
from lib.presentation.streamlit.i18n import translate_label
from lib.presentation.streamlit.workflow_review_repair_settings import review_repair_snapshot


def _value(workspace, name, default):
    key = f"workflow-preference-{name}:{workspace}"
    return st.session_state.get(f"workflow-form-draft:{workspace}", {}).get(key, st.session_state.get(key, default))


def preference_design_snapshot(workspace):
    return validate_preference_design({"mode": _value(workspace, "mode", "associative_drift_short"),
        **({"reviewed_only": True} if _value(workspace, "reviewed-only", False) else {}),
        "reuse_reviewed_failures": bool(_value(workspace, "reuse-failures", True)),
        "negative_reasoning_max_chars": int(_value(workspace, "negative-chars", 160)),
        "negative_reasoning_max_ratio": float(_value(workspace, "negative-ratio", 25)) / 100})


def render_preference_settings(workspace, *, save_field):
    language = st.session_state.get("ui_language", "zh")
    st.markdown("**" + translate_label("负例设计", language) + "**")
    automatic = review_repair_snapshot(workspace)["mode"] == "auto"
    only_key = f"workflow-preference-reviewed-only:{workspace}"
    st.session_state[only_key] = _value(workspace, "reviewed-only", False)
    reviewed_only = st.checkbox("Use only reviewed failures" if language == "en" else "仅复用真实失败稿",
        key=only_key, disabled=not automatic and not st.session_state[only_key],
        on_change=save_field, args=(workspace, only_key))
    if not automatic:
        st.caption("Select automatic review to use reviewed failures only."
                   if language == "en" else "仅复用真实失败稿需要在评审节点选择自动评审。")
    if automatic:
        st.caption("DPO compares real revisions with the same history and original images. A blind win needs a verified "
                   "gain of at least two points in correctness, grounding, reasoning or instruction following, with no "
                   "regression. Unpaired SFT records keep their own grades."
                   if language == "en" else "DPO 在相同上文和原图下盲比真实返修。确认修复且没有退步后，正确性、依据、"
                   "推理或指令遵循中的主改进项至少提升 2 分才配对。未配对不影响已合格的 SFT。")
    if reviewed_only:
        st.caption("Keep the original answer and reasoning from a confirmed failure on this task. "
                   "Skip unpaired answers without generating a substitute. Each pair still undergoes comparison."
                   if language == "en" else "保留同题已确认失败的原稿和完整推理。没有合适原稿时跳过，不生成替代稿。配对后仍须比较两份回答。")
    key = f"workflow-preference-mode:{workspace}"
    st.session_state[key] = _value(workspace, "mode", "associative_drift_short")
    st.radio("负例类型", ("associative_drift_short", "opposite_short", "off_topic_short"), horizontal=True, key=key,
        format_func=lambda mode: {"associative_drift_short": "错误联想渐进跑题", "off_topic_short": "完全无关话题（旧模式）",
                                  "opposite_short": "相反结论＋短推理"}[mode],
        disabled=reviewed_only, on_change=save_field, args=(workspace, key))
    if not reviewed_only:
        reuse_key = f"workflow-preference-reuse-failures:{workspace}"
        st.session_state[reuse_key] = bool(_value(workspace, "reuse-failures", True))
        st.checkbox("优先复用评审失败稿", key=reuse_key, on_change=save_field, args=(workspace, reuse_key))
        st.caption("Synthetic negatives are a fallback for text. Visual DPO requires a real, verified edit."
                   if language == "en" else "单轮文本缺少真实失败稿时可按所选类型生成负例。图文 DPO 只取核实过的真实返修，关闭复用将不产生图文偏好对。")
    left, right = st.columns(2)
    for column, name, label, default, minimum, maximum, step in (
        (left, "negative-chars", "负例推理字符上限", 160, 20, 1000, 5),
        (right, "negative-ratio", "负例与正例推理长度比上限（%）", 25.0, 5.0, 50.0, 5.0),
    ):
        key = f"workflow-preference-{name}:{workspace}"
        st.session_state[key] = _value(workspace, name, default)
        column.number_input(label, min_value=minimum, max_value=maximum, step=step,
            key=key, disabled=reviewed_only, on_change=save_field, args=(workspace, key))
    if not reviewed_only:
        st.caption("长度限制只用于合成负例。真实失败稿不截短，双方仍独立评分并满足原有分差；提示词可在本节点修改。")
