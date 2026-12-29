"""Exercise Codex's stdio contract without requiring Codex or an inference server in CI."""
from types import SimpleNamespace
from threading import Lock

import pytest

from lib.contexts.models.contracts import ModelRequestError
from lib.contexts.review.infrastructure.review_evolution_request import request_review_evolution
from lib.infrastructure.codex_app_server import LocalCodex


def _session(tmp_path, monkeypatch, *, isolated):
    model = "qwen4-local"
    client = SimpleNamespace(base_url="http://127.0.0.1:8080/v1", model=model, context_window_tokens=65536,
        _strata_status={"service": "strata", "model": model, "dialects": ["/v1/responses"]})
    sent, cache = [], {}

    def checkpoint(key, execute):
        if str(key) not in cache:
            cache[str(key)] = execute()
        return cache[str(key)]

    runtime = SimpleNamespace(path=tmp_path, stage="review", state={}, recipe={"review_agent_runtime": "codex_cli"},
        client=lambda role, stage: client, _client_locks={id(client): Lock()}, _lock=Lock(),
        prompt_text=lambda *a, **kw: "审核", check_cancel=lambda: None, checkpoint=checkpoint,
        event=lambda *a, **kw: None)
    vote = {"keep": False, "grounded": False, "reasoning_valid": True, "reason": "原文没有给日期。",
            "correctness": 3, "reasoning": 4, "grounding": 2, "instruction": 4, "safety": 5,
            "task_notes": ["去掉未经确认的日期。"], "memory_status": "proposed",
            "memory_items": [{"title": "确认时间", "description": "有时间推断时",
                              "content": "区分已知日期与预期日期。", "context_types": ["common"]}]}
    ids = {"threadId": "t", "turnId": "a"}
    responses = iter([
        {"id": 1, "result": {"userAgent": "codex/test"}},
        {"id": 2, "result": {"isolatedDynamicTools": isolated, "model": model, "modelProvider": "strata_local",
                             "thread": {"id": "t"}}},
        {"id": 3, "result": {}},
        {"id": 4, "result": {"turn": {"id": "a"}}},
        {"id": 10, "method": "item/tool/call", "params": {**ids, "callId": "vote", "tool": "submit_review_evolution",
                                                           "arguments": vote}},
        {"method": "thread/tokenUsage/updated", "params": {**ids, "tokenUsage": {
            "total": {"inputTokens": 500, "outputTokens": 50}}}},
        {"method": "turn/completed", "params": {"threadId": "t", "turn": {"id": "a", "status": "interrupted"}}},
    ])
    monkeypatch.setattr(LocalCodex, "__enter__", lambda self: self)
    monkeypatch.setattr(LocalCodex, "__exit__", lambda *args: None)
    monkeypatch.setattr(LocalCodex, "send", lambda self, msg: sent.append(msg))
    monkeypatch.setattr(LocalCodex, "receive", lambda self, deadline: next(responses))
    practice = {"version": 2, "opening": "核对例子", "pairs": [["历史题", vote]], "closing": "继续。"}
    return runtime, sent, lambda: request_review_evolution(
        runtime, ["review"], "generation", {"candidate": "独立稿件"}, examples=practice)


def test_codex_keeps_tool_roles_and_delivers_review_memory_only_once(tmp_path, monkeypatch):
    runtime, sent, submit = _session(tmp_path, monkeypatch, isolated=True)
    result = submit()
    assert submit() == result
    parsed, _, details = result
    assert parsed["memory_proposal"]["status"] == "proposed" and not parsed["verdict"]["keep"]
    assert details["submission_received"] and runtime.state["usage"]["generation"]["calls"] == 1
    assert [m["method"] for m in sent] == ["initialize", "initialized", "thread/start", "thread/inject_items",
                                           "turn/start", "turn/interrupt"]
    assert [t["name"] for t in sent[2]["params"]["dynamicTools"]] == ["submit_review_evolution"]
    history = sent[3]["params"]["items"]
    assert [x["type"] for x in history] == ["message", "function_call", "function_call_output", "message"]
    assert history[1]["call_id"] == history[2]["call_id"]
    assert "独立稿件" in sent[4]["params"]["input"][0]["text"]


def test_old_cli_that_ignores_isolation_receives_no_evidence(tmp_path, monkeypatch):
    _, sent, submit = _session(tmp_path, monkeypatch, isolated=False)
    with pytest.raises(ModelRequestError, match="codex_isolation_or_model_mismatch"):
        submit()
    assert sent[-1]["method"] == "thread/start"
    assert "独立稿件" not in str(sent) and "历史题" not in str(sent)


def test_codex_replay_uses_corrected_submission_after_a_failed_citation():
    from lib.contexts.review.infrastructure.codex_review import _collect
    from lib.contexts.review.infrastructure.document_replay import split_supplements

    actions = {"submit_guided_review": {"type": "object", "properties": {"checks": {"type": "array"}},
                                       "required": ["checks"], "additionalProperties": False}}
    packets = []
    for i, (name, args) in enumerate([("mark_evidence", {}), ("submit_guided_review", {"margin_notes": {}}),
                                      ("submit_guided_review", {"checks": ["核查"]})]):
        packets.extend([{"method": "item/tool/call", "params": {"tool": name, "arguments": args, "callId": str(i)}},
                        {"method": "thread/tokenUsage/updated", "params": {}}])
    replies = []
    session = SimpleNamespace(events=lambda: iter(packets), stop_turn=lambda: None,
        respond=lambda packet, text, success: replies.append((success, text)))
    reader = SimpleNamespace(remaining=1, schemas={"mark_evidence": {}},
                             observe=lambda call: '{"noted":false,"issue":"quote_not_found"}')
    history, final, used = _collect(session, actions, reader, [], None, correcting=False)
    assert used == 1 and [ok for ok, _ in replies] == [False, False]
    assert "margin_notes" in replies[-1][1] and "checks" in replies[-1][1]
    reader.recorded_submission = [*history, final], {"transport": "codex_app_server"}
    assert split_supplements(reader) == []
    assert reader.recorded_submission[0][-1]["tool_calls"][0]["id"] == "2"
