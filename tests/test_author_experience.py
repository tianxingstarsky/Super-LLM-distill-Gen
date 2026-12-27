"""An ordinary workflow must carry a reviewer's method to a different author's request."""

import json
from copy import deepcopy
from pathlib import Path

import pytest
from test_guided_review import grade
from test_separated_dialogue_generation import config, design, materials, task_payload
from tests.test_workflow_qa_director_engine import candidate_material

from lib.bootstrap.google_reasoning_bank import google_reasoning_bank_application
from lib.contexts.workflows.domain.author_experience import AuthorExperience
from lib.contexts.workflows.domain.reasoning_bank import ReasoningBankUnavailable
from lib.contexts.workflows.infrastructure.reasoning_bank import (
    FastEmbedReasoningEmbedder,
)
from lib.infrastructure import training_workflow as engine


@pytest.fixture(scope="session", autouse=True)
def mock_llm_server():
    yield


@pytest.fixture(autouse=True)
def personal_library(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(FastEmbedReasoningEmbedder, "embed", lambda self, texts: [[1, 0] for _ in texts])


METHOD = "列步骤前先区分必须满足的前提和可选的准备。"
DIRECT = "先用一句话交代决定结果的条件。"
ITERATIVE = "只改本轮点名的那一项。"
QUESTIONS = ["怎样准备设备检查工作？", "盆栽什么时候需要浇水？"]
SOURCES = ["设备检查前应先断电。\n检查完后记录结果。", "每周检查盆土。\n只有盆土干燥时才浇水。"]


class Workshop:
    """Script the provider boundary only. Planning, submission and recall all run normally."""

    model = "offline-review-provider"
    api_format = "chat"
    context_window_tokens = 32768
    model_info = {"tools": True}
    methods = (("common", METHOD), ("direct", DIRECT), ("iterative", ITERATIVE))

    def __init__(self, *, dialogue=False):
        self.usage, self.reviews, self.drafts, self.plans = {}, [], [], []
        self.dialogue = dialogue

    def chat(self, messages, **options):
        body = task_payload(messages) or {}
        if body.get("assessment") == "document_basis":
            assert METHOD not in str(messages)
            evidence = SOURCES[1] if QUESTIONS[1] in str(body) else SOURCES[0]
            return json.dumps({"readings": [
                {"turn": q["turn"], "evidence": evidence, "alternatives": ""}
                for q in body["questions"]
            ]}, ensure_ascii=False)
        if "candidates" in body:
            self.plans.append(deepcopy(messages))
            tasks = []
            for candidate in body["candidates"]:
                material = candidate_material(candidate, materials(messages))
                index = SOURCES.index(material["text"])
                tasks.append(
                    {
                        "index": candidate["index"],
                        "qa_type": "closed_book",
                        "question": QUESTIONS[index],
                        "answer_policy": "answer",
                        "guidance": "交代必要条件。",
                        "dialogue_design": design(),
                        **({"dialogue_contexts": ["direct"]} if self.dialogue else {}),
                        "selections": [[material["material_index"], 1, 2]],
                    }
                )
            return json.dumps({"tasks": tasks}, ensure_ascii=False)
        if body.get("request_phase") == "next_turn":
            self.plans.append(deepcopy(messages))
            return json.dumps(
                {
                    "continue": True,
                    "user_message": "换个更简短的说法。",
                    "reason": "精简。",
                    "dialogue_state": {"progress": "已有初稿。", "dialogue_contexts": ["iterative"]},
                    "user_constraint_refs": body["user_message_indices"],
                }
            )
        assert not body and "response_details" in options
        self.drafts.append(deepcopy(messages))
        options["response_details"].update(api_format="chat", reasoning_content="逐条核对实际条件。")
        return "检查前先断电。" if QUESTIONS[0] in str(messages) else "每周检查盆土，干燥时再浇水。"

    def tool_turn(self, messages, tools, **options):
        name = tools[0]["function"]["name"]
        if name == "submit_answer_delivery":
            body = task_payload(messages)
            turns = body["candidate"]["turns"]
            if body.get("independent_basis"):
                checks = {next(iter(s)): [dict(quote=next(iter(s)), basis="材料规定了操作前提。", depends_on=0,
                                               finding="supported", test="交付内容包含条件。")]
                          for t in turns for s in t["answer"]}
            else:
                checks = [dict(turn=t["turn"], ok=True, quote=f"A{t['turn']}.1", test="交付内容包含条件。")
                          for t in turns]
            delivery = dict(
                checks=checks,
                anchor="",
                retain="",
                guidance="",
            )
            return {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "delivery",
                        "type": "function",
                        "function": {"name": name, "arguments": json.dumps(delivery)},
                    }
                ],
            }
        assert name in {"submit_guided_review", "submit_review_evolution"}
        self.reviews.append(deepcopy(messages))
        items = [
            {
                "context_types": [kind],
                "content": text,
                "title": "按条件操作",
                "description": "用户要求说明办事步骤时。",
            }
            for kind, text in self.methods
        ]
        submission = grade(True, reason="首题评语不应成为下一题的指导。")
        if self.dialogue:
            submission["checks"] = [
                dict(
                    premise="U1.1",
                    request=f"U{i}.1",
                    inference=f"R{i}.1",
                    claim=f"A{i}.1",
                    test="操作条件已保留。",
                )
                for i in (1, 2)
            ]
        if len(self.reviews) == 1:
            submission.update(memory_status="proposed", memory_items=items)
        fields = tools[0]["function"]["parameters"]["required"]
        body = {key: submission[key] for key in fields}
        return {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "review",
                    "type": "function",
                    "function": {"name": name, "arguments": json.dumps(body)},
                }
            ],
        }


def create(tmp_path, *, guided, production=False, enabled=True, dialogue=False, rounds=0, independent=False,
           document_tools=False):
    sources = [tmp_path / ("source-%d.txt" % index) for index in range(len(SOURCES))]
    for path, text in zip(sources, SOURCES):
        path.write_text(text, encoding="utf8")
    target = "multiturn" if dialogue else "sft"
    return engine.create_run(
        tmp_path / "out",
        sources=sources,
        targets=[target],
        qa_director=config(question_separation=False, batch_size=2, learning_goal="knowledge_application"),
        node_generation={target: {"enabled": True, "answer_mode": "native_joint"}},
        conversation_turns=2 if dialogue else 1,
        dialogue_style_contexts=dialogue,
        agent_experience={"reasoning": {"enabled": enabled}},
        production={"goals": {"sft": 2}, "round_size": 1} if production else None,
        package_review={"enabled": False},
        review_repair={"mode": "auto", "guided_rounds" if guided else "max_rounds": rounds,
                       **({"document_tools": True} if document_tools else {}),
                       **({"document_review": "independent"} if independent else {})},
    )


@pytest.mark.parametrize("guided,production", [(True, False), (False, False), (True, True)])
def test_review_method_reaches_next_author_only(tmp_path, guided, production):
    writer = Workshop()
    run_id = create(tmp_path, guided=guided, production=production)
    runtime = engine.Workflow(tmp_path / "out", run_id, tmp_path, generator=writer)
    if production:
        event = runtime.event

        def pause(kind, **fields):
            event(kind, **fields)
            if kind == "production_round_completed":
                (runtime.path / "cancel.json").write_text("{}", encoding="utf-8")

        runtime.event = pause
        assert runtime.execute()["status"] == "cancelled"
        assert len(writer.drafts) == len(writer.reviews) == 1
        runtime = engine.Workflow(tmp_path / "out", run_id, tmp_path, generator=writer)
    state = runtime.execute(resume_run=production)
    assert state["status"] == "completed", state.get("error")
    assert len(writer.plans) == (2 if production else 1)
    assert len(writer.reviews) == len(writer.drafts) == 2
    first, second = engine.read_json(runtime.path / "artifacts" / "sft.records.json")
    assert engine.verify_artifacts(runtime.path)["counts"] == {"sft": 2}
    assert METHOD not in str([writer.drafts[0], writer.plans, writer.reviews])
    assert METHOD in writer.drafts[1][0]["content"] and writer.drafts[1][0]["role"] == "system"
    assert METHOD not in str(second["messages"]) and METHOD not in str(writer.drafts[1][1:])
    assert all(t not in str(writer.drafts[1]) for t in (DIRECT, ITERATIVE, "首题评语", QUESTIONS[0]))
    receipt = second["native_generation"]["author_experience"]
    assert receipt["version"] == 2 and receipt["ranking"] == "retrieved"
    assert receipt["query_sha256"] == engine.digest(QUESTIONS[1])
    archived = first["reviewed_first_draft"]
    (source,) = receipt["applied"]
    assert source["cosine"] == 1.0
    assert receipt["matches"] == [{"item_sha256": source["item_sha256"], "cosine": 1.0}]
    assert source["edition_id"] == archived["memory_receipt"]["edition_id"]
    assert source["observation_sha256"] == engine.digest(archived["observation"])
    assert receipt["request_sha256"] == engine.digest(writer.drafts[1])
    (applied,) = [e for e in state["events"] if e["kind"] == "author_experience_applied"]
    assert applied["applied"] == receipt["applied"] and METHOD not in str(applied)
    bank = google_reasoning_bank_application()
    assert not bank.active()["scopes"]
    edition = bank.repository.get_version(source["edition_id"])
    assert edition["episodes"][0]["conversation"]["messages"] == first["messages"]
    assert len(bank.repository.list_versions("reasoning")) == 1

    memory = AuthorExperience(runtime.recipe["production_lead"]["author_experience"])
    tampered = deepcopy(first)
    changed = tampered["guided_review"]["attempts"][0] if guided else tampered["reviewed_first_draft"]
    changed["observation"]["memory_proposal"]["memory_items"][0] += "changed"
    memory.observe("sft", tampered)
    assert not memory.recent


@pytest.mark.parametrize("outcome,rounds", [
    ("unrepaired", 0), ("vetoed", 1), ("superseded", 2), ("overruled", 1), ("fixed", 1),
])
def test_method_requires_a_delivered_draft_or_correction(tmp_path, outcome, rounds):
    class CorrectingWorkshop(Workshop):
        def chat(self, messages, **options):
            previous = len(self.drafts)
            answer = super().chat(messages, **options)
            if len(self.drafts) > previous and QUESTIONS[0] in str(messages):
                if previous == 0:
                    return "先检查再断电。"
                if previous == 1 and outcome == "superseded":
                    return "完成检查后才需断电。"
            return answer

        def tool_turn(self, messages, tools, **options):
            result = super().tool_turn(messages, tools, **options)
            call = result["tool_calls"][0]["function"]
            raw = json.loads(call["arguments"])
            if QUESTIONS[0] not in str(messages):
                return result
            if (call["name"] == "submit_guided_review" and outcome != "overruled"
                    and (len(self.reviews) == 1 or outcome == "superseded" and len(self.reviews) == 2)):
                turn = task_payload(messages)["candidate"]["turns"][0]
                note = "核对先决条件。" if len(self.reviews) == 1 else "请核实断电的先后顺序。"
                raw = grade(False, anchor=QUESTIONS[0], defect=turn["answer"]["A1.1"], task_notes=[note],
                            memory_items=raw["memory_items"], memory_status=raw["memory_status"])
            elif (call["name"] == "submit_answer_delivery"
                  and (outcome == "vetoed" or outcome == "overruled" and len(self.reviews) == 1)):
                if isinstance(raw["checks"], dict):
                    raw["checks"]["A1.1"][0]["finding"] = "other_error"
                else:
                    raw["checks"][0]["ok"] = False
                raw.update(anchor=QUESTIONS[0], guidance="请核对检查步骤。")
            call["arguments"] = json.dumps(raw)
            return result

    writer = CorrectingWorkshop()
    run_id = create(tmp_path, guided=True, rounds=rounds, independent=True)
    runtime = engine.Workflow(tmp_path / "out", run_id, tmp_path, generator=writer)
    state = runtime.execute()
    assert state["status"] == "completed", state.get("error")
    first, second = engine.read_json(runtime.path / "artifacts" / "sft.records.json")
    history = first["guided_review"]["attempts"]
    assert first["guided_review"]["stop"] == ("round_limit" if outcome in ("unrepaired", "vetoed") else "accepted")
    if outcome == "vetoed":
        assert history[-1]["delivery"]["passed"] is False
    assert ("author_experience" in second["native_generation"]) == (outcome == "fixed")
    assert (METHOD in str(writer.drafts[-1])) == (outcome == "fixed")
    policy = dict(runtime.recipe["production_lead"]["author_experience"])
    assert policy.pop("verified_review") == runtime.recipe["review_repair"]
    if outcome == "overruled":
        assert history[0]["observation"]["verdict"]["keep"] and not history[0]["delivery"]["passed"]
        assert history[0]["observation"]["memory_proposal"]["status"] == "proposed"
        assert "memory" not in history[0]
        return
    assert first["reviewed_first_draft"]["memory_receipt"]["status"] == "proposed"
    policy.pop("proactive", None)
    policy.pop("workspace_methods", None)
    legacy = AuthorExperience(policy)
    legacy.observe("sft", first)
    assert legacy.recent
    if outcome == "fixed":
        changed = deepcopy(first)
        changed["guided_review"]["attempts"][-1]["delivery"]["passed"] = False
        changed["review_repair"]["guided_sha256"] = engine.digest(changed["guided_review"])
        memory = AuthorExperience(runtime.recipe["production_lead"]["author_experience"])
        memory.observe("sft", changed)
        assert not memory.recent


def test_multiturn_uses_only_the_current_turn_style_and_keeps_the_full_episode(tmp_path):
    writer = Workshop(dialogue=True)
    run_id = create(tmp_path, guided=True, dialogue=True)
    runtime = engine.Workflow(tmp_path / "out", run_id, tmp_path, generator=writer)
    state = runtime.execute()
    assert state["status"] == "completed", state.get("error")
    first, second = engine.read_json(runtime.path / "artifacts" / "multiturn.records.json")
    assert len(writer.reviews) == 2 and len(writer.drafts) == 4
    assert METHOD not in str([writer.drafts[:2], writer.plans, writer.reviews, second["messages"]])
    start, followup = writer.drafts[2:]
    assert METHOD in start[0]["content"] and METHOD in followup[0]["content"]
    assert DIRECT in str(start) and ITERATIVE not in str(start)
    assert ITERATIVE in str(followup) and DIRECT not in str(followup)
    assert [
        turn["native_generation"]["author_experience"]["context_types"] for turn in second["turn_reviews"]
    ] == [["direct", "common"], ["iterative", "common"]]
    assert [
        turn["native_generation"]["author_experience"]["query_sha256"] for turn in second["turn_reviews"]
    ] == [engine.digest(QUESTIONS[1]), engine.digest("换个更简短的说法。")]
    edition_id = first["reviewed_first_draft"]["memory_receipt"]["edition_id"]
    edition = google_reasoning_bank_application().repository.get_version(edition_id)
    assert edition["episodes"][0]["conversation"]["messages"] == first["messages"]
    assert len([m for m in first["messages"] if m["role"] == "assistant"]) == 2


def test_workspace_methods_reach_the_next_run_before_its_first_answer(tmp_path, monkeypatch):
    from lib.bootstrap.lead_learning import freeze_author_learning

    def run(writer):
        run_id = create(tmp_path, guided=True, rounds=1)
        runtime = engine.Workflow(tmp_path / "out", run_id, tmp_path, generator=writer)
        state = runtime.execute()
        assert state["status"] == "completed", state.get("error")
        first = engine.read_json(runtime.path / "artifacts" / "sft.records.json")[0]
        return runtime.recipe, first["native_generation"]

    _, cold = run(Workshop())
    assert cold["author_experience_lookup"]["reason"] == "empty"

    class Revision(Workshop):
        def chat(self, messages, **options):
            previous = len(self.drafts)
            answer = super().chat(messages, **options)
            return "先检查再断电。" if not previous and self.drafts else answer

        def tool_turn(self, messages, tools, **options):
            result = super().tool_turn(messages, tools, **options)
            if len(self.reviews) == 1:
                defect = task_payload(messages)["candidate"]["turns"][0]["answer"]["A1.1"]
                result["tool_calls"][0]["function"]["arguments"] = json.dumps(
                    grade(False, anchor=QUESTIONS[0], defect=defect))
            return result

    monkeypatch.setitem(globals(), "QUESTIONS", ["机器通电时能开始检查吗？", "浇水取决于哪些条件？"])
    writer = Revision()
    recipe, warm = run(writer)
    assert len(writer.drafts) == 3
    for messages in writer.drafts[:2]:  # Draft and correction share the same relevant method.
        assert messages[0]["content"].count(METHOD) == 1
        assert METHOD not in str(messages[1:])
    assert warm["author_experience"]["applied"][0]["previous_delivery"]
    assert warm["author_experience"]["query_sha256"] == engine.digest(QUESTIONS[0])
    freeze_author_learning(recipe, tmp_path / "other")
    assert not recipe["production_lead"]["author_experience"]["workspace_methods"]


def test_disabled_scope_does_not_apply_new_proposals(tmp_path):
    writer = Workshop()
    runtime = engine.Workflow(
        tmp_path / "out", create(tmp_path, guided=True, enabled=False), tmp_path, generator=writer
    )
    assert "author_experience" not in runtime.recipe["production_lead"]
    assert runtime.execute()["status"] == "completed"
    assert len(writer.reviews) == len(writer.drafts) == 2
    assert METHOD not in str(writer.drafts)


@pytest.mark.parametrize("count", [2, 3])
def test_google_ranks_every_pool_without_filling_unused_slots(tmp_path, monkeypatch, count):
    from lib.bootstrap import google_reasoning_bank
    from lib.bootstrap.reasoning_bank import reasoning_bank_application

    class Vectors:
        identity = "author-ranking-protocol-fixture"

        def embed(self, texts):
            return [[1, 0] if METHOD in text else [1, 4] if DIRECT in text else [-1, 0] for text in texts]

        def embed_query(self, query, instruction):
            assert query == QUESTIONS[1]
            return [1, 0]

    bank = google_reasoning_bank_application()
    bank.bank = reasoning_bank_application(embedder=Vectors())
    monkeypatch.setattr(google_reasoning_bank, "google_reasoning_bank_application", lambda: bank)
    writer = Workshop()
    writer.methods = [("common", method) for method in (METHOD, DIRECT, ITERATIVE)[:count]]
    runtime = engine.Workflow(tmp_path / "out", create(tmp_path, guided=True), tmp_path, generator=writer)
    state = runtime.execute()
    assert state["status"] == "completed", state.get("error")
    second = writer.drafts[1][0]["content"]
    assert METHOD in second and DIRECT not in second and ITERATIVE not in second
    (event,) = [e for e in state["events"] if e["kind"] == "author_experience_applied"]
    assert event["ranking"] == "retrieved" and len(event["applied"]) == 1
    assert event["embedding"] == Vectors.identity and len(event["matches"]) == count
    assert event["matches"][1]["cosine"] < event["min_cosine"] <= event["matches"][0]["cosine"]


@pytest.mark.parametrize("reason", ["below_threshold", "not_indexed", "unavailable"])
def test_no_vector_match_never_falls_back_to_the_only_method(tmp_path, monkeypatch, reason):
    def unavailable(*args):
        raise ReasoningBankUnavailable("reasoning_bank_local_embedding_unavailable")

    if reason == "not_indexed":
        monkeypatch.setattr(FastEmbedReasoningEmbedder, "embed", unavailable)
    elif reason == "unavailable":
        monkeypatch.setattr(FastEmbedReasoningEmbedder, "embed_query", unavailable)
    else:
        monkeypatch.setattr(FastEmbedReasoningEmbedder, "embed_query", lambda *args: [0, 1])
    writer = Workshop()
    runtime = engine.Workflow(tmp_path / "out", create(tmp_path, guided=True), tmp_path, generator=writer)
    state = runtime.execute()
    assert state["status"] == "completed", state.get("error")
    assert METHOD not in str(writer.drafts)
    _, second = engine.read_json(runtime.path / "artifacts" / "sft.records.json")
    assert "author_experience" not in second["native_generation"]
    (event,) = [e for e in state["events"] if e["kind"].startswith("author_experience_")]
    assert event["kind"] == "author_experience_skipped" and event["reason"] == reason
    assert second["native_generation"]["author_experience_lookup"]["reason"] == reason
    assert not event["applied"] and event["request_sha256"] == engine.digest(writer.drafts[1])
    assert METHOD not in str(event) and QUESTIONS[1] not in str(event)


def test_retrieval_excludes_the_article_and_v1_replays_its_original_request():
    policy = dict(version=2, min_cosine=0.35, learning_goal="document_reading", max_bytes=4096,
                  instruction="试用", limit=2)
    memory = AuthorExperience(policy)
    key = engine.digest(METHOD)
    memory.recent[("document_reading", "common")] = {
        key: {"text": METHOD, "indexed": False, "source": {"item_sha256": key}}
    }
    prompt = "资料：\n" + "原文" * 20000 + "\n\n用户消息：\n" + QUESTIONS[1]
    task = {"prompt": [{"role": "user", "content": prompt}]}
    assert memory.candidates({}, task)["question"] == QUESTIONS[1]
    memory.policy = {**policy, "version": 1}
    candidates = memory.candidates({}, task)
    assert candidates["question"] == prompt
    text, receipt = memory.select(candidates, {"status": "dialogue_context", "keys": []}, available=None)
    assert text == "试用\n\n" + METHOD and receipt["version"] == 1 and "matches" not in receipt


def test_failed_ordinary_planning_never_calls_review_without_a_draft(tmp_path):
    class FailedPlanner(Workshop):
        def chat(self, messages, **options):
            assert "candidates" in task_payload(messages)
            return json.dumps({"tasks": []})

    writer = FailedPlanner()
    runtime = engine.Workflow(tmp_path / "out", create(tmp_path, guided=True), tmp_path, generator=writer)
    state = runtime.execute()
    assert state["status"] == "needs_attention", state.get("error")
    assert not writer.reviews
    for row in engine.read_json(runtime.path / "artifacts" / "sft.records.json"):
        assert row["reason"] == "qa_director_plan_invalid_after_repair"
        assert row["review_repair"]["assessment"] == "not_performed_terminal_generation"
