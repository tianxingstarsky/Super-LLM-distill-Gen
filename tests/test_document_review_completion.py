"""A blank document review reason may be supplied once, without a new vote."""
from copy import deepcopy
import json

import pytest

from lib.contexts.review.contracts import guided_release_valid
from lib.contexts.workflows.contracts import training_record
from test_author_experience import Workshop, create, engine
from test_guided_review import grade


@pytest.fixture(scope="session", autouse=True)
def mock_llm_server():
    yield


@pytest.mark.parametrize("case", ["blank", "omitted", "changed_vote", "declined", "no_vote", "overflow"])
def test_document_reason_completion_preserves_vote_and_receipt(tmp_path, case):
    reason = "答复保留了先断电再检查的顺序。"
    submitted = grade(True, reason="", checks=[
        dict(premise="U1.1", inference="R1.1", claim="A1.1", test="断电在检查之前。")])
    if case == "omitted":
        del submitted["reason"]
    if case == "no_vote":
        del submitted["keep"]
    patch = {"reason": "" if case == "declined" else reason}
    if case == "changed_vote":
        patch["keep"] = False

    class Reviewer(Workshop):
        completions = 0

        def tool_turn(self, messages, tools, **options):
            tool = tools[0]["function"]
            if tool["name"] == "complete_review_fields":
                self.completions += 1
                assert len(tools) == 1 and tool["parameters"]["required"] == ["reason"]
                assert messages[:-2] == self.reviews[0]
                assert messages[-2]["tool_calls"][0]["id"] == messages[-1]["tool_call_id"] == "vote"
                assert json.loads(messages[-2]["tool_calls"][0]["function"]["arguments"]) == submitted
                if case == "overflow":
                    raise ValueError("model_context_window_exceeded")
                body, identifier = patch, "reason"
            elif self.reviews:
                return super().tool_turn(messages, tools, **options)
            else:
                assert tool["name"] == "submit_guided_review"
                self.reviews.append(deepcopy(messages))
                body, identifier = submitted, "vote"
            return {"role": "assistant", "content": "", "tool_calls": [
                {"id": identifier, "type": "function", "function": {
                    "name": tool["name"], "arguments": json.dumps(body)}}]}

    writer = Reviewer()
    run = create(tmp_path, guided=True, production=True, document_tools=True, enabled=False)
    runtime = engine.Workflow(tmp_path / "out", run, tmp_path, generator=writer)
    state = runtime.execute()
    success = case in ("blank", "omitted")
    assert state["status"] == ("completed" if success else "needs_attention"), state.get("error")
    row, *_ = engine.read_json(runtime.path / "artifacts/sft.records.json")
    assert len(writer.reviews) == 2 and writer.completions == (0 if case == "no_vote" else 1)
    observed = row["reviewed_first_draft"]["observation"]
    details = observed["response_details"]
    history = details["document_tool_history"]
    assert json.loads(history[0]["tool_calls"][0]["function"]["arguments"]) == submitted
    if case == "no_vote":
        assert "field_completion" not in details
    else:
        assert details["field_completion"]["submitted"] == submitted
        assert history[1] == details["field_completion"]["feedback"]
    if success:
        assert observed["raw_response"] == {**submitted, **patch}
        assert guided_release_valid(row, training_record("sft", row), runtime.recipe["review_repair"])
    else:
        assert row["semantic_status"] == "not_assessed"
        assert row["messages"] == row["reviewed_first_draft"]["record"]["messages"]
        assert observed["status"] == ("unavailable" if case == "overflow" else "invalid")
