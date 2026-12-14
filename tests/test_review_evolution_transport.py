"""One strict review submission, without model-generated JSON envelopes."""
import json
from types import SimpleNamespace

import pytest

from lib.contexts.models.contracts import ModelJSONError
from lib.contexts.review.infrastructure.review_evolution_request import request_review_evolution
from lib.domain.workflow_node_prompts import snapshot_node_prompts
from lib.prompts import get, render


def _quality():
    return {"keep": True, "grounded": True, "reasoning_valid": True, "correctness": 5,
        "scores": {key: 5 for key in ("correctness", "reasoning", "grounding", "instruction", "safety")},
        "reason": "The answer respects the visible evidence."}


def test_review_and_evolution_share_one_strict_tool_turn(monkeypatch):
    from lib.bootstrap import review_evolution
    calls = []
    expected = {"verdict": _quality(), "task_notes": [],
        "memory_proposal": {"status": "no_update", "memory_items": []}}
    raw = {**{key: value for key, value in _quality().items() if key != "scores"},
        **_quality()["scores"], "task_notes": [], "memory_status": "no_update", "memory_items": []}

    def submit(*args, **kwargs):
        calls.append((args, kwargs))
        return {"assistant": {"role": "assistant", "content": "", "tool_calls": [{"id": "review-1",
            "type": "function", "function": {"name": "submit_review_evolution", "arguments": json.dumps(raw)}}]},
            "response_details": {"receipt": "actual-tool-turn"}}

    monkeypatch.setattr(review_evolution, "review_evolution_tool_transport",
        lambda runtime: SimpleNamespace(prepared_tool_turn=submit))
    runtime = SimpleNamespace(prompt_text=lambda *args, **kwargs: "You are the reviewer.")
    parsed, original, details = request_review_evolution(runtime, ["review"], "generation", {"candidate": "draft"})
    assert parsed == expected
    assert original == raw
    assert details == {"receipt": "actual-tool-turn"}
    assert len(calls) == 1
    args, options = calls[0]
    assert options == {"model_stage": "review", "strict": True, "capture_details": True}
    assert [message["role"] for message in args[2]] == ["system", "user"]
    schema = args[3][0]["function"]["parameters"]
    assert schema["additionalProperties"] is False
    assert schema["properties"]["memory_items"]["items"]["type"] == "object"
    assert not {"verdict", "scores", "memory_proposal"}.intersection(schema["properties"])
    def supported_subset(value):
        if isinstance(value, dict):
            assert not {"minLength", "maxLength", "minItems", "maxItems"}.intersection(value)
            for item in value.values():
                supported_subset(item)
        elif isinstance(value, list):
            for item in value:
                supported_subset(item)
    supported_subset(schema)


def test_invalid_review_submission_is_not_retried(monkeypatch):
    from lib.bootstrap import review_evolution
    calls = []

    def submit(*args, **kwargs):
        calls.append(args)
        return {"assistant": {"role": "assistant", "content": "unfinished prose", "tool_calls": []}}

    monkeypatch.setattr(review_evolution, "review_evolution_tool_transport",
        lambda runtime: SimpleNamespace(prepared_tool_turn=submit))
    runtime = SimpleNamespace(prompt_text=lambda *args, **kwargs: "You are the reviewer.")
    with pytest.raises(ModelJSONError) as caught:
        request_review_evolution(runtime, ["review"], "generation", {"candidate": "draft"})
    assert caught.value.attempts == 1
    assert len(calls) == 1


def test_new_review_protocol_does_not_upgrade_unflagged_frozen_templates():
    legacy = snapshot_node_prompts(None, recipe_version=42, review_advisory_policy_version=1)
    current = snapshot_node_prompts(None, recipe_version=42, review_advisory_policy_version=1, native_sft_review_evolution_version=1)
    assert legacy["review"]["workflow.review_score"] == render(get("workflow.review_score", version="1.28.0"))
    assert current["review"]["workflow.review_score"] == render(get("workflow.review_score", version="1.29.0"))


@pytest.mark.parametrize("stage", ["sft", "multiturn"])
def test_native_reviewer_learns_in_one_call_without_mixing_practice_into_evidence(tmp_path, stage):
    from lib.contexts.review.infrastructure.advisory_review import review_once
    from lib.infrastructure import training_workflow as engine

    output = tmp_path / "output"
    source = tmp_path / "catalog.txt"
    source.write_text("图册共收录十二幅作品。", encoding="utf8")
    settings = dict(sources=[source], targets=["sft", "multiturn"], native_answer_examples=True,
        node_generation={key: {"enabled": True, "answer_mode": "native_joint"} for key in ("sft", "multiturn")},
        qa_director={"enabled": True, "learning_goal": "knowledge_application"},
        package_review={"enabled": False}, review_repair={"mode": "auto", "max_rounds": 0})
    run = engine.create_run(output, **settings)
    custom = engine.create_run(output, **settings, node_prompts={"review": {"workflow.review_score": "Private rubric"}})
    assert "native_review_examples" not in engine.read_json(engine.run_path(output, custom) / "recipe.json")
    calls = []

    class Reviewer:
        model = "offline-reviewer"
        api_format = "chat"
        model_info = {"tools": True}
        usage = {}

        def tool_turn(self, messages, tools, **kwargs):
            calls.append(messages)
            assert kwargs["strict"] and kwargs["retries"] == 1
            raw = _quality()
            if stage == "sft":
                raw.update(task_notes=[], memory_status="no_update", memory_items=[])
            raw.update(raw.pop("scores"))
            name = "submit_review_evolution" if stage == "sft" else "submit_dialogue_review"
            assert tools[0]["function"]["name"] == name
            assert set(tools[0]["function"]["parameters"]["required"]) == set(raw)
            return {"role": "assistant", "content": "", "tool_calls": [{"id": "r", "type": "function",
                "function": {"name": name, "arguments": json.dumps(raw)}}]}

    row = {"messages": [{"role": "user", "content": "共有几幅？"},
                        {"role": "assistant", "content": "十二幅。", "reasoning_content": "图册合计十二幅。"}]}
    for _ in range(2):
        runtime = engine.Workflow(output, run, tmp_path, generator=Reviewer())
        runtime.stage = "review"
        observed = review_once(runtime, stage, row, {"text": source.read_text(encoding="utf8")}, "")
        assert observed["status"] == "observed"
    messages, = calls
    practice_count = 4 if stage == "sft" else 3
    assert [m["role"] for m in messages] == ["system"] + ["user", "assistant", "tool"] * practice_count + ["system", "user"]
    from lib.contexts.review.contracts import parse_review_evolution_submission
    for assistant, response in zip(messages[2:-2:3], messages[3:-2:3]):
        call, = assistant["tool_calls"]
        assert response["tool_call_id"] == call["id"] and not assistant["content"]
        sample = json.loads(call["function"]["arguments"])
        if stage == "sft":
            parse_review_evolution_submission(sample)
        else:
            from lib.domain.workflow_quality import verdict
            assert verdict(sample)["reason"]
    assert runtime.recipe["native_review_examples"]["version"] == 6
    practice = runtime.recipe["native_review_examples" if stage == "sft" else "dialogue_review_examples"]["pairs"][0][0]
    assert messages[1]["content"] == practice
    assert practice not in messages[-1]["content"] and practice not in str(observed)
    delivered = json.loads(messages[-1]["content"])["candidate"]["messages"]
    assert delivered == row["messages"]
    if stage == "sft":
        assert list(delivered[-1])[-1] == "content"
    else:
        assert "submit_review_evolution" not in str(messages)


def test_bad_provider_tool_arguments_keep_original_failure_details(monkeypatch):
    from lib.bootstrap import review_evolution
    calls = []
    raw = {"incomplete_response": {"status": "incomplete", "details": {
        "strict_tool_response": {"tool_calls": [{"arguments": "{bad arguments}"}]}}}}

    def submit(*args, **kwargs):
        calls.append(args)
        error = ValueError("invalid_model_tool_arguments")
        error.response_details = raw
        raise error

    monkeypatch.setattr(review_evolution, "review_evolution_tool_transport",
        lambda runtime: SimpleNamespace(prepared_tool_turn=submit))
    runtime = SimpleNamespace(prompt_text=lambda *args, **kwargs: "You are the reviewer.")
    with pytest.raises(ModelJSONError) as caught:
        request_review_evolution(runtime, ["review"], "generation", {"candidate": "draft"})
    assert caught.value.response_details == raw
    assert caught.value.attempts == len(calls) == 1
