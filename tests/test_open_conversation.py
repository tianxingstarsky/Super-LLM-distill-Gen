"""Regression checks for the local, answer-preserving open dialogue workflow."""
import json

import pytest

from lib.bootstrap.open_conversation import expand_conversations
from lib.contexts.workflows.infrastructure.tutor_endpoint import TutorEndpoint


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
