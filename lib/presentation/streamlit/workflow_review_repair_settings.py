"""Keep scoring and repair controls together on their workflow node."""
from __future__ import annotations

import streamlit as st

from lib.presentation.streamlit.i18n import translate_label


def _field(workspace, name, default):
    key = f"workflow-review-repair-{name}:{workspace}"
    return st.session_state.get(key, st.session_state.get(
        f"workflow-form-draft:{workspace}", {}).get(key, default))


def _default_guidance(workspace, targets):
    from .workflow_generation_settings import generation_mode
    return any(generation_mode(workspace, node) == "native_joint"
               for node in (targets or ()) if node in {"sft", "multiturn"})


def review_repair_snapshot(workspace: str, targets=()) -> dict:
    mode = _field(workspace, "mode", "auto")
    guided = mode == "auto" and _field(workspace, "guided", _default_guidance(workspace, targets))
    # New drafts use guided_rounds for model revisions. The old automatic
    # retry limit can remain in a copied draft but never applies to manual work.
    return {"mode": mode, "max_rounds": 0,
            **({"guided_rounds": int(_field(workspace, "guided-rounds", 2))} if guided else {}),
            **({"qwen4_visual_repetition": False} if guided and not _field(workspace, "qwen4-repetition", True) else {}),
            "score_threshold": float(_field(workspace, "threshold", 80)) / 100}


def render_review_repair_settings(workspace: str, package_review: dict, *, save_field, targets=(),
                                  visual_reviewer="") -> dict:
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
        if st.toggle("Guided revision and final review" if en else "逐步引导与复核",
                     key=guided, on_change=save_field, args=(workspace, guided)):
            if native:
                st.caption("For document-reading SFT, the editor chooses a grade and decides whether to admit the draft. "
                           "The score threshold applies to scored reviews. You can exclude B from both versions in Export."
                           if en else "资料阅读 SFT 由主审决定等级和是否入库。最低分只用于打分评审。可在「输出打包」同时排除含推理版和直答版中的 B 级。")
            else:
                st.caption("Only approved drafts can be exported." if en else "通过复核的稿件才可导出。")
            limit = f"workflow-review-repair-guided-rounds:{workspace}"
            threshold = f"workflow-review-repair-threshold:{workspace}"
            left, right = st.columns(2, gap="small")
            with left:
                count = st.number_input("Max revisions" if en else "最多引导次数", min_value=0, max_value=10,
                                        key=limit, on_change=save_field, args=(workspace, limit))
            with right:
                st.number_input("Score per dimension (%)" if en else "各项最低分（%）", min_value=0,
                                max_value=100, step=5, key=threshold, on_change=save_field, args=(workspace, threshold),
                                help="Minimum 4/5. For grade B, only reasoning may score 3/5." if en else "各项至少 4/5。仅 B 级允许推理单项为 3/5。")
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
            if native and count:
                st.caption("After the last revision, the reading editor can make one local edit or undo a change. "
                           "The final check is read-only." if en else
                           "最后一次重答后，阅读主审还可局部修改或撤回一次。随后只读复核，决定入库或暂存。")
            return review_repair_snapshot(workspace)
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
