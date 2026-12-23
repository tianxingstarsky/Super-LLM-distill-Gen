"""Exercise the same checkpoint, stream and JSONL formats used by running jobs."""
import json
import os

import pytest

from lib.contexts.workflows.infrastructure.run_conversation import read_run_conversation
from lib.infrastructure.workflow_store import digest, now
from lib.infrastructure.workflow_stream_journal import StreamJournal
from lib.io_utils import atomic_json


@pytest.fixture
def run(tmp_path):
    atomic_json(tmp_path / "state.json", {"attempt": 1, "created_at": now()})
    atomic_json(tmp_path / "recipe.json", {"brief": "核对数据", "node_prompt_system": "private prompt"})
    return tmp_path


def save(run, stage, label, value):
    directory = run / "checkpoints" / stage
    directory.mkdir(parents=True, exist_ok=True)
    atomic_json(directory / f"{digest(label)}.json", {"data": value, "sha256": digest(value)})


def test_live_update_promotes_to_one_answer_with_original_question_and_sample_reasoning(run):
    key = digest("answer")
    writer = StreamJournal(run, stage="sft", unit=digest("unit"), role="generation",
                           run_attempt=1, checkpoint=key)
    writer({"type": "start"})
    writer({"type": "delta", "channel": "reasoning", "text": "正在核对"})
    page = read_run_conversation(run, active=True)
    assert page["items"][-1]["status"] == "active" and page["items"][-1]["reasoning"] == "正在核对"
    writer({"type": "delta", "channel": "text", "text": "原始答案"})
    writer({"type": "response_completed"})
    current = read_run_conversation(run, active=True)["items"][-1]
    assert current["id"] == page["items"][-1]["id"] and current["text"] == "原始答案"
    save(run, "sft", "answer", {"model_json_response_version": 1, "data": {"answer": "原始答案"},
        "response_details": {"author_session": {"messages": [{"role": "user", "content": "private example"}]}}})
    messages = [{"role": "system", "content": "private system"}, {"role": "user", "content": "实际问题"},
                {"role": "assistant", "content": "原始答案", "reasoning_content": "样本推理" * 700}]
    save(run, "sft", "candidate", [{"id": digest("unit"), "messages": messages,
                                    "reasoning_call": {"stage": "sft", "sha256": key}}])
    writer.completed()
    rows = read_run_conversation(run)["items"]
    assert [row["text"] for row in rows] == ["核对数据", "实际问题", "原始答案"]
    assert rows[-1]["id"] == current["id"] and rows[-1]["truncated"]
    assert "private" not in str(rows)
    full = read_run_conversation(run, item_id=current["id"])["items"]
    assert len(full) == 1 and full[0]["reasoning"] == "样本推理" * 700
    assert full[0]["content"] == "原始答案" and not full[0]["detail"]


def test_review_receipts_keep_tool_feedback_grades_and_unassessed_outcomes_distinct(run):
    call = {"role": "assistant", "content": "查找证据", "reasoning_content": "核验依据",
            "tool_calls": [{"id": "actual", "type": "function",
            "function": {"name": "search_source", "arguments": '{"query":"证据","api_key":"private"}'}}]}
    save(run, "review", "find", {"assistant": call})
    observation = {"action": "release", "response_details": {"reading_basis_history": [
        call, {"role": "tool", "tool_call_id": "actual", "content": "原文命中"},
        {"role": "tool", "tool_call_id": "other", "content": "private receipt"}]}}
    sample = {"id": "candidate", "status": "eligible", "review_observation": observation,
              "messages": [{"role": "user", "content": "问题"}, {"role": "assistant", "content": "首稿"}],
              "review_repair": {"status": "accepted", "grade": "B", "score": 0.6,
                                "review_status": "accepted_with_caveat",
                                "verdict": {"reason": "保留意见", "scores": {"correctness": 5}}}}
    save(run, "review", "accepted", sample)
    save(run, "review", "aggregate", [sample, {"id": "pending", "messages": sample["messages"],
        "status": "quarantined", "review_repair": {"status": "not_assessed", "review_status": "invalid"}}])
    rows = read_run_conversation(run)["items"]
    assert "private" not in str(rows)
    tool = next(row for row in rows if row["kind"] == "tool_call")
    assert "原文命中" in tool["detail"] and "证据" in tool["detail"]
    assert (tool["channel"], tool["content"], tool["reasoning"]) == ("tool_call", "查找证据", "核验依据")
    assert "核验依据" not in tool["detail"]
    finals = [row for row in rows if row["kind"] == "verdict"]
    assert len(finals) == 2
    accepted, pending = sorted(finals, key=lambda row: row["unit_id"])
    assert (accepted["decision"], accepted["reason"], accepted["grade"], accepted["score"],
            accepted["scores"]) == ("release", "保留意见", "B", 0.6, {"correctness": 5})
    assert accepted["review_status"] == "accepted_with_caveat"
    assert pending["review_decision"] == "not_assessed" and not pending["grade"] and pending["score"] is None
    page = read_run_conversation(run, limit=1)
    gathered = page["items"]
    while page["before"]:
        page = read_run_conversation(run, limit=1, before=page["before"])
        gathered = page["items"] + gathered
        assert len(gathered) <= len(rows)
    assert gathered == rows


def test_shared_generation_model_followup_is_one_user_turn_with_its_own_reasoning(run):
    key = digest("actor")
    writer = StreamJournal(run, stage="multiturn", unit="task", role="generation",
                           run_attempt=1, checkpoint=key)
    writer({"type": "start"})
    writer({"type": "delta", "channel": "text", "text": "比较哪一列？"})
    save(run, "multiturn", "actor", {"model_json_response_version": 1, "data": {"answer": "比较哪一列？"},
                                    "response_details": {"reasoning_content": "追问列名"}})
    save(run, "multiturn", "dialogue", [{"id": "followup", "sft_followup": {
        "opening_id": "opening", "user_simulation": [{"turn": 2, "call": {"sha256": key}}]},
        "messages": [{"role": "user", "content": "问题"}, {"role": "assistant", "content": "首答"},
                     {"role": "user", "content": "比较哪一列？"}, {"role": "assistant", "content": "测试集。"}]}])
    writer.completed()
    rows = read_run_conversation(run)["items"][1:]
    assert [(r["kind"], r["text"]) for r in rows] == [("user", "比较哪一列？"), ("assistant", "测试集。")]
    assert rows[0]["reasoning"] == "追问列名"


def test_archived_multiturn_and_partial_event_ignore_practice_and_reused_opening(run):
    folder = run / "stage-results"
    folder.mkdir()
    record = {"id": "follow-up", "sft_followup": {"opening_id": "original"},
        "messages": [{"role": "user", "content": "原问题"}, {"role": "assistant", "content": "原答"},
                     {"role": "user", "content": "追问"}, {"role": "assistant", "content": "续答"},
                     {"role": "user", "content": "再问"}, {"role": "assistant", "content": "再答"}]}
    (folder / "multiturn.jsonl").write_bytes((json.dumps(record) + "\n").encode())
    event = run / "events.jsonl"
    event.write_text(json.dumps({"at": now(), "kind": "run_finished", "stage": "package"}), encoding="utf8")
    assert [row["text"] for row in read_run_conversation(run)["items"]] == ["核对数据", "追问", "续答", "再问", "再答"]
    with event.open("ab") as handle:
        handle.write(b"\n")
    assert any(row.get("event") == "run_finished" for row in read_run_conversation(run)["items"])
    os.link(event, run / "other")
    with pytest.raises(ValueError):
        read_run_conversation(run)
