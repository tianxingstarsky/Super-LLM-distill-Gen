"""Open dialogue production, including the explicit answer-preserving mode."""
import json

import pytest

from lib.bootstrap.open_conversation import expand_conversations
from lib.contexts.workflows.infrastructure.tutor_endpoint import TutorEndpoint


def test_answer_from_facts_uses_new_history_and_rejects_misaligned_batches(tmp_path, monkeypatch):
    source, facts = tmp_path / "questions.jsonl", tmp_path / "facts.txt"
    facts.write_text("书店工作日九点开门，周末十点。", encoding="utf8")
    source.write_text("\n".join(json.dumps({"seed_id": str(i), "questions": turns}) for i, turns in
        enumerate([["书店早上几点开？", "那周日呢？"], ["请写一则营业通知。"], ["还有其他门店吗？"], ["店名？"]])),
        encoding="utf8")
    replies = iter(["[1] 平时早上九点。\n[2] 营业通知\n工作日九点、周末十点开门。",
                    "[1] 周日十点，晚一小时。", "[1] Y\n[2] Y", "[2] 乱序\n[1] 不能错配"])
    calls = []

    def respond(self, body):
        calls.append(body["messages"])
        return {"model": self.model, "choices": [{"finish_reason": "stop", "message": {"content": next(replies)}}]}

    monkeypatch.setattr(TutorEndpoint, "validate", lambda self: None)
    monkeypatch.setattr(TutorEndpoint, "request", respond)
    monkeypatch.setattr("lib.bootstrap.open_conversation._native_slot_pool", lambda *a, **kw: None)
    cfg = dict(source=source, facts_path=facts, batch_size=2, model="local", url="http://localhost:8080",
               cache=tmp_path / "cache", variants=0, per_answer=1)
    output = tmp_path / "fresh"
    summary = expand_conversations(**cfg, output=output)
    assert summary["counts"] == {"train": 2, "invalid_numbering": 2}
    rows = [json.loads(line) for line in (output / "train.jsonl").read_text(encoding="utf8").splitlines()]
    assert "周日" not in calls[0][-1]["content"]
    assert json.loads(calls[1][-1]["content"]) == {"1": rows[0]["messages"][:-1]}
    assert "平时早上九点" in calls[1][-1]["content"]
    assert rows[1]["messages"][-1]["content"] == "营业通知\n工作日九点、周末十点开门。"
    assert all(facts.read_text(encoding="utf8") in request[0]["content"] for request in calls)
    assert expand_conversations(**cfg, output=tmp_path / "offline", offline=True)["replayed"] == 4
    facts.write_text("书店周日休息。", encoding="utf8")
    with pytest.raises(FileNotFoundError, match="missing receipt"):
        expand_conversations(**cfg, output=tmp_path / "different", offline=True)


def test_variants_preserve_both_answers_and_holdout_and_replay_locally(tmp_path, monkeypatch):
    pairs = [
        {"seed_id": "book", "category": "stock", "source": "catalog", "split": "train",
         "opening_any": ["书店", "书铺"], "turns": [["书店何时开门？", "上午九点。"], ["周末呢？", "周末十点。"]]},
        {"seed_id": "held", "category": "stock", "source": "catalog", "split": "holdout",
         "turns": [["书店能订书吗？", "可以预订。"]]},
    ]
    source = tmp_path / "seeds.jsonl"
    source.write_text("\n".join(map(json.dumps, pairs)), encoding="utf8")
    calls = []

    def reply(self, body):
        calls.append(body)
        if len(calls) == 1:
            text = ("书店几点营业？|礼拜六呢？\n书店缺第二轮\n书店能订书吗！|周末呢？\n"
                    "这家几点开？|那周日呢？\n书店有没有咖啡？|周末有吗？\n书铺开到几点？|周日呢？\n"
                    "书店开门时间|What about the weekend?\n书铺几点开|周六呢")
        else:
            text = "1 Y\n2 Y\n3 Y\n4 N\n5 Y\n5 N\n6 Y"
        return {"model": self.model, "choices": [{"finish_reason": "stop", "message": {"content": text}}]}

    monkeypatch.setattr(TutorEndpoint, "validate", lambda self: None)
    monkeypatch.setattr(TutorEndpoint, "request", reply)
    monkeypatch.setattr("lib.bootstrap.open_conversation._native_slot_pool", lambda *a, **kw: None)
    cfg = dict(source=source, model="local", url="http://localhost:8080", cache=tmp_path / "cache",
               variants=12, per_answer=5)
    output = tmp_path / "release"
    summary = expand_conversations(**cfg, output=output)
    assert summary["calls"] == 2
    assert "可以预订" not in json.dumps(calls, ensure_ascii=False)
    assert summary["counts"]["unconfirmed"] == 2
    assert summary["counts"]["train"] == 2
    assert summary["counts"]["holdout"] == 1
    records = list(map(json.loads, (output / "train.jsonl").read_bytes().splitlines()))
    assert [m["content"] for m in records[1]["messages"]] == [
        "书店几点营业？", "上午九点。", "礼拜六呢？", "周末十点。"]
    assert records[1]["training_control"]["effort"] == "low"
    index = (output / "train_index.jsonl").read_bytes().splitlines()
    exclude = tmp_path / "exclude.txt"
    exclude.write_text(json.loads(index[1])["sample_id"], encoding="utf8")
    replay = expand_conversations(**cfg, output=tmp_path / "second", offline=True, exclude_path=exclude)
    assert replay["counts"]["train"] == 1 and replay["replayed"] == 2 and len(calls) == 2
    pairs[0]["turns"][1][1] = "周末十一点。"
    source.write_text("\n".join(map(json.dumps, pairs)), encoding="utf8")
    with pytest.raises(FileNotFoundError, match="missing receipt"):
        expand_conversations(**cfg, output=tmp_path / "changed", offline=True)
    assert not (tmp_path / "changed").exists()


def test_seed_only_refuses_shared_supervision_across_splits(tmp_path):
    source = tmp_path / "pairs.jsonl"
    source.write_text("\n".join(json.dumps(dict(
        seed_id=k, category="hours", source="calendar", split=k,
        turns=[[q, "九点开门。"]])) for k, q in (("train", "什么时候开门？"), ("holdout", "最早几点能进？"))),
        encoding="utf8")
    with pytest.raises(ValueError, match="Shared original answer"):
        expand_conversations(source=source, output=tmp_path / "new", cache=None,
                             url=None, model=None, variants=0, per_answer=3)
