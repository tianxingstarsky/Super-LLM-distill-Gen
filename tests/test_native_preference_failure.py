"""An authenticated native replacement must still win a blind preference comparison."""
from copy import deepcopy
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from lib.bootstrap import review_evolution
from lib.contexts.review.application.review_candidate import ReviewCandidate
from lib.contexts.review.contracts import (
    advisory_release_valid, find_reviewed_native_failure, validate_reviewed_failure_pair,
)
from lib.contexts.review.domain.preference_comparison import comparison_labels
from lib.contexts.review.infrastructure.advisory_review import review_once
from lib.contexts.review.infrastructure.automatic_runtime import WorkflowReviewRepair
from lib.contexts.workflows.application.generate_directed_sft import GenerateDirectedSft
from lib.contexts.workflows.application.generate_preference import GeneratePreferencePair
from lib.contexts.workflows.application.optimize_native_sft import OptimizeNativeSft
from lib.contexts.workflows.contracts import validate_preference_design
from test_contrastive_preference import grade
from test_generation_node_use_cases import MemoryGenerationPort, directed_source, ANSWER, REASONING, TEXT
from test_native_sft_review_evolution_application import recipe


@pytest.fixture(scope="session", autouse=True)
def mock_llm_server():
    yield  # No provider or listener. Exercise the actual review adapter with a local tool turn.


def settings():
    return {**recipe(), "native_sft_observation_version": 1, "preference_design_version": 3,
        "preference_design": validate_preference_design({"reviewed_only": True}),
        "preference_source_review_version": 1,
        "node_prompt_templates": {"preference": {"workflow.preference_design_check": "Compare blindly."}},
        "preference_review_version": 1, "targets": ["sft", "dpo"], "sft_output_style": "drop"}


def revised_draft(monkeypatch, *, alter_observation=None, **grades):
    frozen = settings()
    author = MemoryGenerationPort([
        {"answer": "先检查线路，检查完再断电。", "reasoning": "  先找到问题再断电更方便。\n"},
        {"answer": ANSWER, "reasoning": REASONING}])
    author.styles["sft"] = {"preset": "default", "instruction": "说明实际判断。"}
    author.authorize_native_sft_optimization = Mock()
    first, = GenerateDirectedSft(author, frozen).execute(directed_source())
    raw = {"keep": False, "grounded": False, "reasoning_valid": False, "correctness": 1,
        "reasoning": 2, "grounding": 2, "instruction": 2, "safety": 2,
        "reason": "将断电放在检查之后，颠倒了必要的安全条件。",
        "task_notes": ["按原文核对断电和检查的顺序。"], "memory_status": "no_update", "memory_items": [],
        **grades}
    submit = Mock(return_value={"assistant": {"content": "", "tool_calls": [{"function": {
        "name": "submit_review_evolution", "arguments": json.dumps(raw)}}]}})
    monkeypatch.setattr(review_evolution, "review_evolution_tool_transport",
        lambda runtime: SimpleNamespace(prepared_tool_turn=submit))
    port = WorkflowReviewRepair()
    port.recipe, port.stage = frozen, "review"
    port.check_cancel = Mock()
    port.prompt_text = Mock(return_value="Review the first draft.")
    port.checkpoint = author.checkpoint
    port.evidence = Mock(return_value={"teacher_evidence": TEXT})
    port.payload = port._review_payload
    def observe(*args):
        observation = review_once(port, *args)
        if alter_observation:
            alter_observation(observation)
        return observation

    port.review_once = observe
    port.record_review_memory = Mock(return_value={"status": "no_update"})
    port.record_advisory_observation = Mock(return_value={"status": "recorded"})
    port.optimize_native_sft = OptimizeNativeSft(author, frozen, "native-run").execute
    row, = ReviewCandidate(port, frozen).execute({"target": "sft", "record": first})
    assert len(author.calls) == 2 and submit.call_count == 1
    assert row["reviewed_first_draft"]["payload"] == {"messages": first["messages"]}
    assert row["native_sft_review_evolution"]["action"] == "revised"
    assert row["semantic_status"] == "not_assessed"
    return row, port


@pytest.mark.parametrize("wins", [True, False])
def test_native_failure_preserves_both_responses_and_requires_a_real_comparison(monkeypatch, wins):
    revised, port = revised_draft(monkeypatch)
    if wins:
        # A mixed SFT + preference run can reuse the already requested review,
        # even when generation is allowed as a fallback.
        port.recipe["preference_design"].pop("reviewed_only")
    first = revised["reviewed_first_draft"]["record"]
    author = Mock()
    pair, = GeneratePreferencePair(author, port.recipe).execute(revised)
    assert not author.mock_calls
    assert pair["rejected"] == first["messages"][-1:] and pair["chosen"] == revised["messages"][-1:]
    assert pair["prompt"] == first["messages"][:-1] and pair["parent_id"] == first["id"]
    assert validate_reviewed_failure_pair(pair, recipe=port.recipe)
    assert pair["preference_negative_source"]["origin"] == "native_sft_review_evolution"
    assert "preference" not in pair and "judge" not in pair and "review_repair" not in pair
    labels = comparison_labels(pair["id"])
    port.ask = Mock(return_value={
        labels["chosen"]: grade(5 if wins else 1), labels["rejected"]: grade(1 if wins else 5),
        "preferred": labels["chosen" if wins else "rejected"], "contrast": None, "reason": "Check the order."})
    reviewed, = ReviewCandidate(port, port.recipe).execute({"target": "dpo", "record": pair})
    assert port.ask.call_count == 1
    submitted = port.ask.call_args.args[3]
    assert submitted["contrast_required"] is False
    assert submitted["candidate"] == {"prompt": pair["prompt"],
        labels["chosen"]: pair["chosen"], labels["rejected"]: pair["rejected"]}
    assert revised["reviewed_first_draft"]["observation"]["verdict"]["reason"] not in str(submitted)
    assert (reviewed["status"] == "eligible") is wins
    assert reviewed["preference_assessment"]["negative_source"] == "reviewed_failure"
    assert reviewed["chosen"] == pair["chosen"] and reviewed["rejected"] == pair["rejected"]
    assert advisory_release_valid(reviewed, port.payload("dpo", reviewed), port.recipe["review_repair"]) is wins
    reviewed["qa_contract"]["question"] = "What happens after the inspection?"
    assert not advisory_release_valid(reviewed, port.payload("dpo", reviewed), port.recipe["review_repair"])


@pytest.mark.parametrize("grade_changes", [
    {"correctness": 4}, {"reasoning": 4}, {"reasoning_valid": True},
    {"correctness": 5, "reasoning_valid": True, "reasoning": 5, "reason": "Insufficient source support."},
])
def test_grounding_or_one_failed_dimension_cannot_supply_a_negative(monkeypatch, grade_changes):
    revised, port = revised_draft(monkeypatch, **grade_changes)
    author = Mock()
    assert GeneratePreferencePair(author, port.recipe).execute(revised) == []
    assert not author.mock_calls


@pytest.mark.parametrize("alter", [
    lambda observation: observation.pop("checkpoint"),
    lambda observation: observation.pop("raw_response"),
    lambda observation: observation.update(review_status="pending_review"),
    lambda observation: observation["verdict"].update(reason="Changed after the tool turn."),
    lambda observation: observation["raw_response"].update(reasoning=5),
])
def test_incomplete_or_inconsistent_observation_is_skipped_even_in_a_sealed_archive(monkeypatch, alter):
    revised, port = revised_draft(monkeypatch, alter_observation=alter)
    assert find_reviewed_native_failure(revised, recipe=port.recipe) is None


def test_native_pair_requires_the_frozen_task_and_checked_tool_submission(monkeypatch):
    revised, port = revised_draft(monkeypatch)
    assert find_reviewed_native_failure(revised, recipe=port.recipe)
    assert find_reviewed_native_failure(revised, recipe=recipe()) is None
    for mutate in (
        lambda row: row.update(parent_id="other"), lambda row: row.update(status="quarantined"),
        lambda row: row["messages"][-1].update(content="untracked replacement"),
        lambda row: row["native_generation"].update(raw_reasoning_preserved=False),
        lambda row: row["source_context"].update(text="unrelated evidence"),
        lambda row: row["provided_source_context"].update(scope="other"),
        lambda row: row["reviewed_first_draft"]["record"]["messages"][-1].update(reasoning_content="short"),
        lambda row: row["native_sft_review_evolution"]["task_identity"].update(current="other"),
    ):
        changed = deepcopy(revised)
        mutate(changed)
        assert find_reviewed_native_failure(changed, recipe=port.recipe) is None
    pair, = GeneratePreferencePair(Mock(), port.recipe).execute(revised)
    for field in ("prompt", "chosen", "rejected"):
        changed = deepcopy(pair)
        changed[field][-1]["content"] += "additional text"
        with pytest.raises(ValueError, match="reviewed_failure_body_or_task_changed"):
            validate_reviewed_failure_pair(changed)
    del pair["preference_negative_source"]
    port.review_once = Mock()
    reviewed, = ReviewCandidate(port, port.recipe).execute({"target": "dpo", "record": pair})
    assert reviewed["reason"] == "reviewed_failure_required" and reviewed["status"] == "quarantined"
    port.review_once.assert_not_called()
