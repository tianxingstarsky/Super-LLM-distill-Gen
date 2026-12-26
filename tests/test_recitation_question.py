"""Exercise the director's real SDK, accounting and checkpoint paths offline."""
import json

import pytest

from lib.contexts.models.contracts import ModelStreamError
from lib.contexts.workflows.infrastructure.recitation_question import ask_recitation_question
from lib.infrastructure.training_workflow import TrainingWorkflowRuntime
from lib.infrastructure.workflow_store import read_json, run_path
from lib.io_utils import atomic_json
from model_streaming_fixtures import fixture, sdk_client, sse_response, unfinished


MESSAGES = [{"role": "system", "content": "Write one question."}, {"role": "user", "content": "Source."}]


def _runtime(tmp_path, role, client):
    run_id = "a" * 32
    path = run_path(tmp_path, run_id)
    binding = {"model": client.model, "max_output_tokens": 512, "reasoning": client.reasoning}
    atomic_json(path / "recipe.json", {"node_models": {"director": {role: binding}}})
    atomic_json(path / "state.json", {"usage": {}, "events": []})
    runtime = TrainingWorkflowRuntime(tmp_path, run_id, tmp_path,
        generator=client if role == "generation" else object(),
        questioner=client if role == "question" else object())
    runtime.stage = "package"
    return runtime


@pytest.mark.parametrize("role", ["question", "generation"])
def test_recitation_is_plain_text_and_disables_thinking_for_only_one_request(tmp_path, role):
    sent = []
    def handle(request):
        sent.append(json.loads(request.content))
        return sse_response(fixture("chat"))

    client = sdk_client("chat", handle)
    client.model = "Qwen4-Local"
    client.base_url = "http://127.0.0.1:8080/v1"
    # Do not let a developer's running Strata server answer this fixture's capability probe.
    client._strata_output = {}
    client.reasoning = {"mode": "enabled", "effort": "high"}
    runtime = _runtime(tmp_path, role, client)
    try:
        for _ in range(2):
            assert ask_recitation_question(runtime, key="abc", messages=MESSAGES) == '{"answer":"ok"}'
    finally:
        client.client.close()
    assert len(sent) == 1
    assert sent[0]["messages"] == MESSAGES and sent[0]["max_tokens"] == 512
    assert sent[0]["chat_template_kwargs"] == {"enable_thinking": False}
    assert not {"thinking", "reasoning_effort", "response_format", "tools"} & sent[0].keys()
    assert client.reasoning == {"mode": "enabled", "effort": "high"} and client.model_info == {}
    assert runtime.state["usage"] == {role: {"calls": 1, "prompt_tokens": 17, "completion_tokens": 8}}
    assert [e["kind"] for e in runtime.state["events"]] == ["model_started", "model_finished"]
    stream = read_json(next((runtime.path / "streams").glob("*.completed.json")))
    assert stream["role"] == "question" and stream["stage"] == "package"
    assert (runtime.path / "checkpoints" / "package" / (stream["checkpoint"] + ".json")).exists()


@pytest.mark.parametrize("interrupted", [False, True])
def test_recitation_does_not_retry_or_substitute_reasoning(tmp_path, interrupted):
    sent = []
    def handle(request):
        sent.append(json.loads(request.content))
        data = unfinished("chat") if interrupted else fixture("chat").replace(b'"content":', b'"reasoning_content":')
        return sse_response(data)

    client = sdk_client("chat", handle)
    client.model_info = {"reasoning_format": "deepseek"}
    runtime = _runtime(tmp_path, "question", client)
    try:
        with pytest.raises(ModelStreamError if interrupted else ValueError) as exc:
            ask_recitation_question(runtime, key="abc", messages=MESSAGES)
    finally:
        client.client.close()
    assert str(exc.value) == ("model_stream_incomplete" if interrupted else "model_visible_output_missing")
    assert len(sent) == 1 and sent[0]["thinking"] == {"type": "disabled"}
    assert list((runtime.path / "streams").glob("*.interrupted.json"))
    assert not list((runtime.path / "checkpoints").rglob("*.json"))
