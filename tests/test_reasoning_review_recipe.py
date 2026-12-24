"""New runs freeze full-turn review and reasoning-preserving correction."""
from unittest.mock import Mock

import pytest

from lib.application.workflow_service import WorkflowApplication
from lib.infrastructure import training_workflow as engine
from lib.prompts import get, render


def test_new_recipe_freezes_reasoning_review_contracts(tmp_path):
    run_id = engine.create_run(tmp_path, brief="解释设备检查的先决条件。", targets=["sft"],
                               reasoning_required=True, review_repair={"mode": "auto"}, preference_design={})
    recipe = engine.read_json(engine.run_path(tmp_path, run_id) / "recipe.json")
    assert recipe["review_context_protocol_version"] == 2
    assert recipe["turn_review_protocol_version"] == 1
    assert recipe["claim_review_protocol_version"] == 2
    assert recipe["reasoning_revision_protocol_version"] == 1
    assert recipe["multiturn_terminal_review_version"] == 1
    assert recipe["training_surface_protocol_version"] == 2
    assert recipe["reasoning_required"] is True
    assert recipe["claim_review_format_feedback_version"] == 2
    assert recipe["claim_refutation_release_version"] == 1
    assert recipe["claim_review_quote_matching_version"] == 1
    assert recipe["claim_reference_policy_version"] == 1
    assert recipe["claim_review_experience_scope_version"] == 1
    assert recipe["claim_review_anchor_protocol_version"] == 1
    assert recipe["claim_review_adversarial_protocol_version"] == 1
    assert recipe["claim_review_wire_schema_version"] == 1
    assert recipe["claim_review_focus_version"] == 1
    assert recipe["reasoning_depth_contract_version"] == 1
    assert recipe["review_advisory_policy_version"] == recipe["claim_review_schedule_version"] == 1
    registry_score = get("workflow.review_score")
    assert recipe["prompts"]["workflow.review_score"] == {
        "version": registry_score.version, "sha256": engine.digest(registry_score.template)}
    assert recipe["node_prompt_templates"]["review"]["workflow.review_score"] == render(
        get("workflow.review_score", "1.28.0"))
    assert recipe["claim_review_transport_version"] == 1
    assert recipe["prompts"]["workflow.review_reference"]["version"] == "2.2.0"
    assert "workflow.review_reference" in recipe["node_prompt_templates"]["review"]
    assert recipe["prompts"]["workflow.review_repair"]["version"] == "1.16.0"
    assert recipe["claim_repair_feedback_version"] == 1
    assert recipe["training_format_lineage_version"] == 1
    assert recipe["authored_reasoning_warmup_version"] == 1
    assert recipe["reasoning_distillation_audit_version"] == 1


@pytest.mark.parametrize("value", [1, "yes", None, []])
def test_invalid_reasoning_requirement_never_reaches_storage(value):
    driver = Mock()
    with pytest.raises(ValueError, match="invalid_reasoning_required"):
        WorkflowApplication(driver).create_run(targets=["sft"], reasoning_required=value)
    driver.create.assert_not_called()


def test_application_forwards_reasoning_requirement_without_rewriting_it():
    driver = Mock()
    WorkflowApplication(driver).create_run(targets=["sft"], reasoning_required=True)
    assert driver.create.call_args.kwargs["reasoning_required"] is True
