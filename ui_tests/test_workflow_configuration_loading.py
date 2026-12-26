"""Count actual workbench reruns and deferred reads without timing assertions."""
import json

from streamlit.testing.v1 import AppTest

from tests.test_workflow_draft import SCRIPT


def _workbench():
    code = SCRIPT.replace("class Sources:", """
def count(field):
    st.session_state[field] = st.session_state.get(field, 0) + 1
def history(workspace, scope, *args, **kwargs):
    count('history')
    st.text_area('Draft direction', key=f'experience-evolution:{workspace}:{scope}:instruction')
class Suggestions:
    def list_pending(self, *args, **kwargs):
        count('suggestions')
        return []
count('renders')
class Sources:""").replace(
        "with patch.object(page,'render_canvas',canvas):",
        "with patch('lib.presentation.streamlit.experience_evolution_controls.render_experience_evolution', history):"
    ).replace("WorkflowNodeModelsApplication(Inventory()))",
              "WorkflowNodeModelsApplication(Inventory()), control_suggestions=Suggestions())")
    return AppTest.from_string(code, default_timeout=15).run()


def _canvas(ui):
    return next(data for item in ui.get("component_instance")
                if (data := json.loads(item.proto.json_args)).get("key", "").startswith("setup-canvas:fixture:"))


def test_setup_selection_and_close_draw_graph_and_inspector_in_one_run():
    ui = _workbench()
    assert not ui.exception
    for serial, node, opened in [(1, "review", True), (2, "sft", True), (3, "sft", False)]:
        previous = ui.session_state["renders"]
        event = {"node": node, "serial": serial, **({} if opened else {"action": "close"})}
        ui.session_state[_canvas(ui)["key"]] = event
        ui.run()
        assert not ui.exception
        assert ui.session_state["renders"] == previous + 1
        assert ui.session_state["workflow-setup-node:fixture"] == _canvas(ui)["spec"]["selected"] == node
        assert _canvas(ui)["spec"]["inspector"]["open"] is opened
        assert f"workflow-node-tabs:fixture:{node}" in ui.session_state


def test_hidden_edition_history_and_review_suggestions_are_not_read_on_form_edits():
    ui = _workbench()
    tabs = "workflow-node-tabs:fixture:sft"
    panel = "workflow-experience-panel:fixture:reasoning"
    draft = "experience-evolution:fixture:reasoning:instruction"
    ui.session_state[tabs] = "提示词与风格"
    ui.run()
    assert not ui.exception
    assert "history" not in ui.session_state and "suggestions" not in ui.session_state
    ui.session_state[panel] = True
    ui.run()
    assert ui.session_state["history"] == 1
    ui.text_area(key=draft).set_value("Preserve these edits.").run()
    reads = ui.session_state["history"]
    ui.session_state[panel] = False
    ui.run()
    ui.session_state[tabs] = "输出适配"
    ui.run()
    assert ui.session_state["history"] == reads and ui.session_state["suggestions"] == 1
    ui.session_state[tabs] = "提示词与风格"
    ui.session_state[panel] = True
    ui.run()
    assert not ui.exception
    assert ui.session_state["suggestions"] == 1
    assert ui.text_area(key=draft).value == "Preserve these edits."
