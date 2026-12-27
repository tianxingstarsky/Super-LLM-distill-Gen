"""Only production draft authors see independent teaching turns."""
from copy import deepcopy

import pytest

from lib.contexts.workflows.application.generate_directed_sft import GenerateDirectedSft
from lib.contexts.workflows.application.native_generation import generate_native_turn
from lib.contexts.workflows.domain.qa_learning_goal_routing import learning_goal_route
from lib.contexts.workflows.infrastructure.native_cot_messages import native_cot_messages
from lib.infrastructure import training_workflow as engine
from test_generation_node_use_cases import ANSWER, REASONING, MemoryGenerationPort, directed_source, score
from test_native_dialogue_continuation import parent_and_recipe


@pytest.fixture(scope="session", autouse=True)
def mock_llm_server():
    yield  # Model requests in this module terminate at an injected port.


def create(tmp_path, stage, **options):
    return engine.create_run(tmp_path, brief="处理实际问题。", targets=[stage], conversation_turns=2,
        node_generation={stage: {"enabled": True, "answer_mode": "native_joint"}}, **options)


def test_edited_profile_reaches_only_its_role_and_new_jobs(tmp_path, monkeypatch):
    from lib.contexts.workflows.contracts import training_record
    from lib.contexts.workflows.infrastructure.context_tuning import load_context_tuning

    profile = load_context_tuning()
    selected = tmp_path / "practice.yaml"
    monkeypatch.setenv("DATAFORGE_CONTEXT_PROFILE", str(selected))
    profile.name = "trial"
    profile.review.opening = "独立判断原文是否支持这句话。"

    def start(revision, phrase):
        profile.revision = revision
        profile.author.sft.document_reading = [(phrase, "先核对时间范围。")]
        selected.write_text(profile.model_dump_json(exclude_none=True), encoding="utf-8")
        return create(tmp_path, "sft", native_answer_examples=True,
                      qa_director={"enabled": True, "learning_goal": "document_reading"},
                      review_repair={"mode": "auto", "max_rounds": 0})

    first = start(1, "去年到现在，变了多少？")
    second = start(2, "只看上个季度呢？")
    selected.unlink()
    old, new = [engine.Workflow(tmp_path, rid, tmp_path, generator=object()).recipe for rid in (first, second)]
    assert old["context_tuning"]["revision"] == 1 and new["context_tuning"] == profile.receipt()
    assert old["context_tuning"]["sha256"] != new["context_tuning"]["sha256"]
    assert new["native_answer_examples"]["sft"]["document_reading"][0][0] == "只看上个季度呢？"
    assert old["native_review_examples"]["opening"] == profile.review.opening
    unit = directed_source()
    unit["qa_contract"].update(id=unit["id"], visible_context=unit["text"],
                               learning_goal="document_reading", qa_type="grounded")
    port = MemoryGenerationPort([{"answer": ANSWER, "reasoning": REASONING}])
    row, = GenerateDirectedSft(port, old).execute(unit)
    messages = native_cot_messages("Read the excerpt.", port.calls[0][3], "")
    assert messages[1] == {"role": "user", "content": "去年到现在，变了多少？"}
    assert profile.review.opening not in str(messages)
    assert messages[1]["content"] not in str(training_record("sft", row))


def test_bad_example_is_reported_before_creating_a_run(tmp_path, monkeypatch):
    from lib.contexts.workflows.infrastructure.context_tuning import load_context_tuning

    profile = load_context_tuning()
    selected = tmp_path / "practice.yaml"
    monkeypatch.setenv("DATAFORGE_CONTEXT_PROFILE", str(selected))
    selected.write_text("name: first\nname: second\n", encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate key at line 2"):
        load_context_tuning()
    profile.reading_editor.practice[0].turns[0][2].pop("practice")
    selected.write_text(profile.model_dump_json(exclude_none=True), encoding="utf-8")
    with pytest.raises(ValueError, match=r"reading_editor.practice\[0\].turns\[0\]"):
        create(tmp_path, "sft", native_answer_examples=True)
    assert not list(tmp_path.rglob("recipe.json"))
    create(tmp_path, "sft", native_answer_examples=False)


def test_specialty_replaces_whole_sections_and_tracks_the_base_file(tmp_path, monkeypatch):
    from lib.contexts.workflows.infrastructure import context_tuning

    normal = context_tuning.load_context_tuning(context_tuning.DEFAULT_PROFILE)
    monkeypatch.setattr(context_tuning, "CONFIG_DIR", tmp_path)
    base = tmp_path / f"{normal.name}.yaml"
    variant = tmp_path / "test.yaml"
    variant.write_text(f"extends: {normal.name}\nschema_version: 1\nname: test\nrevision: 1\n"
                       "preservation: [[保留哪一句？, 已核实的那句。]]\n", encoding="utf-8")
    base.write_text(normal.model_dump_json(exclude_none=True), encoding="utf-8")
    first = context_tuning.load_context_tuning(variant)
    assert first.preservation == [("保留哪一句？", "已核实的那句。")]
    normal.review.opening = "单独核对。"
    base.write_text(normal.model_dump_json(exclude_none=True), encoding="utf-8")
    second = context_tuning.load_context_tuning(variant)
    assert second.review.opening == normal.review.opening
    assert first.receipt() != second.receipt()
    variant.write_text("extends: ../other.yaml\n", encoding="utf-8")
    with pytest.raises(ValueError, match="extends must name"):
        context_tuning.load_context_tuning(variant)


def test_legal_reading_freezes_the_actual_role_prompts_and_preserves_overrides(tmp_path, monkeypatch):
    from lib.contexts.workflows.infrastructure.context_tuning import load_context_tuning
    from lib.domain.workflow_qa_director import DEFAULT_ANSWER_RULES

    source = tmp_path / "notice.txt"
    source.write_text("本案于五月立案，六月开庭。", encoding="utf-8")
    monkeypatch.setenv("DATAFORGE_CONTEXT_PROFILE", "qwen4-law")
    monkeypatch.setenv("DATAFORGE_READING_WRITER", "adaptive")
    profile = load_context_tuning()
    guidance = profile.reading_guidance

    def start(**rules):
        return engine.create_run(tmp_path, sources=[source], brief="/goal +cite 解释文书记载",
            targets=["sft", "multiturn"], conversation_turns=2, native_answer_examples=True,
            qa_director={"enabled": True, "learning_goal": "document_reading", **rules},
            review_repair={"mode": "auto", "guided_rounds": 2})

    law = start()
    custom = start(answer_rules="按用户要求列出日程。")
    monkeypatch.delenv("DATAFORGE_CONTEXT_PROFILE")
    normal = start()
    recipe, personal, baseline = [engine.read_json(engine.run_path(tmp_path, rid) / "recipe.json")
                                  for rid in (law, custom, normal)]
    assert recipe["context_tuning"] == profile.receipt()
    assert recipe["qa_director"]["answer_rules"] == guidance.answer_rules
    assert personal["qa_director"]["answer_rules"] == "按用户要求列出日程。"
    assert personal["qa_director"]["question_rules"] == guidance.question_rules
    assert baseline["qa_director"]["answer_rules"] == DEFAULT_ANSWER_RULES
    goal = recipe["production_lead"]["goal"]
    assert guidance.planner in goal["director"]
    reading = goal["reading_composition"]
    assert guidance.independent_reading in reading["reference_editor"]["independent_reading"]["instruction"]
    assert profile.reading_author.editing[0].text in reading["author_practice"]["turns"][0]["content"]
    assert guidance.independent_reading not in str(baseline)


def test_goal_author_projects_only_the_current_task_without_losing_practice_or_history(tmp_path):
    from lib.bootstrap.workflow_requests import workflow_request_adapter
    from lib.contexts.workflows.domain.model_request import NodeModelRequest
    from lib.prompts.workflow_goal_author import freeze_goal_author

    runtime = engine.Workflow(tmp_path, create(tmp_path, "multiturn"), tmp_path)
    adapter = workflow_request_adapter(runtime, vars(engine))
    practice = [{"role": "user", "content": "例题"}, {"role": "assistant", "content": "示例答复"}]
    prompt = [{"role": "system", "content": "用表格对照。"},
              {"role": "user", "content": "买两件怎么算？"},
              {"role": "assistant", "content": "需要知道单价。"},
              {"role": "user", "content": "每件十元，改买三件。"}]
    task = {"prompt": prompt, "source": {"text": "会员可打八折。"},
            "native_answer_examples": {"opening": "先前练习", "turns": practice}}
    request = NodeModelRequest([], "generation", "workflow.cot_native_joint", task,
                               prompt_stage="multiturn", instruction="附上普通价。")
    legacy = adapter.messages(None, request)
    guidance = freeze_goal_author()
    runtime.recipe["production_lead"] = {"goal": {"author": guidance}}
    current = adapter.messages(None, request)
    assert current[1:] == legacy[1:] == [*practice, *prompt]
    system = current[0]["content"]
    assert len(system) < len(legacy[0]["content"])
    assert all(t in system for t in ("会员可打八折。", "附上普通价。", guidance["followup"]))
    personal = "我的回答模板。"
    assert native_cot_messages(personal, task, "", goal_author=guidance) == native_cot_messages(personal, task, "")
    reading = {"prompt": [{"role": "user", "content": "Source material:\nExcerpt.\n\nUser message:\nExplain using only this passage."}],
               "source": {"text": "PRIVATE PAPER"}}
    scoped = adapter.messages(None, NodeModelRequest([], "generation", "workflow.cot_native_joint",
                                                   reading, prompt_stage="multiturn"))
    assert "PRIVATE PAPER" not in str(scoped)
    assert guidance["excerpt"] in scoped[0]["content"] and guidance["followup"] not in scoped[0]["content"]


def test_opt_in_rejects_nonboolean_and_skips_custom_author_templates(tmp_path):
    with pytest.raises(ValueError, match="invalid_native_answer_examples"):
        create(tmp_path, "sft", native_answer_examples=1)
    custom = "只使用我保存的模板。"
    rid = create(tmp_path, "sft", native_answer_examples=True,
        node_prompts={"sft": {"workflow.cot_native_joint": custom}})
    recipe = engine.read_json(engine.run_path(tmp_path, rid) / "recipe.json")
    assert "native_answer_examples_version" not in recipe
    assert "structured_answer_examples" not in recipe
    assert recipe["node_prompt_templates"]["sft"]["workflow.cot_native_joint"] == custom


def test_open_revision_switches_practice_only_for_the_earlier_author(tmp_path):
    from lib.contexts.workflows.domain.native_answer_examples import dialogue_revision_recipe, draft_examples

    rid = create(tmp_path, "multiturn", native_answer_examples=True, open_qa_facts="只能确认营业时间。",
        qa_director={"enabled": True}, review_repair={"mode": "auto", "guided_rounds": 2})
    frozen = engine.read_json(engine.run_path(tmp_path, rid) / "recipe.json")
    def questions(recipe):
        examples = draft_examples(recipe, "multiturn", {"learning_goal": "knowledge_application"})
        return [m["content"] for m in examples["turns"] if m["role"] == "user"]
    ordinary = questions(frozen)
    prior = dialogue_revision_recipe(frozen, {"reconsider": "原稿里自行增加了时间。"})
    assert questions(prior) != ordinary and "值班电话" in str(questions(prior))
    assert len(questions(prior)) == len(ordinary)
    assert "原稿里自行增加" not in str(questions(prior))
    assert questions(dialogue_revision_recipe(frozen, {"guidance": ["重看时间"]})) == ordinary
    assert questions(frozen) == ordinary


@pytest.mark.parametrize("version", [2, 3])
def test_reading_batch_teaches_valid_line_lists_without_polluting_followups(tmp_path, monkeypatch, version):
    import json
    from lib.bootstrap.workflow_requests import workflow_request_adapter
    from lib.contexts.workflows.domain.model_request import NodeModelRequest
    from lib.contexts.workflows.domain.generation import learner_prompt
    from lib.domain.source_line_ranges import number_source_material
    from lib.domain.workflow_qa_director import bind_director_selection, validate_director_task
    from lib.infrastructure.workflow_source_context import _pack_payload

    if version == 2:
        monkeypatch.setattr("lib.prompts.workflow_director_selection.freeze_director_selection", lambda recipe: None)
    source = tmp_path / "notice.txt"
    text = "接听时间为早八点到晚六点。"
    source.write_text(text, encoding="utf-8")
    pack = _pack_payload([number_source_material({"id": "notice", "text": text,
        "cleaning_status": "accepted", "cleaned_text_sha256": engine.digest(text)})])
    rid = engine.create_run(tmp_path, sources=[source], targets=["sft"], native_answer_examples=True,
                            qa_director={"enabled": True, "learning_goal": "document_reading"})
    runtime = engine.Workflow(tmp_path, rid, tmp_path)
    practice = runtime.recipe["reading_design_practice"]
    assert practice["version"] == version
    assert runtime.recipe.get("director_line_selection_version") == (1 if version == 3 else None)
    adapter = workflow_request_adapter(runtime, vars(engine))
    def prompts(phase):
        data = {"request_phase": phase, "source_line_protocol_version": 1, "learning_goal": "document_reading"}
        if phase == "batch_design":
            data["candidates"] = [{"id": "notice", "source_context_pack": {**pack, "source_line_protocol_version": 1}}]
            if version == 3:
                data["director_line_selection_version"] = 1
        return adapter.messages(None, NodeModelRequest([], "generation", "workflow.qa_director",
            data, prompt_stage="director"))
    messages = prompts("batch_design")
    unrelated = str((prompts("next_turn"), messages[-1]))
    assert practice["opening"] not in unrelated and practice["closing"] not in unrelated
    pairs = [(q, a) for q, a in zip(messages, messages[1:]) if a["role"] == "assistant" and a["content"]]
    assert len(pairs) == len(practice["pairs"]) >= 2
    for question, answer in pairs:
        example = json.loads(question["content"])
        case, = example["candidates"]
        task, = json.loads(answer["content"])["tasks"]
        if version == 3:
            pack, = example["teacher_context_pack"]
            material, = pack["materials"]
            assert case == {"index": 1, "pack_index": pack["pack_index"], "anchor_material_index": 1}
            assert material["material_index"] == pack["pack_index"] == 1
            lines = material["numbered_text"].splitlines()
            text = "\n".join(line.split(": ", 1)[1] for line in lines)
            case = {"id": "private-candidate", "material_id": "private-material"}
            body = number_source_material({"id": case["material_id"], "text": text})
            assert material["numbered_text"] == body["numbered_text"]
            assert material["line_count"] == body["line_count"]
            task = bind_director_selection(task, 1, case, [body])
            assert task["evidence_quotes"] == [text]
        else:
            text = "\n".join(case["lines"])
            body = number_source_material({"id": case["material_id"], "text": text})
        validated = validate_director_task(task, expected_id=case["id"], expected_type="grounded",
            source_text=text, source_materials=[body])
        assert validated["source_line_focus"] == [{"material_id": case["material_id"],
            "start_line": 1, "end_line": body["line_count"], "text": text}]
        assert validated["visible_context"] == text
        assert learner_prompt(validated).count(text) == 1
        assert task["question"] not in unrelated and text.splitlines()[0] not in unrelated


@pytest.mark.parametrize("stage", ["sft", "multiturn"])
def test_json_authors_receive_complete_practice_without_changing_real_dialogue(tmp_path, stage):
    from test_separated_dialogue_generation import config, public_messages, records, run

    state, path, author, questioner, reviewer = run(tmp_path, targets=[stage], conversation_turns=2,
        qa_director=config(learning_goal="knowledge_application"), native_answer_examples=True)
    assert state["status"] == "completed", state.get("error")
    frozen = engine.read_json(path / "recipe.json")["structured_answer_examples"]
    row, = records(path, stage)
    assert frozen["version"] == 4 and len(author.answers) == (2 if stage == "multiturn" else 1)
    pairs = frozen["catalog"][stage]["knowledge_application"]
    for index, sent in enumerate(author.answers):
        assert [m["role"] for m in sent[:8]] == ["system", *["user", "assistant"] * 3, "system"]
        assert [m["content"] for m in sent[1:7]] == [text for pair in pairs for text in pair]
        assert sent[7]["content"] == frozen["catalog"]["closing"]
        history = public_messages(row["messages"][:2 * index + 1])
        assert sent[-len(history):] == history
    assert pairs[0][0] not in str((row, author.plans, author.steps, questioner.calls, reviewer.calls))


def test_knowledge_author_removes_only_private_aside_and_resumes_projection(tmp_path):
    from lib.contexts.workflows.contracts import training_record
    from test_knowledge_reasoning_editor import submission

    rid = create(tmp_path, "sft", native_answer_examples=True,
        qa_director={"enabled": True, "learning_goal": "knowledge_application"},
        review_repair={"mode": "auto", "max_rounds": 0})
    aside = 'I shouldn\'t mention "规则文档" as visible material. Just use the rules directly.'
    original = f"周三的次日是周四。\n{aside}\n第 14 天仍然是周三。"
    unit = directed_source()
    unit.update(text="次日开始计时，借期为 14 天。", family_id="book")
    unit["qa_contract"].update(id=unit["id"], learning_goal="knowledge_application", qa_type="closed_book",
        question="周三借什么时候还？", visible_context="", evidence_quotes=[unit["text"]])
    calls = []

    class Author:
        model, api_format, reasoning = "author", "chat", {"mode": "enabled"}

        def chat(self, messages, **options):
            calls.append("author")
            options["response_details"].update(api_format="chat", reasoning_content=original)
            return "两周后的周三。"

        def tool_turn(self, messages, tools, **options):
            calls.append("edit")
            assert options["strict"] and messages[-2]["reasoning_content"] == original
            assert messages[-1]["role"] == "system"
            import json
            assert json.loads(messages[-1]["content"].splitlines()[-1])[0]["target"] == aside
            return submission("edited", [dict(old_text=aside, new_text="")])

    for _ in range(2):
        runtime = engine.Workflow(tmp_path, rid, tmp_path, generator=Author())
        runtime.stage = "sft"
        row, = runtime.sft(unit)
        assert row["status"] == "eligible" and row["reasoning_origin"] == "knowledge_local_edit"
        assert row["native_generation"]["raw_reasoning_preserved"] is False
        assert row["native_generation"]["knowledge_edit"]["version"] == 2
        assert row["native_generation"]["knowledge_edit"]["original_reasoning"] == original
        assistant = training_record("sft", row)["messages"][-1]
        assert assistant["content"] == "两周后的周三。"
        assert assistant["reasoning_content"] == original.replace(aside, "")
    assert calls == ["author", "edit"]


@pytest.mark.parametrize("mixed", [False, True])
def test_routed_reading_keeps_private_source_out_and_does_not_teach_a_replacement(tmp_path, mixed, monkeypatch):
    from lib.contexts.review.infrastructure import advisory_review
    director = ({"enabled": True, "learning_goal": "mixed",
        "learning_goal_mix": {"version": 1, "document_reading_probability": 1.0}} if mixed else
        {"enabled": True, "learning_goal": "document_reading"})
    rid = create(tmp_path, "sft", native_answer_examples=True, qa_director=director)
    recipe = engine.read_json(engine.run_path(tmp_path, rid) / "recipe.json")
    assert recipe["reading_excerpt_policy_version"] == 1
    unit = directed_source()
    excerpt = unit["text"]
    unit["text"] += "这段额外材料只在全文中可见。"
    unit["qa_contract"].update(id=unit["id"], visible_context=excerpt, learning_goal="document_reading",
        guidance="这段额外材料属于私有引导。", qa_type="grounded")
    if mixed:
        unit["qa_contract"]["learning_goal_routing"] = learning_goal_route(recipe, unit["id"], reading_material_available=True)
    port = MemoryGenerationPort([{"answer": ANSWER, "reasoning": REASONING}] * 2)
    row, = GenerateDirectedSft(port, recipe).execute(unit)
    assert row["status"] == "eligible" and row["provided_source_context"]["scope"] == "learner_excerpt_only"
    task = port.calls[0][3]
    sent = native_cot_messages("Read the excerpt.", task, "")
    assert "这段额外材料" not in str(sent) and str(sent).count(excerpt) == 1
    assert recipe["native_answer_examples_version"] == 4
    assert [message["content"] for message in sent[1:7:2]] == [
        pair[0] for pair in recipe["native_answer_examples"]["sft"]["document_reading"]]
    assert sent[8:] == task["prompt"] == row["question"]
    generate_native_turn(port, recipe, stage="sft", unit=unit, messages=row["question"],
        style={}, source_text=unit["text"], source_scope="prepared_source", instruction="重新核对条件。")
    assert "native_answer_examples" not in port.calls[-1][3]
    assert "这段额外材料" not in str(port.calls[-1][3:])
    assert row["source_context"]["text"] == unit["text"]
    runtime = engine.Workflow(tmp_path, rid, tmp_path, generator=object())
    runtime.stage = "review"
    reviews = []
    monkeypatch.setattr(advisory_review, "request_with_control_suggestions",
        lambda *args, **kwargs: reviews.append(args[4]) or score())
    advisory_review.review_once(runtime, "sft", row, {"text": unit["text"]}, "")
    assert "这段额外材料" not in str(reviews) and reviews[0]["source_evidence"]["teacher_evidence"] == excerpt
    if not mixed:
        from lib.contexts.workflows.contracts import routed_reading_excerpt
        recipe.pop("reading_excerpt_policy_version")
        assert routed_reading_excerpt(recipe, unit["qa_contract"], row["messages"]) is None


@pytest.mark.parametrize("goal", ["knowledge_application", "document_reading"])
def test_multiturn_examples_are_private_to_each_answer_and_restore_from_checkpoints(tmp_path, goal):
    rid = create(tmp_path, "multiturn", native_answer_examples=True,
        qa_director={"enabled": True, "planning_mode": "adaptive", "learning_goal": goal})
    item, _ = parent_and_recipe()
    unit = item["record"]["source_context"]
    unit["qa_contract"]["visible_context"] = ""
    if goal == "document_reading":
        unit.update(kind="document", synthetic=False, text="Prepare a demo. Confidential appendix.")
        unit["qa_contract"].update(visible_context="Prepare a demo.", learning_goal=goal, qa_type="grounded",
            dialogue_design={"user_intent": "Confidential appendix."}, guidance="Confidential appendix.")
    requests, assessments, followups = [], [], []

    class Author:
        reasoning = {"mode": "enabled"}

        def chat(self, messages, **options):
            requests.append(deepcopy(messages))
            options["response_details"].update(api_format="chat", reasoning_content="Check what is available first.")
            return "Try one sample page." if len(requests) == 1 else "Use a prepared passage as a fallback."

    def next_question(source, messages, state, **kwargs):
        if goal == "document_reading":
            assert source["text"] == "Prepare a demo." and "Confidential" not in str((source, messages, state))
        followups.append(deepcopy(messages))
        return {"continue": True, "user_message": "What if extraction fails?",
            "reason": "Check the fallback.", "dialogue_state": state}

    def run():
        workflow = engine.Workflow(tmp_path, rid, tmp_path, generator=Author())
        workflow.stage = "multiturn"
        workflow.next_dialogue_step = next_question
        workflow.judge_answer = lambda key, context, answer, **kw: assessments.append((context, answer)) or score()
        workflow.qa_contract_check = lambda *a, **kw: {"keep": True, "adherence": 5}
        workflow.style_check = workflow.qa_contract_check
        row, = workflow.multiturn(unit)
        return row

    row = run()
    assert row["status"] == "eligible" and row["turn_count"] == 2
    assert len(requests) == 2 and len(assessments) == 3
    if goal == "document_reading":
        assert "Confidential" not in str((requests, assessments))
        assert "Confidential" in row["qa_contract"]["guidance"]
    assert len(followups) == 1 and requests[1][8:-1] == followups[0]
    assert requests[1][-1] == {"role": "user", "content": "What if extraction fails?"}
    first = next(message for message in row["messages"] if message["role"] == "assistant")
    assert requests[1][-2]["content"] == first["content"]
    assert "reasoning_content" not in requests[1][-2]
    assert first["reasoning_content"] == "Check what is available first."
    assert requests[0][1:8] == requests[1][1:8]
    assert row["turn_reviews"][0]["native_generation"]["author_session_sha256"]
    from lib.contexts.workflows.infrastructure.dialogue_adapter import CheckpointedDialogueAdapter
    adapter = CheckpointedDialogueAdapter(engine.Workflow(tmp_path, rid, tmp_path, generator=Author()),
                                          model_stage="multiturn")
    turn = row["turn_reviews"][0]
    session = adapter.recover_edit_session(turn["reasoning_call"], turn["native_generation"]["author_session_sha256"])
    assert session["messages"] == requests[0]
    assert adapter.recover_edit_session(turn["reasoning_call"], "0" * 64) is None
    for message in requests[0][1:7]:
        assert message["content"] not in str((row, assessments, followups))
    assert run() == row and len(requests) == 2
