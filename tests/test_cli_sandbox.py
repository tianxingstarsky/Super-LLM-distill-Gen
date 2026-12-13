"""Safety and evidence boundaries. OS exercises run separately on actual backends."""
import json
from types import SimpleNamespace

import pytest

from lib.contexts.workflows.application.run_cli_practice import RunCliPractice
from lib.contexts.workflows.infrastructure.cli_sandbox import CliPracticeSandbox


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
    trace, report = RunCliPractice(box, actor).execute("one")
    replies = [json.loads(m["content"]) for m in trace["messages"] if m["role"] == "tool"]
    assert all(reply["exit_code"] is None for reply in replies[:3])
    assert calls == ["test", "test"] and report["answered"]
    assert not report["checks_passed"] and not report["tested_final_revision"]
