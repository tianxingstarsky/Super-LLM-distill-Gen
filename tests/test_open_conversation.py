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
    cfg = dict(source=source, facts_path=facts, batch_size=2, guided_rounds=None, model="local", url="http://localhost:8080",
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


def test_paired_open_dialogue_keeps_native_reasoning_private_and_checks_every_turn(tmp_path, monkeypatch):
    source, facts = tmp_path / "q.jsonl", tmp_path / "facts.txt"
    source.write_text("\n".join(json.dumps(seed) for seed in (
        {"seed_id": "partial", "questions": ["明天开吗？"]},
        {"seed_id": "hours", "questions": ["哪天休息？", "那周日呢？"]})), encoding="utf8")
    facts.write_text("周一休息。周日正常营业。", encoding="utf8")
    calls = []
    checks = [{"turn": i, "quote": f"A{i}.1", "test": "开门日期符合说明。", "ok": True} for i in (1, 2)]
    passed = dict(checks=checks, anchor="", retain="", guidance="")
    full = [dict(c, inference=f"R{c['turn']}.1, R{c['turn']}.2") for c in checks]
    replies = iter([
        dict(content="周一。", reasoning_content="先看休息日。周一休息。"),
        dict(content="周日正常营业。", reasoning_content="追问周日。可以来。"),
        dict(content=json.dumps(dict(passed, checks=full))), dict(content=json.dumps(passed)),
    ])

    def respond(self, body):
        if body["messages"][-1]["content"] == "明天开吗？":
            return {"model": self.model, "choices": [{"finish_reason": "length",
                    "message": {"reasoning_content": "未完成的内容", "content": "明"}}]}
        calls.append(body)
        return {"model": self.model, "choices": [{"finish_reason": "stop", "message": next(replies)}]}

    monkeypatch.setattr(TutorEndpoint, "validate", lambda self: None)
    monkeypatch.setattr(TutorEndpoint, "request", respond)
    monkeypatch.setattr("lib.bootstrap.open_conversation._native_slot_pool", lambda *a, **kw: None)
    cfg = dict(source=source, facts_path=facts, model="local", url="http://localhost:8080",
               cache=tmp_path / "cache", variants=0, per_answer=1)
    output = tmp_path / "paired"
    assert expand_conversations(**cfg, output=output)["counts"] == {"incomplete_native_answer": 1, "train": 1}
    assert len(calls) == 4 and all(c["chat_template_kwargs"]["enable_thinking"] for c in calls)
    assert "那周日呢" not in str(calls[0]) and "先看休息日" not in str(calls[1])
    assert "先看休息日" in str(calls[2]) and "先看休息日" not in str(calls[3])
    # The reviewer learns both refusal and release on independent examples.
    # No rationale, including a practice rationale, crosses the visible-only boundary.
    for request, full_review in zip(calls[2:], (True, False)):
        history = request["messages"][1:-2]
        assert len(history) >= 4 and request["messages"][-2]["role"] == "system"
        decisions = []
        for question, reply in zip(history[::2], history[1::2], strict=True):
            assert question["role"] == "user" and reply["role"] == "assistant"
            example = json.loads(question["content"])["turns"][0]
            assert ("reasoning" in example) == full_review
            decisions.append(json.loads(reply["content"])["checks"][0]["ok"])
        assert decisions[:2] == [False, True]
        assert len(json.loads(request["messages"][-1]["content"])["turns"]) == 2
    train = json.loads((output / "train.jsonl").read_bytes())
    direct = json.loads((output / "train.answer-only.jsonl").read_bytes())
    assert [m.pop("reasoning_content") for m in train["messages"][1::2]] == ["先看休息日。周一休息。", "追问周日。可以来。"]
    assert direct["messages"] == train["messages"]
    assert [m["content"] for m in train["messages"]] == [
        "哪天休息？", "周一。", "那周日呢？", "周日正常营业。"]
    assert expand_conversations(**cfg, output=tmp_path / "offline", offline=True)["replayed"] == 5

    from lib.contexts.review.contracts import inspect_delivery
    full[0]["inference"] = "R1.1, R2.1"
    with pytest.raises(ValueError, match="invalid_delivery_check"):
        inspect_delivery(dict(passed, checks=full), json.loads((output / "train.jsonl").read_bytes()), reasoning=True)


def test_earlier_revision_uses_only_original_excerpts_and_no_private_labels():
    from lib.contexts.review.contracts import delivery_feedback, grounded_revision_hint, inspect_delivery
    from lib.prompts.answer_delivery import revision_context
    record = {"messages": [
        {"role": "user", "content": "定制方填谁？"},
        {"role": "assistant", "content": "- **甲**是开发方。\n- **乙**提供基座。\n一定会退回。"},
        {"role": "user", "content": "后来通过了。"},
        {"role": "assistant", "content": "收到。"},
    ]}
    check = {"turn": 1, "ok": False, "quote": "A1.3", "test": "无法确认一定退回。"}
    raw = dict(checks=[check, dict(check, turn=2, quote="A2.1", test="已回应", ok=True)],
               anchor="定制方填谁？", guidance="后来通过了。", retain="甲是开发方。乙提供基座。")
    for retain in (raw["retain"], "A1.1 开发方、A1.2 基座来源"):
        submission = inspect_delivery(dict(raw, retain=retain), record)
        feedback = delivery_feedback(submission, record)
        hint = grounded_revision_hint("multiturn", record, feedback, {})
        context = revision_context([hint])
        assert "**甲**是开发方。" in context and "**乙**提供基座。" in context
        assert "一定会退回" in context and "缺少充分依据" in context
        assert all(key not in context for key in ("reconsider", "preserve", "anchor", "后来通过", "A1.1"))
    misplaced = inspect_delivery(dict(raw, retain="A2.1 后续答复"), record)
    assert not grounded_revision_hint("multiturn", record, delivery_feedback(misplaced, record), {})
    indexed = inspect_delivery(dict(raw, retain="A1.2"), record, retain_by_id=True)
    feedback = delivery_feedback(indexed, record, retain_by_id=True)
    assert feedback["focus"]["retain"].strip() == "- **乙**提供基座。"
    for ref in ("A2.1", "A1.3", "乙提供基座"):
        with pytest.raises(ValueError, match="invalid_delivery_retained_reference"):
            inspect_delivery(dict(raw, retain=ref), record, retain_by_id=True)
    record["messages"][0]["content"] = "Write it. No heading. No preamble."
    for cite, expected in [
        ('U1.2 “No heading.”；U1.3 “No preamble.”', "No heading. No preamble."),
        ('U1.2 “Wrong quote.”', None), ("U1.1; U1.3", None), ("U2.1", None),
    ]:
        inspected = inspect_delivery(dict(raw, retain="", anchor=cite), record, retain_by_id=True)
        guidance = delivery_feedback(inspected, record, retain_by_id=True)
        hint = grounded_revision_hint("multiturn", record, guidance, {})
        assert (hint and hint["anchor"]) == expected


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
