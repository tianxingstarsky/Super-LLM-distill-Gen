"""Workflow-wide model assignment must stay within the visible, active scope."""

from tests.test_workflow_node_settings import TOKEN_LIMITS, _document_ui


def test_apply_verified_vision_model_to_every_active_role_including_questioner():
    ui = _document_ui()
    ui.session_state["workflow-node-scope:demo"] = {
        "nodes": ["ingest", "director", "sft", "preference", "review", "package"],
        "source_mode": "多模态文档",
        "targets": ["sft", "dpo"],
        "review_repair": {"mode": "auto"},
    }
    current = ui.session_state["workflow-node-bindings:demo"]
    other = {"backend": "writer", "model": "beta", **TOKEN_LIMITS}
    current.update(sft={"generation": other}, review={"jev": other}, trim={"generation": other})
    ui.session_state["workflow-node-bindings:demo"] = current
    ui.radio(key="workflow-document-parse-mode:demo").set_value("vision").run()
    assert not ui.exception
    apply = "workflow-unify:demo:ingest:apply"
    assert ui.button(key=apply).disabled
    next(box for box in ui.checkbox if box.label == "我已核实所选模型支持图片输入").check().run()
    ui.button(key="node-vision-save:demo").click().run()
    assert not ui.button(key=apply).disabled
    ui.button(key=apply).click().run()
    assert not ui.exception
    form = ui.session_state["workflow-form-draft:demo"]
    draft = form["workflow-node-bindings:demo"]
    source = draft["ingest"]["vision"]
    for node in ("director", "sft", "preference", "review"):
        assert draft[node]["generation"] == source
        assert node in form["workflow-node-model-confirmations:demo"]
    assert draft["director"]["question"] == source
    assert draft["trim"]["generation"] == draft["review"]["jev"] == other
    assert not draft.get("package")
