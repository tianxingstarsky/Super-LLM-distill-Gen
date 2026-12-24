"""Replay the specific review contract a historical workflow recorded.

These fixtures exercise request reuse, provenance retirement and v1 projection.
New protocol behavior is covered independently with exact per-turn receipts.
"""
from functools import wraps

import pytest

from lib.infrastructure import training_workflow as engine
from lib.io_utils import atomic_json
from lib.prompts import get, render


def _save_snapshot(path, recipe):
    atomic_json(path / "recipe.json", recipe)
    state = engine.read_json(path / "state.json")
    state["recipe_hash"] = engine.digest(recipe)
    atomic_json(path / "state.json", state)


def freeze_aggregate_review(output, run_id, *, turn_review=True, dedicated_context=True):
    """Bind the aggregate factual grade and its separate learner-context request."""
    path = engine.run_path(output, run_id)
    recipe = engine.read_json(path / "recipe.json")
    for name in tuple(recipe):
        if name.startswith("claim_review_") or name in {
                "claim_refutation_release_version", "claim_reference_policy_version",
                "review_advisory_policy_version", "multiturn_advisory_review_version"}:
            recipe.pop(name)
    templates = recipe["node_prompt_templates"]["review"]
    if not turn_review:
        recipe.pop("turn_review_protocol_version", None)
    if not dedicated_context:
        recipe.pop("learner_context_review_version", None)
        recipe.pop("learner_context_retry_version", None)
        templates.pop("workflow.learner_context_check", None)
    prompt = get("workflow.review_score", version="1.11.0")
    recipe["prompts"][prompt.id] = {"version": prompt.version, "sha256": engine.digest(prompt.template)}
    templates.pop("workflow.review_reference", None)
    templates[prompt.id] = render(prompt)
    _save_snapshot(path, recipe)


def freeze_claim_workflow(output, run_id, *, protocol, joint_author=True):
    """Bind pre-consolidation routing, prompts and the recipe hash as one snapshot."""
    path = engine.run_path(output, run_id)
    recipe = engine.read_json(path / "recipe.json")
    recipe.pop("claim_review_schedule_version", None)
    recipe.pop("review_advisory_policy_version", None)
    # The fixtures supply an existing question and candidate, before directed SFT.
    if joint_author:
        recipe["qa_director"] = engine.validate_qa_director(None)
        recipe.pop("qa_learning_goal_mix_seed", None)
        recipe.pop("reading_excerpt_policy_version", None)
    score, reference = {
        "field": ("1.12.0", None),
        "blind": ("1.16.0", "1.0.1"),
        "anchored": ("1.17.0", "1.0.1"),
        "adversarial": ("1.18.0", "2.0.1"),
        "conditions": ("1.22.0", "2.2.0"),
    }[protocol]
    templates = recipe["node_prompt_templates"]["review"]
    if protocol == "field":
        recipe["claim_review_protocol_version"] = 1
        for name in ("claim_review_quote_matching_version", "claim_reference_policy_version",
                     "claim_review_experience_scope_version"):
            recipe.pop(name, None)
        templates.pop("workflow.review_reference", None)
    if protocol in ("field", "blind"):
        recipe.pop("claim_review_anchor_protocol_version", None)
    if protocol in ("field", "blind", "anchored"):
        recipe.pop("claim_review_adversarial_protocol_version", None)
    if protocol != "conditions":
        recipe.pop("claim_review_condition_contract_version", None)
    for prompt_id, version in (("workflow.review_score", score), ("workflow.review_reference", reference)):
        if not version:
            continue
        spec = get(prompt_id, version)
        # A user override is independent of the catalog version stored in the recipe.
        if prompt_id not in recipe.get("node_prompts", {}).get("review", {}):
            templates[prompt_id] = render(spec)
        recipe["prompts"][prompt_id] = {"version": version, "sha256": engine.digest(spec.template)}
    _save_snapshot(path, recipe)


@pytest.fixture(autouse=True)
def legacy_review_runs(monkeypatch):
    _install_legacy_runs(monkeypatch, joint_author=False)


@pytest.fixture(autouse=True)
def legacy_scored_runs(monkeypatch):
    """Replay the scored repair engine with its original joint author and pair labels."""
    _install_legacy_runs(monkeypatch, joint_author=True)


def _install_legacy_runs(monkeypatch, *, joint_author):
    create = engine.create_run

    @wraps(create)
    def historical(output, *args, **kwargs):
        run_id = create(output, *args, **kwargs)
        path = engine.run_path(output, run_id)
        recipe = engine.read_json(path / "recipe.json")
        if joint_author:
            # The tests bind Workflow.sft and expect a scored repair, not
            # current director calls, advisory release or A/B comparison.
            if not kwargs.get("qa_director") and recipe.get("qa_director", {}).get("enabled"):
                recipe["qa_director"] = engine.validate_qa_director(None)
                recipe.pop("qa_learning_goal_mix_seed", None)
                recipe.pop("reading_excerpt_policy_version", None)
            if recipe.get("preference_design_prompt_version") == 1:
                recipe["node_prompt_templates"]["preference"].pop("workflow.preference_design_check")
            for field in ("review_advisory_policy_version", "preference_review_version",
                          "preference_review_transport_version", "preference_review_examples",
                          "preference_design_version", "preference_design_prompt_version", "preference_design",
                          "preference_source_review_version"):
                recipe.pop(field, None)
        recipe.update(review_context_protocol_version=1, training_surface_protocol_version=1)
        for field in ("turn_review_protocol_version", "reasoning_revision_protocol_version", "reasoning_required",
                      "claim_review_protocol_version", "claim_review_adversarial_protocol_version",
                      "claim_review_condition_contract_version"):
            recipe.pop(field, None)
        for prompt_id, version in (("workflow.review_score", "1.6.0"), ("workflow.review_repair", "1.7.0")):
            spec = get(prompt_id, version)
            recipe["prompts"][prompt_id] = {"version": version, "sha256": engine.digest(spec.template)}
            for templates in recipe.get("node_prompt_templates", {}).values():
                if prompt_id in templates:
                    templates[prompt_id] = render(spec)
        recipe.get("node_prompt_templates", {}).get("review", {}).pop("workflow.review_reference", None)
        _save_snapshot(path, recipe)
        return run_id

    monkeypatch.setattr(engine, "create_run", historical)
