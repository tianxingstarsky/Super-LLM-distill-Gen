"""Expert experience stays editable beside the processing step that uses it."""
import streamlit as st

from lib.domain.agent_experience import EXPERIENCE_SCOPES as SCOPES, default_experience_text, experience_scope, validate_agent_experience
from lib.presentation.streamlit.prompt_library_controls import render_prompt_library

LABELS = {"director": "对话设计", "question": "提问", "answer": "回答",
          "reasoning": "推理", "review": "评审", "cpt": "语料清洗", "preference": "偏好对照"}


def _field(workspace, key, default):
    return st.session_state.get(f"workflow-form-draft:{workspace}", {}).get(
        key, st.session_state.get(key, default))


def experience_configuration(workspace):
    return {scope: {"text": _field(workspace, f"workflow-agent-experience-text:{workspace}:{scope}",
                                  default_experience_text(scope)),
                    "enabled": _field(workspace, f"workflow-agent-experience-enabled:{workspace}:{scope}", True)}
            for scope in SCOPES}


def experience_has_issue(config):
    try:
        validate_agent_experience(config)
    except (ValueError, TypeError):
        return True
    return False


def invalid_experience_scopes(config):
    return [scope for scope in SCOPES if experience_has_issue({scope: config[scope]})]


def _restore_experience(workspace, scope, save_field):
    from lib.presentation.streamlit.prompt_library_controls import prompt_library_key

    for field, value in (("text", default_experience_text(scope)), ("enabled", True)):
        key = f"workflow-agent-experience-{field}:{workspace}:{scope}"
        st.session_state[key] = value
        save_field(workspace, key)
    parent_key = f"workflow-agent-experience-parent:{workspace}:{scope}"
    st.session_state[parent_key] = None
    st.session_state[f"experience-evolution:{workspace}:{scope}:parent"] = None
    save_field(workspace, parent_key)
    st.session_state[prompt_library_key(workspace, f"experience:{scope}", "selection")] = None


def render_inactive_experience_issue(workspace, scope, *, save_field):
    st.caption(LABELS[scope])
    st.warning("未启用步骤的经验内容无效，可恢复这份经验后继续。")
    st.button("恢复这份经验", key=f"workflow-experience-recover:{workspace}:{scope}",
              on_click=_restore_experience, args=(workspace, scope, save_field))


def render_experience(workspace, prompt_id, *, save_field, prompt_library):
    scope = experience_scope(prompt_id)
    if scope is None:
        return
    text_key = f"workflow-agent-experience-text:{workspace}:{scope}"
    enabled_key = f"workflow-agent-experience-enabled:{workspace}:{scope}"
    parent_key = f"workflow-agent-experience-parent:{workspace}:{scope}"
    default = default_experience_text(scope)
    st.session_state[text_key] = _field(workspace, text_key, default)
    st.session_state[enabled_key] = _field(workspace, enabled_key, True)
    # An occasional long-form editor does not expand the canvas/node window.
    panel = st.popover("评审补充规则" if scope == "review" else "长期经验", width="stretch",
                       key=f"workflow-experience-panel:{workspace}:{scope}",
                       on_change="ignore" if scope == "review" else "rerun")
    with panel:
        st.caption(LABELS[scope])
        st.caption("预存处理经验、适用条件与正反例。按当前步骤加入系统指令；不会把历史答案当作知识。")
        st.caption("同类角色共用这份经验；节点完整模板仍各自保存。")
        st.toggle("启用评审补充规则" if scope == "review" else "启用长期经验",
                  key=enabled_key, on_change=save_field, args=(workspace, enabled_key))
        render_prompt_library(prompt_library, workspace, f"experience:{scope}",
                              fields={"text": text_key, "enabled": enabled_key},
                              defaults={"text": default, "enabled": True}, save_field=save_field,
                              restore_extras={parent_key: None},
                              label="我的经验模板", save_label="保存经验")
        # Listing editions verifies every stored file. Keep that work out of
        # unrelated form edits. The review role only renders an explanatory note.
        prefix = f"experience-evolution:{workspace}:{scope}:"
        if scope == "review" or panel.open or st.session_state.get(prefix + "upload") is not None:
            from lib.presentation.streamlit.experience_evolution_controls import render_experience_evolution
            render_experience_evolution(workspace, scope, prompt_id,
                text_key=text_key, enabled_key=enabled_key, save_field=save_field)
        else:
            # A template reset can detach the parent while the editor is hidden.
            if parent_key in st.session_state:
                st.session_state[prefix + "parent"] = st.session_state[parent_key]
            # Retain unfinished edits when Streamlit unmounts the hidden fields.
            # An active file uploader above has to stay mounted to retain bytes.
            for field in ("instruction", "text", "version", "other", "google-outcome"):
                key = prefix + field
                if key in st.session_state:
                    st.session_state[key] = st.session_state[key]
        st.text_area("评审补充规则正文" if scope == "review" else "经验正文", key=text_key, height=300, max_chars=32768,
                     on_change=save_field, args=(workspace, text_key))
        if experience_has_issue({scope: {"text": st.session_state[text_key], "enabled": st.session_state[enabled_key]}}):
            st.error("长期经验内容无效，请恢复默认或使用不超过 32 KiB 的 UTF-8 文本。")
    if scope == "review":
        st.caption("评审补充规则已启用 · 手动维护，不参与进化" if st.session_state[enabled_key] else "评审补充规则已关闭")
    else:
        st.caption("长期经验已启用 · 可编辑、保存与恢复默认" if st.session_state[enabled_key] else "长期经验已关闭")


def render_pinned_experience(recipe, prompt_id, run_id):
    if recipe.get("agent_experience_version") != 1:
        return
    # Older snapshots store the edition on the recipe only.
    experience = recipe.get("agent_experience") or {}
    scope = experience_scope(prompt_id, version=experience.get("version", recipe["agent_experience_version"]))
    if scope is None:
        return
    agent_editor = (prompt_id == "workflow.agent_trajectory_optimization"
                    and recipe.get("agent_trajectory_optimization_version") == 1)
    pinned = (recipe.get("agent_reasoning_memory", {}) if agent_editor
              else experience.get("scopes", {}).get(scope, {}))
    if pinned.get("enabled") is not True:
        st.caption("评审补充规则已关闭" if scope == "review" else "长期经验已关闭")
        return
    with st.popover("评审补充规则" if scope == "review" else "长期经验", width="stretch"):
        if agent_editor:
            en = st.session_state.get("ui_language") == "en"
            st.caption("Frozen experience baseline. The editing report shows the text actually retrieved for each trajectory."
                       if en else "已固定的经验基线；每条轨迹实际召回的文字见编辑报告。")
            if reference := pinned.get("edition_ref"):
                st.caption(("Adopted edition: " if en else "采用经验版本：") + reference["id"])
        else:
            st.caption("本次任务已固定的经验；复制为新草稿后可以修改。")
        st.text_area("经验正文", value=pinned.get("text", ""), height=300, disabled=True,
                     key=f"workflow-run-experience:{run_id}:{scope}")
