"""Production supervision must run before the next author and reuse its receipts."""
import json
import pytest

from lib.contexts.workflows.domain.production_lead import arithmetic_leads
from lib.contexts.workflows.application.production_lead import LeadProduction
from lib.infrastructure import training_workflow as engine
from test_guided_review import grade
from test_separated_dialogue_generation import (
    FIRST_ANSWER, FOLLOWUP_ANSWER, FOLLOWUP_QUESTION, DirectorResponder, config, make_run, records, task_payload,
)


@pytest.fixture(scope="session", autouse=True)
def mock_llm_server():
    yield  # The director, authors and reviewers are injected.


class Workshop(DirectorResponder):
    def __init__(self):
        super().__init__()
        self.reviews, self.drafts = [], []

    def chat(self, messages, **options):
        body = task_payload(messages) or {}
        if body.get("assessment") == "single_pass_preference":
            from test_contrastive_preference import grade as quality
            self.reviews.append(body)
            labels = {label: ("8 * 7 = 54" not in str(body["candidate"][label])) for label in "AB"}
            assert sorted(labels.values()) == [False, True]
            return json.dumps({**{key: quality(5 if win else 1) for key, win in labels.items()},
                "preferred": next(k for k, win in labels.items() if win), "contrast": None, "reason": "核对乘积。"})
        if body.get("assessment") in {"guided_review", "answer_delivery"}:
            self.reviews.append(body)
            turns = body["candidate"]["turns"]
            if body["assessment"] == "answer_delivery":
                assert "production_context" not in body
                return json.dumps(dict(checks=[dict(turn=t["turn"], ok=True, quote=f'A{t["turn"]}.1',
                    test="操作卡包含断电顺序。") for t in turns], anchor="", retain="", guidance=""))
            if len(self.reviews) == 1:
                return json.dumps(grade(False, anchor=self.source_quote, defect="8 * 7 = 54",
                    task_notes=["核对乘积，并保留操作卡的断电顺序。"]))
            return json.dumps(grade(True, checks=[
                dict(premise=f"U{i}.1", inference=f"R{i}.1", claim=f"A{i}.1", test="已按要求交付。")
                for i in range(1, len(turns) + 1)]))
        if not body and "response_details" in options and messages[-1]["role"] == "user":
            self.drafts.append(messages)
            options["response_details"].update(api_format="chat", reasoning_content="要在检查前断电。")
            if messages[-1]["content"] == FOLLOWUP_QUESTION:
                return FOLLOWUP_ANSWER
            return FIRST_ANSWER + ("8 * 7 = 54." if len(self.drafts) == 1 else "")
        return super().chat(messages, **options)


@pytest.mark.parametrize("production", [False, True])
def test_director_handles_defect_before_other_author_and_replays_only_committed_work(tmp_path, production):
    writer = Workshop()
    targets = ["sft", "multiturn"]
    runtime, _, questioner, jev = make_run(tmp_path, writer=writer, targets=targets, conversation_turns=2,
        qa_director=config(learning_goal="knowledge_application"),
        node_generation={t: dict(enabled=True, answer_mode="native_joint") for t in targets},
        review_repair={"mode": "auto", "guided_rounds": 1},
        production={"goals": {t: 1 for t in targets}, "round_size": 1} if production else None)
    path = runtime.path
    event = runtime.event

    def interrupt(kind, **fields):
        event(kind, **fields)
        if kind == ("production_round_completed" if production else "production_window_reviewed"):
            (path / "cancel.json").write_text("{}", encoding="utf-8")

    runtime.event = interrupt
    paused = runtime.execute()
    assert paused["status"] == "cancelled", paused.get("error")
    assert len(writer.reviews) == (5 if production else 3)
    assert writer.reviews[0]["production_context"]["arithmetic"] == [
        {"equation": "8 * 7 = 54", "turn": 1, "values": ["56", "54"]}]
    assert not writer.reviews[1]["production_context"]["arithmetic"]
    resumed = engine.Workflow(tmp_path / "out", paused["id"], tmp_path,
        generator=writer, questioner=questioner, jev=jev)
    state = resumed.execute(resume_run=True)
    assert state["status"] == "completed", state.get("error")
    assert len(writer.reviews) == 5 and len(writer.drafts) == 4
    assert writer.reviews[3]["production_context"]["targets"]["sft"]["repaired_and_approved"] == 1
    check = resumed.recipe["production_lead"]["checks"]["arithmetic"]
    assert check in writer.drafts[2][0]["content"] and "8 * 7 = 54" not in str(writer.drafts[2:])
    assert state["production_lead"]["trial"] is None
    for target in targets:
        row, = records(path, target)
        assert row["status"] == "eligible" and row["messages"][-1]["reasoning_content"]
        assert check not in str(row["messages"])
        assert state["production_lead"]["targets"][target]["approved"] == 1
    assert engine.verify_artifacts(path)["counts"] == {t: 1 for t in targets}


def test_native_and_preference_projections_do_not_buy_more_reviews(tmp_path):
    targets = ["sft", "cot", "dpo", "orpo", "rlaif"]
    runtime, writer, *_ = make_run(tmp_path, writer=Workshop(), targets=targets,
        qa_director=config(learning_goal="knowledge_application"),
        node_generation={"sft": dict(enabled=True, answer_mode="native_joint")},
        review_repair={"mode": "auto", "guided_rounds": 1})
    state = runtime.execute()
    assert state["status"] == "completed", state.get("error")
    assert [body["assessment"] for body in writer.reviews] == [
        "guided_review", "guided_review", "answer_delivery", "single_pass_preference"]
    assert len(writer.drafts) == 2
    assert engine.verify_artifacts(runtime.path)["counts"] == {t: 1 for t in targets}


def test_incomplete_grade_stays_quarantined_without_buying_another_at_packaging(tmp_path):
    class IncompleteReviewer(DirectorResponder):
        checks = 0

        def chat(self, messages, **options):
            if "production_context" in str(messages):
                self.checks += 1
                return '{"keep":false}'
            return super().chat(messages, **options)

    runtime, writer, *_ = make_run(tmp_path, writer=IncompleteReviewer(),
                                  review_repair={"mode": "auto", "guided_rounds": 1})
    state = runtime.execute()
    row, = records(runtime.path)
    assert writer.checks == 1 and row["status"] == "quarantined"
    assert row["review_observation"]["status"] == "invalid"
    coverage = state["production_lead"]["targets"]["sft"]
    assert coverage["unassessed"] == 1 and not coverage["approved"]


@pytest.mark.parametrize("transport", ["tool", "json", "changed_score"])
def test_source_dispute_keeps_reviewer_context_and_only_requests_missing_fields(tmp_path, transport):
    from lib.bootstrap.workflow_execution import production_lead
    from lib.contexts.review.infrastructure.advisory_review import review_once

    seen, replies = [], []
    first = grade(False, reason="8包、7件均未提供。", defect="每箱8包，每包7件。", anchor="多少件")
    second = grade(True, reason="规格来自仓库约定，用户只问件数。", checks=[
        dict(premise="U1.1", inference="R1.1", claim="A1.1", test="8×7=56")])
    if transport != "json":
        second.pop("retain")

    class Reviewer(DirectorResponder):
        api_format = "chat"
        model_info = {"tools": transport != "json"}

        def chat(self, messages, **options):
            seen.append(messages)
            return json.dumps(first if len(seen) == 1 else second)

        def tool_turn(self, messages, tools, **options):
            seen.append(messages)
            tool, = tools
            if len(seen) == 3:
                assert tool["function"]["name"] == "complete_review_fields"
                assert tool["function"]["parameters"]["required"] == ["retain"]
                fields = {"retain": ""}
                if transport == "changed_score":
                    fields.update(correctness=1)
            else:
                fields = first if len(seen) == 1 else second
            replies.append({"role": "assistant", "content": "", "reasoning_content": "核对报价来源。",
                            "tool_calls": [{"id": f"call-{len(seen)}", "type": "function",
                                "function": {"name": tool["function"]["name"], "arguments": json.dumps(fields)}}]})
            return replies[-1]

    runtime, *_ = make_run(tmp_path, writer=Reviewer(), review_repair={"mode": "auto", "guided_rounds": 1},
                           node_generation={"sft": {"enabled": True, "answer_mode": "native_joint"}})
    runtime.stage = "review"
    runtime.production_lead = production_lead(runtime)
    row = {"messages": [{"role": "user", "content": "整箱多少件？"},
                         {"role": "assistant", "content": "56件。", "reasoning_content": "每箱8包，每包7件。"}]}
    evidence = {"teacher_evidence": "每箱装 8 包，每包装 7 件。"}
    for _ in range(2):
        result = review_once(runtime, "sft", row, evidence, "guided_review_v1")
    assert len(seen) == (2 if transport == "json" else 3)
    assert seen[1][:-2] == seen[0] and seen[1][-2]["role"] == "assistant"
    if transport == "json":
        assert json.loads(seen[1][-2]["content"]) == first and seen[1][-1]["role"] == "system"
    else:
        for i in (1, 2):
            assert seen[i][:-2] == seen[i-1] and seen[i][-2] == replies[i-1]
            assert seen[i][-1]["tool_call_id"] == f"call-{i}"
    conversation = result["response_details"]["review_dialogue"]
    assert conversation["first_response"] == first
    if transport == "changed_score":
        assert result["status"] == "invalid" and "verdict" not in result
    else:
        assert conversation["outcome"] == "withdrawn"
        assert result["verdict"]["keep"] and result["raw_response"] == {**second, "retain": ""}


def test_sampling_frozen_before_ordinary_and_strict_tool_requests(tmp_path, monkeypatch):
    from model_streaming_fixtures import fixture, sdk_client, sse_response
    from test_strict_authored_submission import submission, stream_bytes, authored_submission_tool
    monkeypatch.setenv("DATAFORGE_WORKFLOW_TEMPERATURE", "0.45")
    monkeypatch.setenv("DATAFORGE_WORKFLOW_TOP_P", "0.93")
    requests = []
    def transport(request):
        requests.append(json.loads(request.content))
        return sse_response(stream_bytes(submission()) if "tools" in requests[-1] else fixture("chat"))
    client = sdk_client("chat", transport)
    try:
        run = engine.create_run(tmp_path, brief="试题。", targets=["sft"])
        monkeypatch.setenv("DATAFORGE_WORKFLOW_TOP_P", "0.1")
        runtime = engine.Workflow(tmp_path, run, tmp_path, generator=client)
        assert "production_lead" not in runtime.recipe
        history = [{"role": "user", "content": "试题。"}]
        runtime.client("generation", stage="sft").chat(history, on_stream=lambda _: None)
        runtime.client("generation", stage="review").tool_turn(history, [authored_submission_tool(answer_required=True)],
            strict=True, max_tokens=32768, retries=1)
        assert [(r["temperature"], r["top_p"]) for r in requests] == [(0.45, 0.93)] * 2
        assert not getattr(client, "workflow_sampling", None)
    finally:
        client.client.close()


def test_visibility_defaults_only_for_unambiguous_closed_book_and_calculations_are_not_votes():
    dispatch = {"assigned_type": "closed_book"}
    task = {"qa_type": "closed_book"}
    assert LeadProduction.bind_visibility(dispatch, task)["visible_context"] == ""
    for supplied in ({"visible_context": "unexpected"}, {"qa_type": "grounded"}):
        assert LeadProduction.bind_visibility(dispatch, {**task, **supplied}) == {**task, **supplied}
    assert LeadProduction.bind_visibility({**dispatch, "preserve_human_input": True}, task) == task
    assert arithmetic_leads("multiturn", {"messages": [
        {"role": "user", "content": "7+5=11？"}, {"role": "assistant", "content": "7+5=12", "reasoning_content": "3*8=9"},
        {"role": "tool", "content": "3+8=7"}, {"role": "user", "content": "再算一次"},
        {"role": "assistant", "content": "7+5=11"}]}) == [{"turn": 2, "equation": "7+5=11", "values": ["12", "11"]}]
