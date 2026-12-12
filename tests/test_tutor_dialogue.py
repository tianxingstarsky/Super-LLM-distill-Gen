import json

import pytest

from lib.contexts.workflows.infrastructure.tutor_dialogue_records import run_tutor_batch


def reply(text, *, finish="stop", **fields):
    return {"finish_reason": finish, "message": {"role": "assistant", "content": text, **fields}}


class Endpoint:
    model = "local"
    root = "http://localhost"
    cap = 32768

    def __init__(self, *choices):
        self.sent = []
        self.choices = iter(choices)

    def request(self, body):
        self.sent.append(body)
        return {"model": self.model, "choices": [next(self.choices)]}


def test_return_to_responsible_author_and_recheck_current_pair(tmp_path):
    source = tmp_path / "tasks.jsonl"
    source.write_text(json.dumps(dict(case_id="a", question="Solve", answer="private_key")))
    prefix = tmp_path / "prefix.json"
    prefix.write_text(json.dumps({"messages": [{"role": "user", "content": "lesson"},
                                               {"role": "assistant", "content": "worked"}]}))
    endpoint = Endpoint(reply("bad derivation"), reply("wrong answer"),
                        reply("**REVISE_TEACHER**\ncheck signs"), reply("fixed derivation"),
                        reply("units missing"), reply("REVISE_STUDENT\nshow units"),
                        reply("complete"), reply("PASS\ncorrect signs and units"))
    out = tmp_path / "run"
    assert run_tutor_batch(endpoint, source, out, prefix, 8) == {"a": "review_passed"}
    requests = endpoint.sent
    assert "private_key" not in json.dumps(requests)
    assert requests[3]["messages"][-2]["content"] == "bad derivation"
    assert requests[3]["messages"][-1]["name"] == "reviewer"
    assert "check signs" in requests[3]["messages"][-1]["content"]
    assert "lesson" not in json.dumps(requests[4]["messages"])
    assert "wrong answer" not in json.dumps(requests[4]["messages"])
    assert "show units" in requests[6]["messages"][0]["content"]
    assert requests[6]["messages"][-1] == {"role": "user", "content": "Solve"}
    assert json.loads(requests[7]["messages"][-1]["content"]) == {
        "question": "Solve", "teacher_work": "fixed derivation", "student_answer": "complete"}
    # A restart replays the same receipts, and a modified predecessor cannot drive a new revision.
    run_tutor_batch(endpoint, source, out, prefix, 8)
    assert len(requests) == 8
    path = out / "a/03-reviewer.json"
    path.write_bytes(path.read_bytes().replace(b"check signs", b"dont check signs"))
    with pytest.raises(ValueError, match="receipt"):
        run_tutor_batch(endpoint, source, out, prefix, 8)
    path.unlink()
    with pytest.raises(ValueError, match="receipt"):
        run_tutor_batch(endpoint, source, out, prefix, 8)
    assert len(requests) == 8


def test_tool_turn_counts_and_a_rejected_draft_never_passes_at_limit(tmp_path):
    source = tmp_path / "cases.jsonl"
    source.write_text('{"case_id":"c","question":"What is half?"}')
    endpoint = Endpoint(reply("", finish="tool_calls", tool_calls=[{
        "id": "q", "type": "function", "function": {"name": "calculate", "arguments": '{"expression":"1/2"}'}}]),
        reply("a half"), reply("two"), reply("REVISE_STUDENT\nwrong number"))
    assert run_tutor_batch(endpoint, source, tmp_path, None, 4) == {"c": "budget_exhausted"}
    observation = endpoint.sent[1]["messages"][-1]
    assert observation["role"] == "tool" and json.loads(observation["content"])["value"] == "1/2"
    assert len(endpoint.sent) == 4


@pytest.mark.parametrize("verdict", [reply("PASS\nunsure", finish="length"), reply("PASS"), reply("NOT PASS\nerror"),
                                     reply("PASS\nREVISE_TEACHER\nwrong proof"), reply("PASS\nok", role="user")])
def test_incomplete_or_ambiguous_verdict_cannot_release(tmp_path, verdict):
    source = tmp_path / "cases.jsonl"
    source.write_text('{"case_id":"q","question":"a","teacher_work":"b","student_answer":"c"}')
    status = run_tutor_batch(Endpoint(verdict), source, tmp_path, None, 8)
    assert status["q"] in {"invalid_review", "incomplete_output"}


def test_calculator_checks_what_was_written_even_when_final_count_is_right(tmp_path):
    source = tmp_path / "tasks.jsonl"
    wrong = r"$$720 - 720 + 3\cdot 48 = 576 \text{ bad},\qquad 720 - 576 = 144.$$"
    source.write_text(json.dumps(dict(case_id="c", question="How many?", teacher_work=wrong, student_answer="144")))
    endpoint = Endpoint(reply("720 - 3*48 = 576 bad"), reply("720 - 576 = 144"), reply("PASS\ncounts agree"))
    run_tutor_batch(endpoint, source, tmp_path, None, 3)
    result = json.loads((tmp_path / "c/outcome.json").read_bytes())
    assert result["status"] == "review_passed" and result["calls"] == 3
    assert result["reviews"][0]["errors"][0]["values"] == ["144", "576"]
    assert endpoint.sent[0]["messages"][-1]["name"] == "calculator"


def test_recover_from_an_unsupported_calculator_request_in_the_same_review(tmp_path):
    source = tmp_path / "tasks.jsonl"
    source.write_text('{"case_id":"d","question":"area","teacher_work":"12 squared","student_answer":"144"}')
    def request(index, expr):
        return reply(None, finish="tool_calls", tool_calls=[{"id": index, "type": "function",
                     "function": {"name": "calculate", "arguments": json.dumps(dict(expression=expr))}}])
    endpoint = Endpoint(request("x", "((0,1),(1,0))"), request("y", "12**2"), reply("PASS\narea fits"))
    assert run_tutor_batch(endpoint, source, tmp_path, None, 3) == {"d": "review_passed"}
    assert "tools" in endpoint.sent[1]
    assert "tools" not in endpoint.sent[2]
    assert json.loads(endpoint.sent[2]["messages"][-1]["content"])["value"] == "144"


def test_textual_tool_markup_is_archived_but_never_executed_or_delivered(tmp_path):
    source = tmp_path / "tasks.jsonl"
    source.write_text('{"case_id":"m","question":"How many?"}')
    endpoint = Endpoint(reply("<tool_call>run_python</tool_call>"), reply("3 + 4 = 7"),
                        reply("seven"), reply("PASS\nsum agrees"))
    assert run_tutor_batch(endpoint, source, tmp_path, None, 4) == {"m": "review_passed"}
    assert "tools" not in endpoint.sent[1]
    assert "run_python" not in json.dumps(endpoint.sent[1:])
    assert "run_python" in (tmp_path / "m/01-teacher.json").read_text(encoding="utf-8")
    assert not json.loads((tmp_path / "m/outcome.json").read_bytes())["observations"]
