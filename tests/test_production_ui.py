"""Delivery quantity controls stay consistent with durable drafts."""
from streamlit.testing.v1 import AppTest

from lib.bootstrap.creation_drafts import creation_draft_application
from tests.test_workflow_draft import SCRIPT


def production_screen(output, english=False):
    from pathlib import Path
    import streamlit as st
    from lib.bootstrap.creation_drafts import creation_draft_application
    from lib.presentation.streamlit.workflow_page import TARGET_LABELS, _draft_number, _save_draft_value
    from lib.presentation.streamlit.workflow_production_settings import render_delivery_goal

    if english:
        from lib.presentation.streamlit.i18n import install_streamlit_localization
        st.session_state['ui_language'] = 'en'
        install_streamlit_localization()
    st.session_state["ws"] = "fixture"
    drafts = creation_draft_application(Path(output))
    st.session_state["workflow-draft-application:fixture"] = drafts
    if "workflow-form-draft:fixture" not in st.session_state:
        st.session_state["workflow-form-draft:fixture"] = drafts.load()
    targets = st.multiselect("Targets", ["sft", "dpo", "cot", "cpt", "agent"],
                             default=["sft", "dpo"], key="fixture-targets")
    count, production = render_delivery_goal("fixture", targets, "文档资料", TARGET_LABELS,
                                             _draft_number, _save_draft_value)
    st.session_state["fixture-production"] = production
    st.session_state["fixture-candidates"] = count


def test_fresh_workbench_defaults_to_one_sft_goal():
    ui = AppTest.from_string(SCRIPT).run()
    assert not ui.exception
    assert ui.pills(key="workflow-targets:fixture:自动推荐").value == ["sft"]
    assert ui.session_state["workflow-production-enabled:fixture"] is True
    assert not any(item.key == "workflow-production-enabled:fixture" for item in ui.toggle)
    assert ui.number_input(key="workflow-count:fixture").label == "样本量上限"
    assert ui.selectbox(key="workflow-production-policy:fixture").value == "quality_first"
    assert ui.number_input(key="workflow-max-units:fixture").max == 1000000


def test_delivery_progress_does_not_duplicate_internal_request_error_codes():
    def screen():
        from lib.presentation.streamlit.workflow_production_settings import render_delivery_progress
        render_delivery_progress({"status": "failed", "production": {
            "stop_reason": "service_authentication_failed", "goals": {
                "sft": {"goal": 100, "eligible": 10, "stop_reason": "service_authentication_failed"}}}})
    ui = AppTest.from_function(screen).run()
    assert not ui.exception
    assert not ui.warning
    assert "service_authentication_failed" not in ui.get("progress")[0].proto.text
    assert "10 / 100" in ui.get("progress")[0].proto.text


def test_empty_input_is_not_described_as_successful_source_coverage():
    def screen():
        from lib.presentation.streamlit.workflow_production_settings import render_delivery_progress
        render_delivery_progress({"status": "needs_attention",
            "input_summary": {"units": 2, "ready": 0, "quarantined": 2},
            "production": {"version": 2, "stop_reason": "source_coverage_complete", "goals": {
                "sft": {"goal": 2, "eligible": 0, "stop_reason": "source_coverage_complete"}}}})
    ui = AppTest.from_function(screen).run()
    assert not ui.exception
    assert "没有可用输入" in ui.get("progress")[0].proto.text
    assert "当前素材已覆盖" not in ui.get("progress")[0].proto.text
    assert not ui.warning  # The run header supplies the actionable warning once.


def test_source_scope_keeps_million_capacity_without_a_fixed_candidate_mode():
    ui = AppTest.from_string(SCRIPT).run()
    ui.number_input(key="workflow-max-units:fixture").set_value(800000).run()
    assert not ui.exception
    assert ui.number_input(key="workflow-max-units:fixture").value == 800000
    assert not any(item.key == "workflow-production-enabled:fixture" for item in ui.toggle)


def test_million_default_applies_to_all_targets_until_explicitly_overridden(tmp_path):
    ui = AppTest.from_function(production_screen, args=(str(tmp_path),)).run()
    ui.number_input(key="workflow-count:fixture").set_value(1000000).run()
    assert not ui.exception
    assert ui.session_state["fixture-production"]["goals"] == {"sft": 1000000, "dpo": 1000000}
    assert ui.session_state["fixture-candidates"] <= 100000
    ui.number_input(key="production-goal-editor:fixture:sft").set_value(400000).run()
    ui.number_input(key="workflow-count:fixture").set_value(700000).run()
    assert ui.session_state["fixture-production"]["goals"] == {"sft": 400000, "dpo": 700000}


def test_quantity_overrides_and_soft_stops_survive_a_fresh_session_without_local_budget(tmp_path):
    ui = AppTest.from_function(production_screen, args=(str(tmp_path),)).run()
    ui.number_input(key="workflow-count:fixture").set_value(1000000).run()
    ui.number_input(key="production-goal-editor:fixture:sft").set_value(300000).run()
    expected = ui.session_state["fixture-production"]
    fresh = AppTest.from_function(production_screen, args=(str(tmp_path),)).run()
    assert not fresh.exception
    assert fresh.number_input(key="workflow-count:fixture").value == 1000000
    assert not any(widget.key == "workflow-production-budget:fixture" for widget in fresh.number_input)
    assert fresh.session_state["fixture-production"]["budget_usd"] == 0
    assert fresh.session_state["fixture-production"] == expected
    assert fresh.session_state["fixture-production"]["quality_stop_version"] == 1
    assert not any(item.key == "workflow-production-enabled:fixture" for item in fresh.toggle)
    assert any("数量只作上限" in item.value for item in fresh.caption)


def test_existing_single_target_override_stays_visible_when_other_targets_removed(tmp_path):
    ui = AppTest.from_function(production_screen, args=(str(tmp_path),)).run()
    ui.number_input(key="production-goal-editor:fixture:sft").set_value(500).run()
    ui.multiselect(key="fixture-targets").set_value(["sft"]).run()
    assert not ui.exception
    assert ui.session_state["fixture-production"]["goals"] == {"sft": 500}
    assert any(item.key == "production-goal-editor:fixture:sft" for item in ui.number_input)


def test_saved_individual_limit_is_explicit_before_starting_a_small_task(tmp_path):
    creation_draft_application(tmp_path).replace({"workflow-count:fixture": 2,
        "workflow-production-goals:fixture": {"sft": 1000}})
    ui = AppTest.from_function(production_screen, args=(str(tmp_path),)).run()
    assert not ui.exception
    assert ui.session_state["fixture-production"]["goals"]["sft"] == 1000
    assert any("已启用单独上限" in item.value for item in ui.info)
    override = next(item for item in ui.expander if item.label == "分别设置各类上限")
    assert override.proto.expanded
    ui.button(key="production-goals-reset:fixture").click().run()
    assert not ui.exception
    assert ui.session_state["fixture-production"]["goals"] == {"sft": 2, "dpo": 2}
    assert not any("已启用单独上限" in item.value for item in ui.info)


def test_legacy_copied_candidate_draft_creates_a_quality_stopping_new_run(tmp_path):
    from lib.presentation.streamlit.workflow_reuse import recipe_to_draft

    values = recipe_to_draft({"sources": [], "targets": ["sft"], "sample_count": 50000},
                             "Legacy candidate task", "fixture", [])["values"]
    creation_draft_application(tmp_path).replace(values)
    ui = AppTest.from_function(production_screen, args=(str(tmp_path),)).run()
    assert not ui.exception
    assert not any(item.key == "workflow-production-enabled:fixture" for item in ui.toggle)
    assert ui.session_state["fixture-production"]["version"] == 2
    assert ui.session_state["fixture-production"]["quality_stop_version"] == 1
    assert ui.session_state["fixture-production"]["quantity_policy"] == "quality_first"
    assert ui.number_input(key="workflow-count:fixture").value == 50000


def test_copied_production_goals_ignore_legacy_budget_without_rewriting_the_draft(tmp_path):
    from lib.presentation.streamlit.workflow_reuse import recipe_to_draft

    values = recipe_to_draft({"sources": [], "targets": ["sft", "dpo"], "sample_count": 10000,
                              "production": {"goals": {"sft": 1000000, "dpo": 300000}, "budget_usd": 2500}},
                             "Delivery task", "fixture", [])["values"]
    creation_draft_application(tmp_path).replace(values)
    ui = AppTest.from_function(production_screen, args=(str(tmp_path),)).run()
    assert not ui.exception
    assert ui.session_state["fixture-production"]["goals"] == {"sft": 1000000, "dpo": 300000}
    assert ui.session_state["fixture-production"]["budget_usd"] == 0
    assert creation_draft_application(tmp_path).load()["workflow-production-budget:fixture"] == 2500


def coverage_screen():
    from lib.presentation.streamlit.workflow_production_settings import review_coverage_hint
    review_coverage_hint({"goals": {"sft": 10000, "dpo": 5000}, "round_size": 10000},
                         {"enabled": True, "mode": "sample", "sample_percent": 10,
                          "max_samples_per_target": 100})


def test_package_sampling_hint_uses_per_target_sampling_cap():
    ui = AppTest.from_function(coverage_screen).run()
    assert not ui.exception
    assert any("100 / 10,000" in item.value and "每轮每类" in item.value for item in ui.caption)


def test_old_fixed_candidate_draft_preserves_count_as_a_soft_upper_limit(tmp_path):
    creation_draft_application(tmp_path).replace({"workflow-production-enabled:fixture": False,
                                                 "workflow-count:fixture": 1000000})
    ui = AppTest.from_function(production_screen, args=(str(tmp_path),)).run()
    assert not ui.exception
    assert ui.number_input(key="workflow-count:fixture").value == 1000000
    assert ui.session_state["fixture-production"]["quality_stop_version"] == 1
    assert creation_draft_application(tmp_path).load()["workflow-production-enabled:fixture"] is True


def test_reset_per_class_goals_restores_common_quantity_and_persists_it(tmp_path):
    ui = AppTest.from_function(production_screen, args=(str(tmp_path),)).run()
    ui.number_input(key="production-goal-editor:fixture:sft").set_value(500).run()
    ui.number_input(key="workflow-count:fixture").set_value(10000).run()
    ui.button(key="production-goals-reset:fixture").click().run()
    assert not ui.exception
    assert ui.session_state["fixture-production"]["goals"] == {"sft": 10000, "dpo": 10000}
    fresh = AppTest.from_function(production_screen, args=(str(tmp_path),)).run()
    assert not fresh.exception
    assert fresh.session_state["fixture-production"]["goals"] == {"sft": 10000, "dpo": 10000}


def test_stop_limits_follow_shared_goal_and_custom_limits_survive_reuse(tmp_path):
    ui = AppTest.from_function(production_screen, args=(str(tmp_path),)).run()
    ui.number_input(key="workflow-count:fixture").set_value(1000000).run()
    assert ui.session_state["fixture-production"]["max_attempts"] == 3000000
    ui.number_input(key="production-limit-editor:fixture:max_attempts").set_value(1500000).run()
    ui.number_input(key="production-limit-editor:fixture:min_acceptance_rate").set_value(5.0).run()
    from lib.presentation.streamlit.workflow_reuse import recipe_to_draft
    copied = recipe_to_draft({"sources": [], "targets": ["sft", "dpo"],
                              "production": ui.session_state["fixture-production"]},
                             "Configured refill", "fixture", [])["values"]
    creation_draft_application(tmp_path).replace(copied)
    fresh = AppTest.from_function(production_screen, args=(str(tmp_path),)).run()
    assert not fresh.exception
    assert fresh.session_state["fixture-production"]["max_attempts"] == 1500000
    assert fresh.session_state["fixture-production"]["min_acceptance_rate"] == .05
    fresh.button(key="production-limits-reset:fixture").click().run()
    assert fresh.session_state["fixture-production"]["max_attempts"] == 3000000
    assert fresh.session_state["fixture-production"]["min_acceptance_rate"] == .2


def test_scope_policy_survives_restart_and_copy(tmp_path):
    ui = AppTest.from_function(production_screen, args=(str(tmp_path),)).run()
    ui.selectbox(key="workflow-production-policy:fixture").set_value("bounded_replenishment").run()
    config = ui.session_state["fixture-production"]
    assert config["version"] == 2 and config["quantity_policy"] == "bounded_replenishment"
    from lib.presentation.streamlit.workflow_reuse import recipe_to_draft
    copied = recipe_to_draft({"sources": [], "targets": ["sft", "dpo"], "production": config},
                             "Scenario expansion", "fixture", [])["values"]
    creation_draft_application(tmp_path).replace(copied)
    fresh = AppTest.from_function(production_screen, args=(str(tmp_path),)).run()
    assert not fresh.exception
    assert fresh.selectbox(key="workflow-production-policy:fixture").value == "bounded_replenishment"
    assert fresh.session_state["fixture-production"] == config


def test_completed_below_expectation_is_informational_not_a_warning():
    def screen():
        from lib.presentation.streamlit.workflow_production_settings import render_delivery_progress
        render_delivery_progress({"status": "completed", "production": {
            "version": 2, "stop_reason": "source_coverage_complete", "goals": {
                "sft": {"goal": 1000, "eligible": 20, "stop_reason": "source_coverage_complete"}}}})
    ui = AppTest.from_function(screen).run()
    assert not ui.exception and not ui.warning
    assert "20 / 1,000" in ui.get("progress")[0].proto.text
    assert any("实际产出 / 数量上限" in item.value for item in ui.markdown)
    assert any("当前素材已覆盖" in item.value for item in ui.caption)


def test_soft_limit_and_stop_controls_translate_to_english(tmp_path):
    import re
    ui = AppTest.from_function(production_screen, args=(str(tmp_path), True)).run()
    assert not ui.exception
    assert ui.number_input(key='workflow-count:fixture').label == 'Sample limit'
    assert ui.session_state['fixture-production']['quality_stop_version'] == 1
    for item in (*ui.number_input, *ui.caption, *ui.expander, *ui.selectbox):
        text = item.label if hasattr(item, 'label') else item.value
        assert not re.search(r'[\u4e00-\u9fff]', text), text


def vision_workbench_screen(output, confirmed, with_services=False):
    from pathlib import Path
    from unittest.mock import patch
    import streamlit as st
    from lib.bootstrap.creation_drafts import creation_draft_application
    from lib.application.workflow_node_models_service import WorkflowNodeModelsApplication
    from lib.presentation.streamlit import workflow_page

    class Sources:
        def default_sft_output_style(self): return "separated"
        def source_files(self, *args, **kwargs): return [{"path": str(Path(output) / "fixture.png"), "label": "Saved image"}]
        def task_runs(self): return []
        def agent_replay_capabilities(self): return {}
        def web_research_capabilities(self): return {"brave_configured": False}

    class Inventory:
        def list_backends(self):
            return {"backends": [{"name": "local", "models": ["writer", "judge"],
                                  "model_capabilities": {"writer": {"vision": confirmed}}}],
                    "roles": {}}

    class Services:
        def list_backends(self): return {"budget": {}}

    st.session_state["ws"] = "fixture"
    with patch.object(workflow_page, "render_canvas", lambda *args, **kwargs: None):
        workflow_page.render_workbench(Sources(), lambda args: None,
                                       WorkflowNodeModelsApplication(Inventory()),
                                       draft_application=creation_draft_application(Path(output)),
                                       backend_application=Services() if with_services else None)


def vision_draft(output=None):
    import base64
    from pathlib import Path
    source = "fixture.png"
    if output is not None:
        path = Path(output) / source
        path.write_bytes(base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="))
        source = str(path)
    binding = {"backend": "local", "model": "writer", "context_window_tokens": 131072,
               "max_output_tokens": 32768}
    return {"workflow-preset:fixture": "自动推荐", "workflow-targets:fixture:自动推荐": ["sft"],
            "workflow-director-enabled:fixture": False,
            "workflow-source-mode:fixture": "文档资料", "workflow-sources:fixture:文档资料": [source],
            "workflow-cpt-processing-mode:fixture": "native",
            "workflow-document-parse-mode:fixture": "vision", "workflow-node-bindings:fixture": {
                "ingest": {"vision": binding},
                "director": {"generation": binding, "question": binding},
                "review": {"generation": binding},
                "sft": {"generation": binding, "jev": {**binding, "model": "judge"}}}}


def test_fresh_workbench_restores_vision_binding_before_start_validation(tmp_path):
    creation_draft_application(tmp_path).replace(vision_draft(tmp_path))
    ui = AppTest.from_function(vision_workbench_screen, args=(str(tmp_path), True)).run()
    assert not ui.exception
    assert ui.session_state["workflow-setup-node:fixture"] == "sft"
    assert ui.session_state["workflow-director-enabled:fixture"] is True
    assert not ui.button(key="workflow-create:fixture").disabled


def test_restored_vision_reference_still_requires_current_model_capability(tmp_path):
    creation_draft_application(tmp_path).replace(vision_draft(tmp_path))
    ui = AppTest.from_function(vision_workbench_screen, args=(str(tmp_path), False)).run()
    assert not ui.exception
    assert ui.button(key="workflow-create:fixture").disabled


def test_saved_candidate_mode_does_not_activate_stale_production_budget_on_first_render(tmp_path):
    creation_draft_application(tmp_path).replace({**vision_draft(tmp_path),
                                                 "workflow-production-enabled:fixture": False,
                                                 "workflow-production-budget:fixture": 1250.5})
    ui = AppTest.from_function(vision_workbench_screen, args=(str(tmp_path), True, True)).run()
    assert not ui.exception
    assert not any(item.key == "workflow-production-enabled:fixture" for item in ui.toggle)
    assert ui.session_state["workflow-production-enabled:fixture"] is True
    assert not ui.button(key="workflow-create:fixture").disabled
