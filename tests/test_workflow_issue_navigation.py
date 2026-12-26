"""Configuration warnings open their real node and field group without calls."""
import re

import pytest
from streamlit.testing.v1 import AppTest

from lib.domain.workflow_qa_director import DEFAULT_TYPE_WEIGHTS
from tests.test_workflow_draft import SCRIPT


def _reveal_receipts(ui):
    return [element.proto.body for element in ui.get("html")
            if "df-workflow-setup-reveal" in element.proto.body]


def _issue_bridge_app():
    code = SCRIPT.replace("'backends':[{'name':'local','models':['writer','judge']}]", "'backends':[]")
    code = code.replace("def canvas(spec,selection_key,**kwargs):", '''def canvas(spec,selection_key,**kwargs):
    from copy import deepcopy
    from lib.presentation.streamlit import workflow_canvas as bridge
    def component(**values):
        st.session_state['fixture-canvas-spec'] = deepcopy(values['spec'])
        return st.session_state.get('fixture-canvas-event')
    with patch.object(bridge, '_canvas', component):
        bridge.render_canvas(spec, selection_key, **kwargs)''')
    return AppTest.from_string(code).run()


@pytest.mark.parametrize("outcome", ["completed", "cancelled"])
def test_issue_navigation_survives_extra_reruns_until_the_exact_bridge_receipt(outcome):
    ui = _issue_bridge_app()
    assert not ui.exception and not _reveal_receipts(ui)
    assert "reveal" not in ui.session_state["fixture-canvas-spec"]
    ui.button(key="fixture-node:ingest").click().run()
    assert not _reveal_receipts(ui), "ordinary canvas selection must preserve page scroll"
    ui.text_input(key="workflow-name:fixture").set_value("Keep this unfinished work").run()
    assert not _reveal_receipts(ui), "editing a draft must preserve page scroll"
    ui.button(key="workflow-config-fix:fixture:model:sft").click().run()
    _assert_open(ui, "sft", "节点设置")
    request = ui.session_state["workflow-setup-reveal:fixture"]
    assert len(_reveal_receipts(ui)) == 1
    assert ui.session_state["fixture-canvas-spec"]["reveal"] == dict(request, key="workbench-canvas-panel")
    assert ui.text_input(key="workflow-name:fixture").value == "Keep this unfinished work"
    ui.run()
    assert not ui.exception and len(_reveal_receipts(ui)) == 1
    assert ui.session_state["workflow-setup-reveal:fixture"] == request, "an extra React/server rerun cannot drop navigation before it runs"
    ui.session_state["fixture-canvas-event"] = {"action": "reveal", "node": "sft",
        "request_serial": request["serial"], "outcome": outcome, "serial": "ack-1"}
    ui.run()
    assert not ui.exception and not _reveal_receipts(ui)
    assert "workflow-setup-reveal:fixture" not in ui.session_state
    _assert_open(ui, "sft", "节点设置")
    assert ui.text_input(key="workflow-name:fixture").value == "Keep this unfinished work"
    ui.run()
    assert not _reveal_receipts(ui), "completed or cancelled navigation never repeats on refresh"
    ui.button(key="workflow-config-fix:fixture:model:sft").click().run()
    newer = ui.session_state["workflow-setup-reveal:fixture"]
    assert newer["serial"] > request["serial"]
    assert len(_reveal_receipts(ui)) == 1, "an old receipt cannot consume a deliberate new click"


@pytest.mark.parametrize("event", [
    {"action": "reveal", "node": "ingest", "request_serial": 1, "outcome": "completed"},
    {"action": "reveal", "node": "sft", "request_serial": 0, "outcome": "completed"},
    {"action": "reveal", "node": "sft", "request_serial": 1, "outcome": "invalid"},
])
def test_invalid_reveal_receipts_do_not_clear_the_pending_issue_or_change_node(event):
    ui = _issue_bridge_app()
    ui.button(key="workflow-config-fix:fixture:model:sft").click().run()
    request = ui.session_state["workflow-setup-reveal:fixture"]
    ui.session_state["fixture-canvas-event"] = event
    ui.run()
    assert not ui.exception
    assert ui.session_state["workflow-setup-reveal:fixture"] == request
    _assert_open(ui, "sft", "节点设置")


@pytest.mark.parametrize("action", [None, "close"])
def test_direct_canvas_actions_cancel_a_pending_setup_reveal(action):
    ui = _issue_bridge_app()
    ui.button(key="workflow-config-fix:fixture:model:sft").click().run()
    ui.session_state["fixture-canvas-event"] = {"action": action, "node": "sft" if action else "ingest", "serial": "direct-1"}
    ui.run()
    assert not ui.exception and not _reveal_receipts(ui)
    assert "workflow-setup-reveal:fixture" not in ui.session_state
    assert ui.session_state["workflow-setup-node:fixture"] == ("sft" if action else "ingest")
    assert ui.session_state["canvas-open:setup-canvas:fixture"] is (action is None)


def test_closing_native_settings_cancels_pending_navigation_before_a_later_reopen():
    ui = _issue_bridge_app()
    ui.button(key="workflow-config-fix:fixture:model:sft").click().run()
    ui.button(key="workflow-close-config:fixture").click().run()
    assert not ui.exception and not _reveal_receipts(ui)
    assert "workflow-setup-reveal:fixture" not in ui.session_state
    ui.session_state["canvas-open:setup-canvas:fixture"] = True
    ui.run()
    assert not _reveal_receipts(ui), "ordinary reopening does not resurrect cancelled navigation"


def _assert_open(ui, node, tab):
    assert not ui.exception
    assert ui.session_state["workflow-setup-node:fixture"] == node
    assert ui.session_state["canvas-open:setup-canvas:fixture"] is True
    if node != "agent":
        assert ui.session_state[f"workflow-node-tabs:fixture:{node}"] == tab


@pytest.mark.parametrize("node", ["sft", "cot"])
def test_style_warning_opens_matching_node_prompt_tab_and_preserves_other_drafts(node):
    ui = AppTest.from_string(SCRIPT)
    if node == "cot":
        # Exercise a retained legacy authoring node through a saved draft.
        ui.session_state["workflow-form-draft:fixture"] = {
            "workflow-targets:fixture:自动推荐": ["sft", "cot"],
            "workflow-generation-answer-mode:fixture:sft": "joint",
        }
    ui.run()
    ui.text_input(key="workflow-name:fixture").set_value("Keep this run name").run()
    ui.button(key=f"fixture-node:{node}").click().run()
    if node == "sft":
        ui.radio(key="workflow-generation-answer-mode:fixture:sft").set_value("native_joint").run()
        assert not any(toggle.key == "workflow-generation-enabled:fixture:sft" for toggle in ui.toggle)
    else:
        ui.toggle(key=f"workflow-generation-enabled:fixture:{node}").set_value(True).run()
    ui.selectbox(key=f"workflow-generation-style:fixture:{node}").set_value("custom").run()
    ui.button(key="fixture-node:ingest").click().run()
    key = f"workflow-config-fix:fixture:style:{node}"
    assert ui.button(key="workflow-create:fixture").disabled
    ui.button(key=key).click().run()
    _assert_open(ui, node, "提示词与风格")
    assert ui.text_input(key="workflow-name:fixture").value == "Keep this run name"
    assert ui.text_area(key=f"workflow-generation-instruction:fixture:{node}").value == ""
    ui.text_area(key=f"workflow-generation-instruction:fixture:{node}").set_value("Check the source first.").run()
    assert not any(button.key == key for button in ui.button)


def test_trim_warning_opens_its_template_without_changing_other_prompts():
    ui = AppTest.from_string(SCRIPT).run()
    prompt_id = ui.selectbox(key="workflow-node-prompt-selection:fixture:sft").value
    source_prompt = f"workflow-node-prompt:fixture:sft:{prompt_id}"
    ui.text_area(key=source_prompt).set_value("Keep these SFT instructions.").run()
    ui.toggle(key="workflow-trim-enabled:fixture").set_value(True).run()
    ui.button(key="fixture-node:trim").click().run()
    ui.selectbox(key="workflow-trim-template:fixture").set_value("custom").run()
    ui.button(key="fixture-node:sft").click().run()
    ui.button(key="workflow-config-fix:fixture:trim:trim").click().run()
    _assert_open(ui, "trim", "提示词与风格")
    assert ui.selectbox(key="workflow-trim-template:fixture").value == "custom"
    assert ui.session_state["workflow-form-draft:fixture"][source_prompt] == "Keep these SFT instructions."


def test_prompt_warning_selects_the_actual_invalid_template_after_another_node_is_selected():
    ui = AppTest.from_string(SCRIPT).run()
    # Ordinary generation still exposes its separate author and score templates.
    ui.radio(key="workflow-generation-answer-mode:fixture:sft").set_value("joint").run()
    selection = "workflow-node-prompt-selection:fixture:sft"
    author_prompt = ui.selectbox(key=selection).value
    assert author_prompt != "workflow.jev_score"
    ui.selectbox(key=selection).set_value("workflow.jev_score").run()
    invalid_key = "workflow-node-prompt:fixture:sft:workflow.jev_score"
    ui.text_area(key=invalid_key).set_value(" ").run()
    ui.selectbox(key=selection).set_value(author_prompt).run()
    ui.button(key="fixture-node:ingest").click().run()
    ui.button(key="workflow-config-fix:fixture:prompt:sft").click().run()
    _assert_open(ui, "sft", "提示词与风格")
    assert ui.selectbox(key=selection).value == "workflow.jev_score"
    assert ui.text_area(key=invalid_key).value == " "
    assert ui.button(key="workflow-create:fixture").disabled


def test_missing_models_are_separate_clickable_node_errors():
    code = SCRIPT.replace("'backends':[{'name':'local','models':['writer','judge']}]", "'backends':[]")
    ui = AppTest.from_string(code).run()
    ui.button(key="fixture-node:ingest").click().run()
    action = ui.button(key="workflow-config-fix:fixture:model:sft")
    assert "生成模型" in action.label and "过程核对模型" not in action.label
    assert not any(button.key == "workflow-next-config:fixture" for button in ui.button)
    action.click().run()
    _assert_open(ui, "sft", "节点设置")
    assert ui.button(key="workflow-create:fixture").disabled


@pytest.mark.parametrize("invalid_rules", [False, True])
def test_director_issue_opens_settings_or_rules_for_the_actual_failure(invalid_rules):
    ui = AppTest.from_string(SCRIPT).run()
    assert not any(toggle.key == "workflow-director-enabled:fixture" for toggle in ui.toggle)
    assert any(button.key == "fixture-node:director" for button in ui.button)
    ui.button(key="fixture-node:director").click().run()
    if invalid_rules:
        ui.text_area(key="workflow-director-question-rules:fixture").set_value(" ").run()
    else:
        ui.selectbox(key="workflow-director-learning-goal:fixture").set_value("mixed").run()
        ui.selectbox(key="workflow-director-mode:fixture").set_value("balanced").run()
        # Mixed goals use a separate probability for closed-book questions.
        for name in set(DEFAULT_TYPE_WEIGHTS) - {"closed_book"}:
            ui.number_input(key=f"workflow-director-weight:fixture:{name}").set_value(0).run()
    ui.button(key="fixture-node:sft").click().run()
    ui.button(key="workflow-config-fix:fixture:director:director").click().run()
    _assert_open(ui, "director", "提示词与风格" if invalid_rules else "节点设置")
    assert ui.button(key="workflow-create:fixture").disabled


def test_isolated_agent_environment_warning_opens_the_agent_verification_settings():
    code = SCRIPT.replace(
        "def agent_replay_capabilities(self): return {}",
        "def agent_replay_capabilities(self): return {}\n"
        "    def check_agent_sandbox(self): raise AssertionError('No environment checks in navigation tests')",
    )
    ui = AppTest.from_string(code).run()
    ui.segmented_control(key="workflow-source-mode:fixture").set_value("Agent 上下文").run()
    ui.pills(key="workflow-targets:fixture:自动推荐").set_value(["agent", "sft"]).run()
    ui.button(key="fixture-node:agent").click().run()
    ui.radio(key="workflow-agent-processing-choice:fixture").set_value("replay").run()
    ui.selectbox(key="agent-mode-choice:fixture").set_value("isolated").run()
    ui.button(key="fixture-node:sft").click().run()
    ui.button(key="workflow-config-fix:fixture:agent:agent").click().run()
    _assert_open(ui, "agent", "节点设置")
    assert ui.selectbox(key="agent-mode-choice:fixture").value == "isolated"
    assert ui.button(key="workflow-create:fixture").disabled


def test_old_budget_metadata_does_not_add_a_price_configuration_barrier():
    code = SCRIPT.replace("'roles':{},", "'roles':{},'budget':{'max_total_usd':1,'hard_stop':True},")
    code = code.replace("WorkflowNodeModelsApplication(Inventory()))",
                        "WorkflowNodeModelsApplication(Inventory()), backend_application=Inventory())")
    ui = AppTest.from_string(code).run()
    assert not ui.exception
    chosen = ui.selectbox(key="node-model:fixture:sft:generation:model:local").value
    ui.button(key="fixture-node:ingest").click().run()
    assert not any(button.key == "workflow-config-fix:fixture:prices:sft" for button in ui.button)
    assert ui.session_state['workflow-node-bindings:fixture']['sft']['generation']['model'] == chosen
    # Actual missing configuration still has a repair entry. Clearing a model
    # remains an explicit edit; old budget metadata must not replace it.
    ui.button(key='fixture-node:sft').click().run()
    ui.selectbox(key='node-model:fixture:sft:generation:model:local').set_value(None).run()
    ui.button(key='fixture-node:ingest').click().run()
    ui.button(key='workflow-config-fix:fixture:model:sft').click().run()
    _assert_open(ui, 'sft', '节点设置')
    assert ui.selectbox(key='node-model:fixture:sft:generation:backend').value is None
    assert 'generation' not in ui.session_state['workflow-node-bindings:fixture']['sft']
    assert not any(button.key == 'workflow-config-fix:fixture:prices:sft' for button in ui.button)
    assert ui.button(key="workflow-create:fixture").disabled


def test_image_parser_warning_opens_input_settings_and_keeps_the_selected_image():
    code = SCRIPT.replace("'fixture.txt'", "'fixture.png'")
    ui = AppTest.from_string(code).run()
    sources = "workflow-sources:fixture:文档资料"
    ui.multiselect(key=sources).set_value(["fixture.png"]).run()
    ui.button(key="fixture-node:ingest").click().run()
    ui.radio(key="workflow-document-parse-mode:fixture").set_value("native").run()
    ui.button(key="fixture-node:sft").click().run()
    ui.button(key="workflow-config-fix:fixture:image-parser:ingest").click().run()
    _assert_open(ui, "ingest", "节点设置")
    assert ui.multiselect(key=sources).value == ["fixture.png"]
    assert ui.button(key="workflow-create:fixture").disabled


def test_cpt_image_review_warning_opens_cpt_settings_without_confirming_capabilities():
    ui = AppTest.from_string(SCRIPT).run()
    ui.pills(key="workflow-targets:fixture:自动推荐").set_value(["cpt", "sft"]).run()
    ui.button(key="fixture-node:cpt").click().run()
    ui.radio(key="workflow-cpt-review-mode:fixture").set_value("vision").run()
    ui.button(key="fixture-node:sft").click().run()
    ui.button(key="workflow-config-fix:fixture:cpt-vision:cpt").click().run()
    _assert_open(ui, "cpt", "节点设置")
    assert ui.radio(key="workflow-cpt-review-mode:fixture").value == "vision"
    assert ui.button(key="workflow-create:fixture").disabled


def test_english_issue_and_tab_selection_stay_english_then_follow_language_changes():
    code = SCRIPT.replace("import streamlit as st", """import streamlit as st
from lib.presentation.streamlit.i18n import install_streamlit_localization
install_streamlit_localization()
st.session_state.setdefault('ui_language', 'en')""", 1)
    ui = AppTest.from_string(code).run()
    assert ui.radio(key="workflow-generation-answer-mode:fixture:sft").value == "native_joint"
    assert not any(toggle.key == "workflow-generation-enabled:fixture:sft" for toggle in ui.toggle)
    ui.selectbox(key="workflow-generation-style:fixture:sft").set_value("custom").run()
    action = ui.button(key="workflow-config-fix:fixture:style:sft")
    assert not re.search(r"[\u4e00-\u9fff]", action.label)
    action.click().run()
    _assert_open(ui, "sft", "Prompts and style")
    ui.session_state["ui_language"] = "zh"
    ui.run()
    _assert_open(ui, "sft", "提示词与风格")


def test_incomplete_output_rules_open_their_node_and_keep_unrelated_drafts():
    ui = AppTest.from_string(SCRIPT).run()
    ui.segmented_control(key="workflow-source-mode:fixture").set_value("开放需求").run()
    brief = "Design maintenance conversations for equipment safety."
    ui.text_area(key="workflow-open-brief:fixture").set_value(brief).run()
    ui.button(key="fixture-node:sft").click().run()
    ui.text_input(key="workflow-name:fixture").set_value("Keep this configured task").run()
    prompt_id = ui.selectbox(key="workflow-node-prompt-selection:fixture:sft").value
    source_prompt = f"workflow-node-prompt:fixture:sft:{prompt_id}"
    ui.text_area(key=source_prompt).set_value("Preserve these generation instructions.").run()
    assert not ui.button(key="workflow-create:fixture").disabled
    prefix = "control-text-ui:fixture:sft"
    # Recover a previously saved invalid configuration. New edits cannot
    # produce this state because an explicit valid commit is now required.
    from lib.contexts.datasets.api import default_control_text_config
    invalid = default_control_text_config()
    invalid["rules"][0]["marker"] = ""
    draft = dict(ui.session_state["workflow-form-draft:fixture"])
    draft["workflow-control-text:fixture:sft"] = invalid
    ui.session_state["workflow-form-draft:fixture"] = draft
    ui.run()
    assert not ui.exception
    assert ui.button(key="workflow-create:fixture").disabled
    ui.button(key="fixture-node:ingest").click().run()
    key = "workflow-config-fix:fixture:control-text:sft"
    ui.button(key=key).click().run()
    _assert_open(ui, "sft", "输出适配")
    assert ui.text_input(key=f"{prefix}:0:marker").value == ""
    assert ui.text_input(key="workflow-name:fixture").value == "Keep this configured task"
    assert ui.text_area(key="workflow-open-brief:fixture").value == brief
    assert ui.session_state["workflow-form-draft:fixture"][source_prompt] == "Preserve these generation instructions."
    assert ui.button(key="workflow-create:fixture").disabled
    ui.button(key=f"{prefix}:edit").click().run()
    ui.text_input(key=f"{prefix}:0:marker").set_value("[[RESTORED_VERBOSITY]]").run()
    assert ui.button(key="workflow-create:fixture").disabled
    ui.button(key=f"{prefix}:save").click().run()
    assert not ui.exception
    assert not any(button.key == key for button in ui.button)
    assert not ui.button(key="workflow-create:fixture").disabled
    assert ui.session_state["workflow-form-draft:fixture"]["workflow-control-text:fixture:sft"]["rules"][0]["marker"] == "[[RESTORED_VERBOSITY]]"
