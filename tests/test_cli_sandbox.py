"""Safety and evidence boundaries. OS exercises run separately on actual backends."""
import json
from types import SimpleNamespace

import pytest

from lib.contexts.workflows.application.condense_agent_request import condense_agent_request
from lib.contexts.workflows.application.run_cli_practice import RunCliPractice
from lib.contexts.workflows.infrastructure.cli_sandbox import CliPracticeSandbox


def test_brief_limits_information_before_composition_and_never_inherits_permission():
    source = {"messages": [
        {"role": "system", "content": "服务端指令"},
        {"role": "user", "content": "帮我看看能改吗？"},
        {"role": "assistant", "content": "我查了状态。", "reasoning_content": "旧稿"},
        {"role": "user", "content": "还没取货，能例外处理吗？"},
        {"role": "assistant", "content": "不能，是否需要登记？"},
        {"role": "user", "content": "同意登记。"},
        {"role": "assistant", "content": "已办。"},
    ]}
    seen = []
    brief = condense_agent_request(source, turns=2, compose=lambda texts: seen.extend(texts) or "取货前能改吗？")
    assert seen == ["帮我看看能改吗？", "还没取货，能例外处理吗？"]
    assert brief["user_message_indexes"] == [1, 3] and brief["withheld_user_indexes"] == [5]
    assert brief["status"] == "proposal" and brief["grants_authority"] is False
    assert condense_agent_request(source, turns=1, compose=None)["request"] == seen[0]
    with pytest.raises(ValueError, match="invalid_user_turn_count"):
        condense_agent_request(source, turns=4, compose=None)


@pytest.mark.parametrize("backend", ["macos", "powershell"])
def test_generated_modules_never_reach_native_shells(backend):
    with pytest.raises(ValueError, match="requires_linux"):
        CliPracticeSandbox("pagination", backend, write_code=True)
    project = CliPracticeSandbox("manifest", backend)
    with pytest.raises(ValueError, match="requires_linux"):
        project.replace_module("pass")
    with pytest.raises(ValueError, match="unknown_cli_action"):
        project.run("test; another-program")


def test_rejected_actions_missing_test_summary_and_stale_revision_cannot_pass():
    def tool(identifier, args):
        return {"id": identifier, "function": {"name": "shell", "arguments": args}}

    command = '{"command":"test"}'
    proposals = iter([
        {"tool_calls": [tool("a", command), tool("b", command)]},
        {"tool_calls": [tool("c", '{"command":"inspect","command":"test"}')]},
        {"tool_calls": [tool("d", command)]},
        {"tool_calls": [{"id": "e", "function": {"name": "edit_code", "arguments": '{"source":"pass"}'}}]},
        {"content": "已完成"},
    ])
    calls = []
    clean = dict(exit_code=0, stderr="", truncated=False)

    def run(action):
        calls.append(action)
        # A zero exit with no output was observed on Windows when the
        # executable was opened as a document rather than run as a program.
        return dict(clean, command=action, stdout="Tests: 4, failures=0, errors=0" if len(calls) == 1 else "")

    def replace(source):
        box.digest = "new"
        return {"status": "staged_not_tested"}

    box = SimpleNamespace(exercise={"task": "修复分页"}, actions={"test": "检查"}, environment={},
                          run=run, replace_module=replace, digest="old",
                          verify=lambda: dict(clean, stdout="Tests: 2, failures=0, errors=0"))
    actor = SimpleNamespace(tools=[], version="fixture",
                            decide=lambda *_: (dict(role="assistant", **next(proposals)), {}))
    trace, report = RunCliPractice(box, actor).execute("one", request="最后一页丢了，查一下。")
    assert [m["content"] for m in trace["messages"] if m["role"] == "user"] == ["最后一页丢了，查一下。"]
    replies = [json.loads(m["content"]) for m in trace["messages"] if m["role"] == "tool"]
    assert all(reply["exit_code"] is None for reply in replies[:3])
    assert calls == ["test", "test"] and report["answered"]
    assert not report["checks_passed"] and not report["tested_final_revision"]
