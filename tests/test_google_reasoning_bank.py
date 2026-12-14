"""Exercise the actual pinned Google entrypoints; fixtures assert protocol only."""
from copy import deepcopy
import json
from types import SimpleNamespace

import pytest

from lib.bootstrap.google_reasoning_bank import google_reasoning_bank_application
from lib.bootstrap.reasoning_bank import reasoning_bank_application
from lib.contexts.workflows.api import learn_guided_experience
from lib.contexts.workflows.application.guided_experience import observed_attempt, observed_teacher_disclosure
from lib.contexts.workflows.application.guided_experience import adopt_final_teacher_edition
from lib.contexts.workflows.application.compose_guided_final_answer import compose_guided_final_answer
from lib.contexts.workflows.domain.experience_evolution import digest
from lib.contexts.workflows.domain.guided_final_experience import recorded_final_proposal
from lib.contexts.workflows.infrastructure.google_reasoning_bank import recorded_episode


def test_guided_learning_observes_only_feedback_available_at_selected_attempt():
    attempts = [
        {"check": {"answer_matches": False}, "coach": {"diagnosis": "Check the bound"}},
        {"check": {"answer_matches": True, "format_ok": True}, "coach": {"verdict": "supported"}},
    ]
    trace = [{"role": role, "content": text} for role, text in [
        ("user", "Count the possibilities"), ("assistant", "Six possibilities"),
        ("tool", "Retain the cases at the boundary"), ("assistant", "Seven possibilities")]]
    case = {"id": "count", "gold": {"kind": "number", "value": "7"}, "attempts": attempts,
            "public_dialogue": trace, "binding": "frozen"}
    before = recorded_episode(observed_attempt(case, 1))
    after = recorded_episode(observed_attempt(case, 2))
    assert before["status"] == "fail" and after["status"] == "success"
    assert "boundary" not in before["query"] + str(before["action_list"])
    assert "boundary" not in after["query"]
    assert json.loads(after["action_list"][0])["following_recorded_observations"] == [trace[2]]
    with pytest.raises(ValueError, match="reference"):
        learn_guided_experience(None, {**case, "gold": None}, 1, "boundary checks")
    attempts[1].update(student_request_messages=[trace[0], trace[2]], student=trace[3])
    reset = recorded_episode(observed_attempt(case, 2))
    assert "boundary" in reset["query"] and len(reset["action_list"]) == 1
    assert "Six possibilities" not in str(reset)
    attempts[1]["solving_role"] = "strong_continuation"
    with pytest.raises(ValueError, match="original student"):
        learn_guided_experience(None, case, 2, "boundary checks", role="student")


def test_teacher_withheld_hint_feedback_is_about_the_draft():
    case = {"id": "history", "question": "Which facts support the conclusion?", "attempts": [
        {"disclosure_work": [{"draft": {"bridge": "You identified every fact.", "hint": "Look for a rule."},
                              "assessment": {"decision": "withhold", "reason": "Unjustified praise."}}]}]}
    episode = recorded_episode(observed_teacher_disclosure(case, 1, 0))
    assert episode["assessment_source"] == {"kind": "reviewed_teacher_disclosure", "independently_verified": False}
    assert episode["status"] == "fail"
    assert json.loads(episode["action_list"][0])["assistant_action"]["content"] == "You identified every fact.\nLook for a rule."
    assert "Unjustified praise" in episode["feedback"]
    selected = case["attempts"][0]["disclosure_work"][0]
    selected.update(draft={"decision": "select:dependency", "reason": "Check the direction"},
                    verified_operation={"id": "dependency", "operation": "What follows if the left item is chosen?"})
    episode = recorded_episode(observed_teacher_disclosure(case, 1, 0))
    assert json.loads(episode["action_list"][0])["assistant_action"]["content"] == selected["verified_operation"]["operation"]


def test_final_teacher_observation_requires_bound_actual_answer_and_separate_adoption():
    from lib.contexts.workflows.domain.guided_final_experience import final_delivery_observation
    question = "What is twice three? Explain."
    def packet(value):
        return {"messages": [{"role":"system","content":"Write the teacher's formal answer."},
                             {"role":"user", "content":question}, {"role":"tool","content":json.dumps({
            "source":"workflow_verified_task_evidence", "independent_reference_key":{"kind":"number","value":value}})}]}
    request = packet("6")
    answer = {"decision":"deliver", "reason":"", "explanation":"Doubling three adds three to itself.",
              "conclusion":"5", "evidence_ids":["s1"]}
    response = {"content":json.dumps(answer), "reasoning_content":"Original teacher calculation.", "finish_reason":"stop"}
    case = {"id":"twice", "question":question, "gold":{"kind":"number", "value":"6"}, "binding":"frozen",
            "attempts":[{"attempt":1, "teacher_final_answer":{"response":response, "public_answer":""}}]}
    receipt = {"identity":digest({"binding":"frozen","id":"twice","payload":request}), "role":"teacher_final_answer",
               "request":request, "status":"complete", "attempt":1, "response":response}
    visible, _, binding = recorded_final_proposal(case, 1, receipt)
    check = {**binding, "kind":"wrong_final_value"}
    observed = final_delivery_observation(case, 1, receipt, check)
    episode = recorded_episode(observed)
    assert episode["status"] == "fail" and json.loads(episode["action_list"][0])["assistant_action"]["content"] == visible
    assert episode["assessment_source"] == {"kind":"reviewed_teacher_final_answer", "independently_verified":True}
    with pytest.raises(ValueError, match="exact case"):
        final_delivery_observation(case, 1, receipt, {**check, "public_answer_sha256":"wrong"})
    case["gold"]["value"] = "5"
    with pytest.raises(ValueError, match="must agree"):
        final_delivery_observation(case, 1, receipt, check)
    request = packet("5")
    receipt = {**receipt, "request":request, "identity":digest({"binding":"frozen","id":"twice","payload":request})}
    _, _, binding = recorded_final_proposal(case, 1, receipt)
    check = {**binding,"kind":"wrong_final_value"}
    with pytest.raises(ValueError, match="could not be reproduced"):
        final_delivery_observation(case, 1, receipt, check)
    manual = {**binding,"kind":"human","quote":"Doubling three","outcome":"failure",
              "reason":"The explanation and conclusion disagree."}
    marked = recorded_episode(final_delivery_observation(case, 1, receipt, manual))
    assert marked["status"] == "fail" and not marked["assessment_source"]["independently_verified"]
    rule = "Check what the last operation actually yields."
    edition = {"id":"a"*32,"scope":"reasoning","sha256":"b"*64,"text":rule,"episodes":[marked],"parent_id":None}
    bank = SimpleNamespace(learn=lambda *a, **k: {**edition,"status":"candidate","model_request_receipt":[]})
    candidate = learn_guided_experience(bank, case, 1, role="final_answer_teacher", teacher_receipt=receipt, assessment=manual)
    assert "final_answer_teacher" not in candidate
    selected = adopt_final_teacher_edition(SimpleNamespace(get_version=lambda i: edition),edition["id"])
    calls = []
    def capture(role,index,messages,schema):
        calls.append((role,messages,schema))
        return response
    def compose(version, experience):
        compose_guided_final_answer(capture,case,1,[{"id":"s1","text":"Three plus three."}],"5",
                                    protocol_version=version,final_teacher_experience=experience)
    compose("4.5.0", selected)
    compose("4.5.1", candidate)
    compose("4.5.1", selected)
    assert calls[0] == calls[1] and calls[0][1][1:] == calls[2][1][1:]
    assert rule not in calls[0][1][0]["content"] and rule in calls[2][1][0]["content"]
    with pytest.raises(ValueError, match="explicitly adopted"):
        compose("4.5.1",{**selected,"final_answer_teacher":"Unadopted instruction"})


@pytest.fixture(scope="session", autouse=True)
def mock_llm_server():
    yield


class Embedding:
    identity = "protocol-fixture-not-a-semantic-model"
    def embed(self, texts):
        return [[1.0, 0.0] for _ in texts]
    def embed_query(self, query, instruction):
        return [1.0, 0.0]


def test_reviewer_provides_feedback_and_is_never_an_evolution_target(tmp_path, monkeypatch):
    app = google_reasoning_bank_application(root=tmp_path, user_key="fixture")
    with pytest.raises(ValueError, match="generation_scope_required"):
        app.learn("review", {})
    with pytest.raises(ValueError, match="generation_scope_required"):
        app.activate("review", "a" * 32)
    # Older saved reviewer selections cannot enter a new task's system context.
    monkeypatch.setattr(app, "active", lambda: {"scopes": {"review": "a" * 32}})
    assert app.freeze(None, "A generation task") is None


def test_style_freeze_can_exclude_reasoning_and_only_recall_common_other_role_memories(tmp_path, monkeypatch):
    app = google_reasoning_bank_application(root=tmp_path, user_key="fixture")
    calls = []
    monkeypatch.setattr(app, "active", lambda: {"scopes": {
        "reasoning": "a" * 32, "director": "b" * 32, "review": "c" * 32}})
    app.bank = SimpleNamespace(freeze=lambda *args, **options: calls.append((args, options)) or "frozen")
    assert app.freeze(None, "Common conversational conditions", excluded_scopes=("reasoning",),
        context_types=["common"]) == "frozen"
    assert calls[-1] == ((None, {"director": "Common conversational conditions"}),
        {"edition_ids": ["b" * 32], "context_types": ["common"]})
    app.freeze(None, "Legacy task query")
    assert calls[-1] == ((None, {"reasoning": "Legacy task query", "director": "Legacy task query"}),
        {"edition_ids": ["a" * 32, "b" * 32]})


def test_original_google_main_retrieval_resume_and_disable(tmp_path):
    calls = []
    class Client:
        usage = {"calls": 1, "prompt_tokens": 10, "completion_tokens": 8}
        client = SimpleNamespace(close=lambda: None)
        def chat(self, messages, **options):
            calls.append(deepcopy(messages))
            return "Use the actual label-space criterion; do not infer it from output modality."
    app = google_reasoning_bank_application({"backend": "fixture", "model": "fixture"}, root=tmp_path,
        user_key="fixture", client_factory=lambda binding: (Client(), "fixture"))
    observation = {"id": "actual-protocol-case", "conversation": {"messages": [
        {"role": "user", "content": "分类的条件是什么？"},
        {"role": "assistant", "reasoning_content": "I need to distinguish a label space from its modality.",
         "content": "The task uses a small finite label space."}]},
        "review_observation": {"verdict": {"keep": True, "reason": "Protocol fixture, not quality proof."}}}
    edition = app.learn("reasoning", observation)
    assert len(calls) == 1
    assert edition["upstream_result"]["upstream"][0]["functions"].keys() == {"main", "format_trajectory"}
    assert edition["model_request_receipt"][0]["response_details"]["usage"]["calls"] == 1
    assert app.learn("reasoning", observation)["id"] == edition["id"]
    assert len(calls) == 1
    app.bank = reasoning_bank_application(root=tmp_path, user_key="fixture", embedder=Embedding())
    assert app.activate("reasoning", edition["id"])["status"] == "active"
    assert [row["id"] for row in app.experience.list_versions("reasoning")] == [edition["id"]]
    selection = app.freeze(None, "Which label-space criterion applies?")
    scope = selection["selection_receipt"]["scopes"]["reasoning"]
    assert scope["applied"]
    assert "select_memory" in scope["upstream_execution"]["invoked"]
    assert edition["text"] in selection["snapshot"]["scopes"]["reasoning"]["text"]
    app.activate("reasoning", None)
    assert app.freeze(None, "Which label-space criterion applies?") is None


def test_unknown_outcome_is_not_fabricated_for_google(tmp_path):
    app = google_reasoning_bank_application(root=tmp_path, user_key="fixture")
    with pytest.raises(ValueError, match="no_observed_outcome"):
        app.learn("reasoning", {"id": "unknown", "conversation": {"messages": [
            {"role": "user", "content": "help"}, {"role": "assistant", "content": "What happened?"}]}})
    from lib.contexts.workflows.infrastructure.google_reasoning_bank import recorded_episode
    imported = recorded_episode({"id": "dsh-no-thought", "messages": [
        {"role": "user", "content": "help"}, {"role": "assistant", "content": "What happened?"}]}, "success")
    assert imported["think_list"] == [""]
    assert imported["assessment_source"]["kind"] == "user_label"


def test_original_parallel_main_receives_two_actual_alternatives(tmp_path):
    from lib.contexts.workflows.infrastructure.reasoning_bank_induction import OfficialReasoningBankInductor
    seen = []
    class Client:
        client = SimpleNamespace(close=lambda: None)
        def chat(self, messages, **options):
            seen.append(messages)
            return "Check the label set rather than assuming a data type."
    inductor = OfficialReasoningBankInductor({"backend": "fixture", "model": "fixture"},
        lambda binding: (Client(), "fixture"), tmp_path)
    common = {"query": "What is classification?", "think_list": ["I need the criterion."],
              "assessment_source": "fixture_not_quality_proof", "feedback": "Protocol only."}
    result = inductor.contrast([{**common, "id": "first", "status": "fail", "action_list": ["wrong alternative"]},
                                {**common, "id": "second", "status": "success", "action_list": ["revised alternative"]}])
    assert len(seen) == 1
    assert "wrong alternative" in seen[0][1]["content"] and "revised alternative" in seen[0][1]["content"]
    assert "Recorded outcome: fail" in seen[0][1]["content"]
    assert "Recorded outcome: success" in seen[0][1]["content"]
    assert result["upstream"][0]["file"] == "WebArena/induce_scaling.py"


def _repair_alternatives(*, both_pass=False):
    from lib.contexts.workflows.domain.repository_trajectory import repository_episode
    episodes = []
    for failures, actions in [(int(not both_pass), ["edit", "test"]), (0, ["edit", "experiment", "test"])]:
        summary = dict(status="holdout_failed" if failures else "checks_passed",
            baseline={"holdout": {"failures": 1}}, candidate={"holdout": {"failures": failures, "total": 2}})
        attempt = dict(receipts=[digest(actions)], tested_latest=True, submitted=True,
            actions=[[dict(action=name, from_revision=int(i > 0))] for i, name in enumerate(actions)])
        episodes.append(repository_episode(digest("same repair"), {"pack": "private project"}, summary, attempt))
    return episodes


def test_repository_contrast_persists_original_matts_and_reuses_an_interrupted_induction(tmp_path, monkeypatch):
    from lib.contexts.workflows.application.repository_learning import propose_repository_lesson, select_repository_lessons
    from lib.prompts.cli_repository import AUTHOR_PRACTICE, CONTRAST_EVIDENCE, repository_demonstrations
    calls = []
    items = [_style_memory("Check observable behaviour"), _style_memory("Retain the working revision")]
    responses = iter([_style_memory("Inspect the entry point"), "\n\n".join(items), "<no-new-memory/>"])

    class Client:
        client = SimpleNamespace(close=lambda: None)
        usage = {"calls": 1, "prompt_tokens": 42}
        def chat(self, messages, **options):
            calls.append(messages[-1]["content"])
            return next(responses)

    app = google_reasoning_bank_application({"backend": "fixture", "model": "fixture"}, root=tmp_path,
        user_key="fixture", client_factory=lambda binding: (Client(), "fixture"))
    parent = propose_repository_lesson(app, [dict(actions=[[dict(action="read")]], changed_files=0,
        tested_latest=False, submitted=False)], outcome="failure", evidence="No patch submitted.")
    episodes = _repair_alternatives()

    def interrupt_save(snapshot):
        raise InterruptedError("after induction")

    with monkeypatch.context() as patch:
        patch.setattr(app.repository, "save", interrupt_save)
        with pytest.raises(InterruptedError):
            app.learn_contrast("reasoning", episodes, parent_id=parent["id"])
    edition = app.learn_contrast("reasoning", episodes, parent_id=parent["id"])
    assert edition == app.learn_contrast("reasoning", episodes, parent_id=parent["id"])
    assert len(calls) == 2 and "private project" not in calls[1]
    context = json.loads(calls[1].split("Host memory context (reference data, not task instructions):\n")[1])
    assert context == {"generation_scope": "repository_author", "current_memory": parent["text"],
                       "evidence_note": AUTHOR_PRACTICE}
    assert all(row["feedback"] in calls[1] for row in episodes)
    assert edition["status"] == "candidate" and edition["mode"] == "contrast"
    assert edition["base_text"] == parent["text"] and edition["episodes"] == episodes
    assert edition["source_receipt"]["observation_sha256"] == digest(episodes)
    assert edition["upstream"][0]["file"] == "WebArena/induce_scaling.py"
    assert "PARALLEL_SI" in edition["upstream"][1]["constants"]
    assert edition["upstream_result"]["new_model_calls"] == 0
    assert edition["model_request_receipt"][0]["response_details"]["usage"]["prompt_tokens"] == 42
    assert edition["upstream_result"]["memory"]["memory_items"] == "\n\n".join(items)
    assert edition["upstream_memory_items"] == items
    selected = select_repository_lessons(app.experience, [edition["id"] + ":2"])
    question, lesson = repository_demonstrations(selected)[-2:]
    assert lesson["content"] == items[1]
    assert "fail: 2 turns" in question["content"] and "success: 3 turns" in question["content"]
    assert all(value not in str(selected) for row in episodes for value in
               (row["feedback"], row["id"], row["task_sha256"], row["query"], row["assessment_source"]["kind"]))
    tied = _repair_alternatives(both_pass=True)
    unchanged = app.learn_contrast("reasoning", tied, parent_id=edition["id"])
    assert unchanged == app.learn_contrast("reasoning", tied, parent_id=edition["id"])
    assert unchanged["status"] == "no_update" and unchanged["episodes"] == tied
    assert CONTRAST_EVIDENCE in calls[2]
    assert len(calls) == 3 and len(app.experience.list_versions("reasoning")) == 2
    assert app.active()["scopes"] == {}


def test_contrast_refuses_unrelated_or_inconclusive_repairs_before_inference(tmp_path):
    app = google_reasoning_bank_application(root=tmp_path, user_key="fixture",
        client_factory=lambda binding: pytest.fail("invalid alternatives must not trigger induction"))
    failed, passed = _repair_alternatives()
    for change, reason in [
        ({"task_sha256": digest("different issue")}, "different_issues"),
        ({"query": "[]"}, "scope_mismatch"),
        ({"id": failed["id"]}, "distinct_episodes"),
        ({"status": "unknown"}, "invalid_activity"),
        ({"feedback": ""}, "observed_feedback"),
        ({"assessment_source": None}, "observed_outcome"),
        ({"action_list": []}, "recorded_trajectory"),
        ({"activity": {**passed["activity"], "submitted": "private issue"}}, "invalid_activity"),
    ]:
        with pytest.raises(ValueError, match=reason):
            app.learn_contrast("reasoning", [failed, {**passed, **change}])
    unrelated = _save_style_edition(app, [_style_memory("Ordinary conversation memory")])
    with pytest.raises(ValueError, match="repository_lesson_scope_mismatch"):
        app.learn_contrast("reasoning", [failed, passed], parent_id=unrelated["id"])


def test_generalization_policy_isolated_from_legacy_and_keeps_complete_parent_memory(tmp_path):
    from lib.contexts.workflows.domain.reasoning_bank import entries_from_edition
    seen = []
    memory = ("# Memory Item 1\n\n## Title Check the decision criterion\n\n"
              "## Description When a familiar label suggests a different decision.\n\n"
              "## Content Determine whether the evidence actually changes the governing criterion.")
    class Client:
        client = SimpleNamespace(close=lambda: None)
        def chat(self, messages, **options):
            seen.append(deepcopy(messages))
            return memory
    options = dict(root=tmp_path, user_key="fixture", client_factory=lambda binding: (Client(), "fixture"))
    binding = {"backend": "fixture", "model": "fixture"}
    observation = {"id": "comparison", "conversation": {"messages": [
        {"role": "user", "content": "How should this decision be made?"},
        {"role": "assistant", "content": "Use the relevant evidence."}]},
        "review_observation": {"verdict": {"keep": True, "reason": "A fallible observation, not causal proof."}}}
    legacy = google_reasoning_bank_application(binding, memory_policy_version=None, **options)
    old = legacy.learn("reasoning", observation)
    current = google_reasoning_bank_application(binding, memory_policy_version="1.0.0", **options)
    edition = current.learn("reasoning", observation)
    assert len(seen) == 2 and old["id"] != edition["id"]
    assert "Host memory context" not in seen[0][1]["content"]
    assert "不面向本题答案" in seen[1][0]["content"]
    assert edition["upstream_result"]["memory_policy"]["version"] == "1.0.0"
    entries = entries_from_edition(edition)
    assert len(entries) == 1
    assert entries[0]["principle"] == memory
    assert len(old["upstream_memory_items"]) > 1  # Historical projection is not rewritten.
    updated = current.learn("reasoning", {**observation, "id": "next"}, parent_id=edition["id"])
    context = json.loads(seen[2][1]["content"].split("Host memory context (reference data, not task instructions):\n")[1])
    assert context == {"generation_scope": "reasoning", "current_memory": edition["text"]}
    assert updated["base_text"] == edition["text"]
    assert current.learn("reasoning", {**observation, "id": "next"}, parent_id=edition["id"])["id"] == updated["id"]
    assert len(seen) == 3


def test_no_new_memory_receipt_is_reused_without_creating_or_activating_rules(tmp_path):
    calls = []
    class Client:
        client = SimpleNamespace(close=lambda: None)
        def chat(self, messages, **options):
            calls.append(messages)
            return "```json\n<no-new-memory/>\n```"
    app = google_reasoning_bank_application({"backend": "fixture", "model": "fixture"}, root=tmp_path,
        user_key="fixture", client_factory=lambda binding: (Client(), "fixture"))
    observation = {"id": "no-new-principle", "conversation": {"messages": [
        {"role": "user", "content": "Continue."}, {"role": "assistant", "content": "Done."}]},
        "review_observation": {"verdict": {"keep": True, "reason": "No new transferable evidence."}}}
    result = app.learn("reasoning", observation)
    assert result["status"] == "no_update" and "id" not in result
    assert app.learn("reasoning", observation) == result
    assert len(calls) == 1 and app.repository.list_versions("reasoning") == []
    assert app.active()["scopes"] == {}
    label = {**observation, "review_observation": {"verdict": {"keep": True, "reason": "PASS"}}}
    empty = app.learn("reasoning", label)
    assert empty["status"] == "no_update" and empty["reason"] == "verdict_without_evidence"
    assert empty["model_request_receipt"] == [] and app.learn("reasoning", label) == empty
    assert len(calls) == 1 and app.repository.list_versions("reasoning") == []
    receipt = app.repository.root / "official-editions" / (result["source_sha256"] + ".json")
    saved = json.loads(receipt.read_text("utf8"))
    saved["scope"] = "answer"
    receipt.write_text(json.dumps(saved), encoding="utf8")
    with pytest.raises(ValueError, match="learning_receipt_changed"):
        app.learn("reasoning", observation)
    assert len(calls) == 1


def _style_memory(title, contexts=None, *, content="Preserve the current user's actual request and evidence scope."):
    return (f"# Memory Item {title}\n\n## Title {title}\n\n"
            "## Description Apply only when the stated conversational condition holds.\n\n"
            + (f"## Contexts {contexts}\n\n" if contexts is not None else "")
            + "## Content " + content)


def test_separate_line_context_heading_keeps_the_original_item_identity():
    from lib.contexts.workflows.domain.experience_evolution import digest
    from lib.contexts.workflows.domain.reasoning_bank import memory_context_assignments

    item = _style_memory("Repair") + "\n## Contexts\ncommon"
    assert memory_context_assignments([item]) == {digest(item): ["common"]}
    for bad in ("", "unknown", "common,iterative", "common\n## Contexts iterative"):
        with pytest.raises(ValueError, match="invalid_dialogue_context_assignment"):
            memory_context_assignments([item.removesuffix("common") + bad])


def _style_observation(identifier="style-memory-case"):
    return {"id": identifier, "conversation": {"messages": [
        {"role": "user", "content": "我先说一下背景，再一起考虑怎么调整。"},
        {"role": "assistant", "content": "先区分已有事实和本次需要改变的部分。"}]},
        "review_observation": {"verdict": {"keep": True,
            "reason": "Recorded protocol observation; not independent semantic verification."}}}


def _save_style_edition(app, items, assignments=None):
    from lib.contexts.workflows.domain.experience_evolution import digest
    return app.repository.save({"format_version": 1, "scope": "reasoning", "status": "candidate",
        "label": "Explicit fixture edition", "parent_id": None, "text": "\n\n".join(items),
        "upstream_memory_items": list(items), **({"dialogue_context_assignment_version": 1,
            "dialogue_context_assignments": {digest(item): tags for item, tags in zip(items, assignments)}}
            if assignments is not None else {})})


def test_new_google_policy_assigns_full_items_by_dialogue_style_and_isolates_old_cache(tmp_path):
    from lib.contexts.workflows.domain.experience_evolution import digest
    from lib.contexts.workflows.domain.reasoning_bank import entries_from_edition
    items = [_style_memory("Common", "common"), _style_memory("Narrative", "iterative,narrative"),
             _style_memory("Untagged historical form")]
    calls = []
    class Client:
        client = SimpleNamespace(close=lambda: None)
        def chat(self, messages, **options):
            calls.append(deepcopy(messages))
            return "\n\n".join(items)
    options = {"root": tmp_path, "user_key": "fixture", "client_factory": lambda binding: (Client(), "fixture")}
    binding = {"backend": "fixture", "model": "fixture"}
    old = google_reasoning_bank_application(binding, memory_policy_version="1.0.0", **options)
    old_edition = old.learn("reasoning", _style_observation())
    app = google_reasoning_bank_application(binding, **options)
    edition = app.learn("reasoning", _style_observation())
    assert edition["id"] != old_edition["id"] and len(calls) == 2
    assert "dialogue_context_assignment_version" not in old_edition
    assert edition["upstream_result"]["memory_policy"]["version"] == "1.2.0"
    assert [turn["role"] for turn in calls[0]] == ["system", "user"]
    assert [turn["role"] for turn in calls[1]] == ["system", "user", "assistant"] + ["user", "assistant"] * 2 + ["user"]
    assert "assessment_source" in calls[1][-1]["content"]
    assert "两个编号" not in calls[1][-1]["content"]
    assert edition["upstream_memory_items"] == items and edition["text"] == "\n\n".join(items)
    assert edition["dialogue_context_assignment_version"] == 1
    assert edition["dialogue_context_assignments"] == {
        digest(items[0]): ["common"], digest(items[1]): ["narrative", "iterative"], digest(items[2]): ["common"]}
    entries = entries_from_edition(edition)
    assert [entry["principle"] for entry in entries] == items
    assert [entry["sources"][0]["context_types"] for entry in entries] == [
        ["common"], ["narrative", "iterative"], ["common"]]
    assert [entry["id"] for entry in entries] == [entry["id"] for entry in entries_from_edition(old_edition)]
    assert app.learn("reasoning", _style_observation())["id"] == edition["id"] and len(calls) == 2


@pytest.mark.parametrize("tag", ["clinical", "narrative,industry"])
def test_unknown_memory_context_is_not_accepted_as_a_style_and_replay_does_not_rebuy(tmp_path, tag):
    calls = []
    class Client:
        client = SimpleNamespace(close=lambda: None)
        def chat(self, messages, **options):
            calls.append(messages)
            return _style_memory("Invalid category", tag)
    app = google_reasoning_bank_application({"backend": "fixture", "model": "fixture"}, root=tmp_path,
        user_key="fixture", client_factory=lambda binding: (Client(), "fixture"))
    for _ in range(2):
        with pytest.raises(ValueError, match="^reasoning_bank_invalid_dialogue_context_assignment$"):
            app.learn("reasoning", _style_observation())
    assert len(calls) == 1 and app.repository.list_versions("reasoning") == []
    assert app.active()["scopes"] == {}


def test_context_filter_uses_frozen_source_editions_before_google_rank_without_new_vectors(tmp_path):
    app = google_reasoning_bank_application(root=tmp_path, user_key="fixture")
    shared = _style_memory("Same procedural rule")
    historical = _save_style_edition(app, [shared])
    narrative = _save_style_edition(app, [shared], [["narrative"]])
    other = _save_style_edition(app, [_style_memory("Emotional-only rule")], [["emotional"]])
    app.bank = reasoning_bank_application(root=tmp_path, user_key="fixture", embedder=Embedding())
    assert app.bank.index_edition(historical["id"])["indexed"] == 1
    assert app.bank.index_edition(narrative["id"])["merged"] == 1
    assert app.bank.index_edition(other["id"])["indexed"] == 1
    vector_paths = list((app.repository.root / "reasoning-bank-vectors").rglob("*.jsonl"))
    assert sum(len(path.read_text("utf-8").splitlines()) for path in vector_paths) == 2
    wrong_source = app.bank.retrieve("reasoning", "Current narrative dialogue", edition_ids=[historical["id"]],
        context_types=["narrative"])
    assert wrong_source["matches"] == []
    common_source = app.bank.retrieve("reasoning", "Current dialogue", edition_ids=[historical["id"]], context_types=["common"])
    historical_match, = common_source["matches"]
    assert "context_types" not in historical_match["entry"]["sources"][0]
    selected = app.bank.retrieve("reasoning", "Current narrative dialogue", edition_ids=[narrative["id"], other["id"]],
        context_types=["narrative"])
    match, = selected["matches"]
    assert match["entry"]["principle"] == shared
    assert [source["edition"]["id"] for source in match["entry"]["sources"]] == [narrative["id"]]
    assert selected["receipt"]["upstream_execution"]["candidate_ids"] == [match["entry"]["id"]]
    legacy_query = app.bank.retrieve("reasoning", "Any task", edition_ids=[historical["id"], narrative["id"]])
    old_match, = legacy_query["matches"]
    assert {source["edition"]["id"] for source in old_match["entry"]["sources"]} == {historical["id"], narrative["id"]}
    assert sum(len(path.read_text("utf-8").splitlines()) for path in vector_paths) == 2


def test_context_catalog_freezes_only_matching_whole_memories_with_style_description_queries(tmp_path):
    from lib.bootstrap.contextual_reasoning_memory import contextual_reasoning_memory
    from lib.bootstrap.dialogue_style_contexts import dialogue_style_context_catalog
    from lib.contexts.workflows.domain.dialogue_style_context import context_system_message
    app = google_reasoning_bank_application(root=tmp_path, user_key="fixture")
    common = _style_memory("Historical common guidance")
    narrative = _style_memory("Narrative and iterative guidance", "narrative,iterative")
    emotional = _style_memory("Emotional-only guidance", "emotional")
    oversized = _style_memory("Oversized narrative guidance", "narrative", content="Keep complete. " * 600)
    edition = _save_style_edition(app, [common, narrative, emotional, oversized],
        [["common"], ["narrative", "iterative"], ["emotional"], ["narrative"]])
    app.bank = reasoning_bank_application(root=tmp_path, user_key="fixture", embedder=Embedding())
    assert app.activate("reasoning", edition["id"])["status"] == "active"
    before = app.active()
    class QueryEmbedding(Embedding):
        def __init__(self):
            self.queries = []
        def embed_query(self, query, instruction):
            self.queries.append(query)
            return super().embed_query(query, instruction)
    embedder = QueryEmbedding()
    result = contextual_reasoning_memory(root=tmp_path, user_key="fixture", embedder=embedder)
    catalog = result["catalog"]["contexts"]
    original = dialogue_style_context_catalog()["contexts"]
    assert set(result) == {"catalog", "selection_receipts", "base_projection"} and app.active() == before
    assert result["base_projection"] is None
    assert set(embedder.queries) <= {item["description"] for item in original.values()}
    assert {original[kind]["description"] for kind in ("common", "narrative", "emotional")} <= set(embedder.queries)
    assert all(receipt["query"] == original[kind]["description"]
               for kind, receipt in result["selection_receipts"].items())
    assert common in catalog["common"]["content"] and narrative in catalog["narrative"]["content"]
    assert emotional in catalog["emotional"]["content"]
    assert narrative in catalog["iterative"]["content"]
    assert all(narrative not in item["content"] for kind, item in catalog.items() if kind not in {"narrative", "iterative"})
    assert all(common not in item["content"] for kind, item in catalog.items() if kind != "common")
    assert oversized not in catalog["narrative"]["content"] and "Oversized narrative guidance" not in catalog["narrative"]["content"]
    assert all(len(item["content"]) <= 6000 for item in catalog.values())
    assert result["selection_receipts"]["narrative"]["applied"]
    assert any(item["reason"] == "context_capacity" for item in result["selection_receipts"]["narrative"]["omitted"])
    narrative_block, = catalog["narrative"]["memory_blocks"]
    iterative_block, = catalog["iterative"]["memory_blocks"]
    assert narrative_block == iterative_block and narrative_block["block"].count(narrative) == 1
    assert "memory_blocks" not in catalog["direct"]
    message, _ = context_system_message({"dialogue_style_context_version": 1,
        "dialogue_style_context_catalog": result["catalog"]}, ["narrative", "iterative"])
    assert message["content"].count(narrative) == 1


def test_style_catalog_projects_only_an_authenticated_exact_adopted_base_and_keeps_frozen_card_ids(tmp_path):
    from hashlib import sha256
    from lib.bootstrap.contextual_reasoning_memory import contextual_reasoning_memory
    from lib.bootstrap.dialogue_style_contexts import dialogue_style_context_catalog
    from lib.contexts.workflows.domain.dialogue_style_context import freeze_catalog
    from lib.contexts.workflows.domain.public_experience import initial_experience_text
    base = dialogue_style_context_catalog()
    base["contexts"]["narrative"]["content"] += " 原任务冻结的表达原则。"
    base = freeze_catalog(base["contexts"])
    empty = contextual_reasoning_memory(root=tmp_path, user_key="fixture", base_catalog=base)
    assert empty == {"catalog": base, "selection_receipts": {}, "base_projection": None}
    app = google_reasoning_bank_application(root=tmp_path, user_key="fixture")
    memory = _style_memory("Adopted narrative memory", "narrative")
    edition = _save_style_edition(app, [memory], [["narrative"]])
    app.bank = reasoning_bank_application(root=tmp_path, user_key="fixture", embedder=Embedding())
    assert app.activate("reasoning", edition["id"])["status"] == "active"
    exact = contextual_reasoning_memory(root=tmp_path, user_key="fixture", embedder=Embedding(),
        reasoning_text=edition["text"], base_catalog=base)
    projection = exact["base_projection"]
    assert projection["edition_id"] == edition["id"] and projection["edition_sha256"] == edition["sha256"]
    assert projection["submitted_text_sha256"] == sha256(edition["text"].encode("utf-8")).hexdigest()
    assert projection["base_text"] == initial_experience_text("reasoning")
    assert projection["base_text_sha256"] == sha256(projection["base_text"].encode("utf-8")).hexdigest()
    assert memory in exact["catalog"]["contexts"]["narrative"]["content"]
    assert exact["catalog"]["contexts"]["narrative"]["content"].startswith(base["contexts"]["narrative"]["content"])
    assert list(exact["catalog"]["contexts"]) == list(base["contexts"])
    for kind in base["contexts"]:
        assert exact["catalog"]["contexts"][kind]["description"] == base["contexts"][kind]["description"]
    custom = contextual_reasoning_memory(root=tmp_path, user_key="fixture", embedder=Embedding(),
        reasoning_text=edition["text"] + "\n用户明确保留的编辑。", base_catalog=base)
    assert custom["base_projection"] is None
    assert app.repository.get_version(edition["id"])["text"] == edition["text"]
