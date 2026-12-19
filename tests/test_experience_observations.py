"""Real observation storage, batch ownership and proposal reuse without model APIs."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from lib.contexts.workflows.application.experience_evolution import EvolveExperience
from lib.contexts.workflows.domain.experience_evolution import digest
from lib.contexts.workflows.infrastructure.experience_evolution import ExperienceEvolutionRepository
from lib.contexts.workflows.infrastructure.experience_evolution_model import ExperienceEvolutionModelPort
from lib.contexts.workflows.infrastructure.google_reasoning_bank import GoogleReasoningBank, recorded_episode
from lib.contexts.review.infrastructure.experience_observations import record_advisory_review_observation
from lib.io_utils import atomic_json
from test_guided_review import grade, setup_guided


class ProposalPort(ExperienceEvolutionModelPort):
    calls = 0

    def propose(self, payload):
        self.calls += 1
        self.last_payload = deepcopy(payload)
        return {"summary": "Retain confirmed constraints; investigate uncertain outcomes.", "rules": []}


def application(tmp_path):
    repository = ExperienceEvolutionRepository(tmp_path)
    port = ProposalPort(repository, tmp_path)
    return EvolveExperience(port), port


def episode(identifier="one", reasoning=True):
    assistant = {"role": "assistant", "content": "A conditional answer."}
    if reasoning:
        assistant["reasoning_content"] = "I need to check this condition, not infer the missing premise."
    return {"id": identifier, "messages": [{"role": "user", "content": "Does it apply here?"}, assistant],
        "review": {"reason": "The required premise was not supplied.", "keep": False}}


def test_recording_is_idempotent_and_claims_are_disjoint(tmp_path):
    app, port = application(tmp_path)
    first = app.record_observation("reasoning", episode(), run_id="a" * 32, outcome="unknown")
    assert app.record_observation("reasoning", episode(), run_id="a" * 32, outcome="unknown")["recorded"] is False
    changed = app.record_observation("reasoning", episode(), run_id="a" * 32,
                                     outcome="failure", evidence_status="human_confirmed")
    assert first["id"] != changed["id"]
    batch = app.claim_observation_batch("reasoning", max_records=1)
    other = app.claim_observation_batch("reasoning", max_records=1)
    assert batch["records"][0]["id"] != other["records"][0]["id"]
    assert batch["records"][0]["observed_outcome"] == "unknown"
    assert port.calls == 0
    app.release_observation_batch(other["id"])
    assert app.claim_observation_batch("reasoning")["records"][0]["id"] == changed["id"]


def test_explicit_batch_proposal_reuses_saved_edition_without_another_call(tmp_path):
    app, port = application(tmp_path)
    app.record_observation("reasoning", episode(), run_id="a" * 32, outcome="advisory_release", evidence_status="model_assessed")
    app.record_observation("reasoning", episode("two"), run_id="a" * 32, outcome="unknown")
    batch = app.claim_observation_batch("reasoning")
    assert port.calls == 0
    edition = app.propose_observation_batch(batch["id"], "Check actual constraints.")
    assert port.calls == 1
    assert len(edition["episodes"]) == 2
    assert edition["quality"] == "model_proposed_not_verified"
    assert edition["status"] == "candidate"
    assert app.propose_observation_batch(batch["id"], "Check actual constraints.") == edition
    assert port.calls == 1
    assert app.get_observation_batch(batch["id"])["status"] == "proposed"
    assert app.claim_observation_batch("reasoning")["status"] == "empty"
    with pytest.raises(ValueError, match="request_changed"):
        app.propose_observation_batch(batch["id"], "Different instructions.")


def test_invalid_reading_review_is_unverified_and_learns_only_from_visible_excerpt(tmp_path):
    app, port = application(tmp_path)
    runtime = SimpleNamespace(recipe={"review_advisory_policy_version": 1, "reading_excerpt_policy_version": 1,
        "qa_director": {"enabled": True, "learning_goal": "document_reading"}},
        state={"id": "a" * 32, "recipe_hash": "f" * 64})
    row = {"id": "passage", "status": "eligible",
        "messages": [{"role": "user", "content": "Open Sunday. When does it close?"},
                     {"role": "assistant", "content": "The notice gives no closing time."}],
        "qa_contract": {"learning_goal": "document_reading", "qa_type": "grounded", "visible_context": "Open Sunday."},
        "source_context": {"text": "Open Sunday. Closing time 21:45."},
        "review_observation": {"status": "invalid", "error": "missing_judge_reason"},
        "review_repair": {"status": "released_advisory", "review_status": "invalid"}}
    receipt = record_advisory_review_observation(runtime, "multiturn", row, app)
    stored = app.get_observation(receipt["id"])
    assert stored["source_record"] == row and stored["evidence_status"] == "unverified"
    assert stored["episode"]["source_evidence"]["teacher_evidence"] == "Open Sunday."
    assert "21:45" not in str(stored["episode"]) and port.calls == 0


def test_review_projection_preserves_raw_record_and_never_fabricates_reasoning(tmp_path):
    app, port = application(tmp_path)
    row = {"id": "candidate", "status": "eligible", "messages": episode(reasoning=False)["messages"],
        "review_repair": {"status": "advisory", "verdict": {"keep": False, "reason": "The premise is not established."}},
        "claim_review": {"large_original_audit": "Complete original conclusions and quotations."}}
    runtime = SimpleNamespace(recipe={"review_advisory_policy_version": 1}, state={"id": "a" * 32, "recipe_hash": "f" * 64})
    receipt = record_advisory_review_observation(runtime, "sft", row, app)
    stored = app.get_observation(receipt["id"])
    assert stored["source_record"] == row
    assert stored["outcome"] == "advisory_release"
    assert stored["evidence_status"] == "model_assessed"
    assert "reasoning_content" not in stored["episode"]["conversation"]["messages"][-1]
    assert "reasoning" not in stored["episode"]["conversation"]
    assert port.calls == 0
    replay = {**deepcopy(row), "experience_observation": receipt}
    assert record_advisory_review_observation(runtime, "sft", replay, app)["recorded"] is False
    runtime.recipe = {}
    assert record_advisory_review_observation(runtime, "sft", row, app) is None


@pytest.fixture
def guided_feedback(setup_guided, tmp_path):
    from lib.bootstrap.google_reasoning_bank import google_reasoning_bank_application
    from lib.prompts.workflow_goal_review import REVIEW_GOAL_V1

    bank = google_reasoning_bank_application(root=tmp_path, user_key="fixture")
    runtime, first, grades, _ = setup_guided
    runtime.state = {"id": "a" * 32}
    runtime.recipe["review_repair"].update(paired_answers=True, goal_review=1)
    runtime.recipe["production_lead"] = {"goal": {"review": REVIEW_GOAL_V1}}
    runtime.recipe["guided_review"].update(version=2, delivery="仅核对实际交付", delivery_version="answer-delivery/3")
    runtime.record_advisory_observation = lambda target, row: record_advisory_review_observation(
        runtime, target, row, bank.experience)
    return bank, runtime, first, grades


def test_guided_learning_keeps_the_delivery_veto_with_its_own_draft(guided_feedback, tmp_path):
    from lib.bootstrap.google_reasoning_bank import google_reasoning_bank_application
    from lib.contexts.review.application.review_candidate import ReviewCandidate
    from lib.contexts.review.domain.goal_review import goal_example

    bank, runtime, first, grades = guided_feedback
    approve = {**goal_example(grade(True)), "action": "check"}
    defect = "正式答复漏了断电。"
    grades.extend([approve, {"checks": [{"turn": 1, "ok": False, "quote": "A1.1", "test": defect}],
        "anchor": "维护前必须断电", "guidance": "确保正式答复也包含前提。", "retain": ""},
        approve, {"checks": [{"turn": 1, "ok": True, "quote": "A1.1", "test": "先断电再检查。"}],
        "anchor": "", "guidance": "", "retain": ""}])
    row, = ReviewCandidate(runtime, runtime.recipe).execute({"target": "sft", "record": first})
    rejected, accepted = row["guided_review"]["attempts"]
    restored = google_reasoning_bank_application(root=tmp_path, user_key="fixture").experience
    stored = restored.get_observation(rejected["experience"]["id"])
    assert stored["source_record"]["delivery_observation"] == rejected["delivery"]
    assert "delivery_observation" not in row
    before, after = restored.claim_observation_batch("reasoning")["records"]
    assert after["id"] == accepted["experience"]["id"]
    assert bank.observed_outcome(stored) == "failure"
    projected = recorded_episode(before)
    assert projected["status"] == "fail" and defect in projected["feedback"]
    assert approve["reason"] not in projected["feedback"]
    assert recorded_episode(after)["status"] == "success"
    labelled = recorded_episode(before, "success")
    assert labelled["status"] == "success" and labelled["assessment_source"]["kind"] == "user_label"
    assert defect not in labelled["feedback"] and approve["reason"] not in labelled["feedback"]

    # Earlier observations saved the veto in review_status without its explanation.
    legacy = {key: value for key, value in before.items() if key != "delivery_observation"}
    assert bank.observed_outcome(legacy) == "failure"
    outcome = bank.learn("reasoning", legacy)
    assert outcome["reason"] == "verdict_without_evidence" and outcome["model_request_receipt"] == []


def test_cited_reading_answer_check_cannot_approve_the_reasoning_for_learning(guided_feedback):
    from lib.contexts.review.application.review_candidate import ReviewCandidate
    from lib.contexts.review.domain.goal_review import goal_example
    from test_generation_node_use_cases import ANSWER, TEXT

    bank, runtime, first, grades = guided_feedback
    runtime.recipe["reading_excerpt_policy_version"] = 1
    runtime.recipe["qa_director"]["learning_goal"] = "document_reading"
    runtime.recipe["production_lead"]["goal"]["reading_composition"] = {"version": 2, "review": "核对推导和答复。"}
    first["qa_contract"].update(learning_goal="document_reading", visible_context=TEXT)
    user = next(m for m in first["messages"] if m["role"] == "user")
    user["content"] = TEXT + "\n" + user["content"]
    # The answer was fixed, but the rationale still recommends the wrong order.
    first["messages"][-1]["content"] = ANSWER
    approve = {**goal_example(grade(True)), "action": "check"}
    grades.extend([approve, {"checks": [{"turn": 1, "ok": True, "quote": "A1.1", "test": "答复先断电。"}],
                              "anchor": "", "guidance": "", "retain": ""}])
    row, = ReviewCandidate(runtime, runtime.recipe).execute({"target": "sft", "record": first})
    assert row["status"] == "eligible"
    stored = bank.experience.get_observation(row["experience_observation"]["id"])
    assert bank.observed_outcome(stored) is None
    record, = bank.experience.claim_observation_batch("reasoning")["records"]
    assert record["review_observation"]["response_details"]["reading_review_version"] == 2
    delivery = record["delivery_observation"]
    assert delivery["passed"] and delivery["checkpoint"]["candidate_sha256"] != record["review"]["candidate_sha256"]
    with pytest.raises(ValueError, match="no_observed_outcome"):
        bank.learn("reasoning", record)
    assert bank.observed_outcome({k: v for k, v in record.items() if k != "delivery_observation"}) is None
    corrected = recorded_episode(record, "failure")
    assert corrected["status"] == "fail" and approve["reason"] not in corrected["feedback"]
    assert corrected["think_list"] == ["直接检查。"]
    assert recorded_episode(record, "success")["assessment_source"]["kind"] == "user_label"


@pytest.mark.parametrize(("action", "review_status"), [
    ("check", "delivery_unavailable"), ("check", "delivery_invalid"),
    ("release", "accepted"), ("release", "rejected"), ("hold", "rejected"),
])
def test_unresolved_guided_receipt_waits_for_explicit_feedback(action, review_status):
    prior = {"id": "draft", "conversation": {"messages": episode()["messages"]},
        "review_observation": {"status": "observed", "action": action,
                               "verdict": {"keep": action != "hold", "reason": "Lead opinion."}},
        "review": {"assessment": "guided_review", "review_status": review_status,
                   "status": "accepted" if review_status == "accepted" else "rejected"}}
    assert GoogleReasoningBank.observed_outcome(prior) is None
    with pytest.raises(ValueError, match="no_observed_outcome"):
        recorded_episode(prior)
    labelled = recorded_episode(prior, "failure")
    assert labelled["status"] == "fail" and "Lead opinion." not in labelled["feedback"]


def test_followup_is_observed_only_after_the_first_action(tmp_path):
    app, _ = application(tmp_path)
    row = {"id": "two-turns", "messages": [
        {"role": "user", "content": "Schedule Friday."},
        {"role": "assistant", "content": "Friday", "reasoning_content": "day"},
        {"role": "user", "content": "Make it Tuesday."},
        {"role": "assistant", "content": "Tuesday", "reasoning_content": "move"}],
        "review_repair": {"verdict": {"keep": True, "reason": "The day changed."}}}
    runtime = SimpleNamespace(recipe={"review_advisory_policy_version": 1, "dialogue_episode_projection_version": 1},
                              state={"id": "a" * 32})
    receipt = record_advisory_review_observation(runtime, "multiturn", row, app)
    projection = recorded_episode(app.get_observation(receipt["id"]))
    assert "Tuesday" not in projection["query"]
    assert "Make it Tuesday." in projection["action_list"][0]
    assert projection["think_list"] == ["day", "move"]


def test_preference_learning_tracks_design_not_the_quality_of_the_negative_answer(tmp_path):
    app, port = application(tmp_path)
    runtime = SimpleNamespace(recipe={"review_advisory_policy_version": 1, "preference_review_version": 1,
        "preference_design": {"mode": "associative_drift_short"}}, state={"id": "a" * 32})
    row = {"id": "pair", "status": "quarantined", "prompt": [{"role": "user", "content": "Can I change it?"}],
        "chosen": [{"role": "assistant", "content": "Yes"}],
        "rejected": [{"role": "assistant", "content": "Pick a seat", "reasoning_content": "I'll drift."}],
        "preference": {"chosen": {"keep": True}},
        "preference_assessment": {"preferred": "B", "comparison_reason": "Missed the question.",
            "design_issue": "preference_negative_rationale_meta",
            "contrast": {"reason": "Narrates the act of writing."}},
        "review_observation": {"status": "observed", "origin": "single_pass_preference",
            "verdict": {"keep": False, "reason": "Author commentary."}}, "review_repair": {"review_status": "rejected"}}
    receipt = record_advisory_review_observation(runtime, "dpo", row, app)
    stored = app.get_observation(receipt["id"])
    assert stored["scope"] == "preference"
    projection = recorded_episode(stored)
    assert projection["status"] == "fail" and projection["think_list"] == ["I'll drift."]
    assert "Yes" in projection["query"] and "Pick a seat" in projection["action_list"][0]
    assert "刻意构造" in projection["feedback"] and "Narrates the act of writing." in projection["feedback"]
    with pytest.raises(ValueError, match="no_observed_outcome"):
        recorded_episode(stored, "success")
    for patch in ({"preference_negative_source": {"kind": "reviewed_failure"}},
                  {"review_observation": {"status": "invalid"}},
                  {"preference_assessment": {"preferred": "uncertain"}},
                  {"preference": {"chosen": {"keep": False}}}):
        assert record_advisory_review_observation(runtime, "dpo", {**row, **patch}, app) is None
    assert port.calls == 0


def test_oversized_episode_is_preserved_not_silently_clipped_or_consumed(tmp_path):
    app, _ = application(tmp_path)
    record = app.record_observation("reasoning", episode(), run_id="a" * 32)
    result = app.claim_observation_batch("reasoning", max_chars=10)
    assert result["status"] == "needs_capacity"
    assert result["blocked_observation_id"] == record["id"]
    assert app.get_observation(record["id"])["collection_state"] == "pending"
    assert app.claim_observation_batch("reasoning")["records"][0]["messages"] == episode()["messages"]


def test_official_edition_completes_its_exact_observation_without_a_batch_id_in_edition(tmp_path):
    app, port = application(tmp_path)
    observation = app.record_observation("reasoning", episode(), run_id="a" * 32)
    batch = app.claim_observation_batch("reasoning", max_records=1)
    edition = app.propose("reasoning", "Check actual conditions.", batch["records"],
        source_receipt={"observation_sha256": digest(batch["records"][0])})
    assert "batch_id" not in edition["source_receipt"]
    app.complete_official_observation_batch(batch["id"], edition["id"])
    app.complete_official_observation_batch(batch["id"], edition["id"])
    stored = app.get_observation_batch(batch["id"])
    assert stored["status"] == "proposed" and stored["edition_id"] == edition["id"]
    assert app.get_observation(observation["id"])["collection_state"] == "proposed"
    assert app.claim_observation_batch("reasoning")["status"] == "empty"
    assert port.calls == 1


def no_update_outcome(batch, *, parent_id=None):
    return {"status": "no_update", "scope": batch["scope"], "parent_id": parent_id,
        "source_sha256": "b" * 64,
        "source_receipt": {"observation_sha256": digest(batch["records"][0])},
        "upstream_result": {"memory": {"memory_items": []}},
        "model_request_receipt": [{"request_id": "protocol-fixture", "response_details": {
            "usage": {"prompt_tokens": 10, "completion_tokens": 3}}}]}


def persist_no_update(repository, outcome):
    receipt = {**outcome, "result_sha256": digest(outcome)}
    atomic_json(repository.root / "official-editions" / (outcome["source_sha256"] + ".json"), receipt)
    return receipt


def test_official_no_update_consumes_once_and_preserves_parent_and_request_receipt(tmp_path):
    app, port = application(tmp_path)
    parent = app.save_version("reasoning", "Keep the original experience.")
    observation = app.record_observation("reasoning", episode(), run_id="a" * 32)
    batch = app.claim_observation_batch("reasoning", max_records=1)
    outcome = no_update_outcome(batch, parent_id=parent["id"])
    with pytest.raises(ValueError, match="official_receipt_changed"):
        app.complete_official_observation_batch(batch["id"], outcome)
    assert app.get_observation_batch(batch["id"])["status"] == "claimed"
    receipt = persist_no_update(port.repository, outcome)
    app.complete_official_observation_batch(batch["id"], outcome)
    app.complete_official_observation_batch(batch["id"], receipt)
    restored, _ = application(tmp_path)
    stored = restored.get_observation_batch(batch["id"])
    assert stored["status"] == "no_update" and "edition_id" not in stored
    assert stored["official_result_receipt"] == receipt
    assert restored.get_observation(observation["id"])["collection_state"] == "no_update"
    assert restored.claim_observation_batch("reasoning")["status"] == "empty"
    assert restored.get_version(parent["id"]) == parent
    assert [version["id"] for version in restored.list_versions("reasoning")] == [parent["id"]]
    assert port.calls == 0
    with pytest.raises(ValueError, match="not_releasable"):
        restored.release_observation_batch(batch["id"])


@pytest.mark.parametrize("mismatch", ["scope", "observation", "receipt"])
def test_official_no_update_rejects_other_source_or_changed_receipt(tmp_path, mismatch):
    app, port = application(tmp_path)
    observation = app.record_observation("reasoning", episode(), run_id="a" * 32)
    batch = app.claim_observation_batch("reasoning", max_records=1)
    outcome = no_update_outcome(batch)
    if mismatch == "scope":
        outcome["scope"] = "answer"
    elif mismatch == "observation":
        outcome["source_receipt"]["observation_sha256"] = "f" * 64
    persist_no_update(port.repository, outcome)
    if mismatch == "receipt":
        outcome["model_request_receipt"][0]["response_details"]["usage"]["completion_tokens"] += 1
    with pytest.raises(ValueError, match="official_(batch_mismatch|receipt_changed)"):
        app.complete_official_observation_batch(batch["id"], outcome)
    assert app.get_observation_batch(batch["id"])["status"] == "claimed"
    assert app.get_observation(observation["id"])["collection_state"] == "claimed"
    assert port.calls == 0
