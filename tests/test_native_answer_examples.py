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


def test_opt_in_rejects_nonboolean_and_skips_custom_author_templates(tmp_path):
    with pytest.raises(ValueError, match="invalid_native_answer_examples"):
        create(tmp_path, "sft", native_answer_examples=1)
    custom = "只使用我保存的模板。"
    rid = create(tmp_path, "sft", native_answer_examples=True,
        node_prompts={"sft": {"workflow.cot_native_joint": custom}})
    recipe = engine.read_json(engine.run_path(tmp_path, rid) / "recipe.json")
    assert "native_answer_examples_version" not in recipe
    assert recipe["node_prompt_templates"]["sft"]["workflow.cot_native_joint"] == custom


def test_routed_reading_keeps_private_source_out_and_does_not_teach_a_replacement(tmp_path):
    rid = create(tmp_path, "sft", native_answer_examples=True,
        qa_director={"enabled": True, "learning_goal": "mixed",
            "learning_goal_mix": {"version": 1, "document_reading_probability": 1.0}})
    recipe = engine.read_json(engine.run_path(tmp_path, rid) / "recipe.json")
    unit = directed_source()
    excerpt = unit["text"]
    unit["text"] += "这段额外材料只在全文中可见。"
    unit["qa_contract"].update(id=unit["id"], visible_context=excerpt, learning_goal="document_reading",
        learning_goal_routing=learning_goal_route(recipe, unit["id"], reading_material_available=True))
    port = MemoryGenerationPort([{"answer": ANSWER, "reasoning": REASONING}] * 2)
    row, = GenerateDirectedSft(port, recipe).execute(unit)
    assert row["status"] == "eligible" and row["provided_source_context"]["scope"] == "learner_excerpt_only"
    task = port.calls[0][3]
    sent = native_cot_messages("Read the excerpt.", task, "")
    assert "这段额外材料" not in str(sent) and str(sent).count(excerpt) == 1
    assert [message["content"] for message in sent[1:7:2]] == [
        pair[0] for pair in recipe["native_answer_examples"]["document_reading"]]
    assert sent[8:] == task["prompt"] == row["question"]
    generate_native_turn(port, recipe, stage="sft", unit=unit, messages=row["question"],
        style={}, source_text=unit["text"], source_scope="prepared_source", instruction="重新核对条件。")
    assert "native_answer_examples" not in port.calls[-1][3]


def test_multiturn_examples_are_private_to_each_answer_and_restore_from_checkpoints(tmp_path):
    rid = create(tmp_path, "multiturn", native_answer_examples=True,
        qa_director={"enabled": True, "planning_mode": "adaptive", "learning_goal": "knowledge_application"})
    item, _ = parent_and_recipe()
    unit = item["record"]["source_context"]
    unit["qa_contract"]["visible_context"] = ""
    requests, assessments, followups = [], [], []

    class Author:
        reasoning = {"mode": "enabled"}

        def chat(self, messages, **options):
            requests.append(deepcopy(messages))
            options["response_details"].update(api_format="chat", reasoning_content="Check what is available first.")
            return "Try one sample page." if len(requests) == 1 else "Use a prepared passage as a fallback."

    def next_question(source, messages, state, **kwargs):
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
    assert len(followups) == 1 and requests[1][8:-1] == followups[0]
    assert requests[1][-1] == {"role": "user", "content": "What if extraction fails?"}
    first = next(message for message in row["messages"] if message["role"] == "assistant")
    assert requests[1][-2]["content"] == first["content"]
    assert "reasoning_content" not in requests[1][-2]
    assert first["reasoning_content"] == "Check what is available first."
    assert requests[0][1:8] == requests[1][1:8]
    assert row["turn_reviews"][0]["native_generation"]["author_session_sha256"]
    for message in requests[0][1:7]:
        assert message["content"] not in str((row, assessments, followups))
    assert run() == row and len(requests) == 2
