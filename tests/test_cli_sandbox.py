"""Safety and evidence boundaries. OS exercises run separately on actual backends."""
import json
from hashlib import sha256
from types import SimpleNamespace

import pytest

from lib.contexts.workflows.application.condense_agent_request import condense_agent_request
from lib.contexts.workflows.application.cli_revision import evaluate_revision
from lib.contexts.workflows.application.measure_cli_maintenance import MeasureCliMaintenance
from lib.contexts.workflows.application.run_cli_practice import RunCliPractice
from lib.contexts.workflows.infrastructure.cli_revision_store import (
    load_approved_example, prepare_pack, proposed_files, save_revision,
)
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
    with pytest.raises(ValueError, match="handover_requires_linux"):
        CliPracticeSandbox("manifest", backend, handover_source="pass")


def test_handover_has_no_author_history_and_must_still_satisfy_old_calls():
    calls = []

    def practice(stage, **kwargs):
        calls.append((stage, kwargs))
        source = "def f(x): return x" if stage == "author" else "def f(x, limit): return x[:limit]"
        return dict(initial_source=kwargs.get("handover_source", ""), final_source=source,
                    usage=[], events=[], prompt_version="fixture", coaching=kwargs["coaching"],
                    source_sha256=sha256(source.encode()).hexdigest(), checks_passed=True,
                    answered=True, tested_final_revision=True)

    use_case = MeasureCliMaintenance(practice, lambda _: {"checks_passed": False}, lambda _: {})
    trial = use_case.run(coached=True, request="原任务")
    assert calls == [("author", {"coaching": True, "request": "原任务"}),
                     ("handover", {"coaching": False, "handover_source": "def f(x): return x"})]
    assert trial["handover"]["change"]["changed_public_signatures"] == ["f"]
    assert not trial["functional_pass"] and trial["status"] == "handover_failed"


def test_revisions_are_parent_bound_non_adopting_and_excluded_from_the_same_project(tmp_path):
    initial = "def page(rows): return list(rows)[:1]"
    parent = dict(version=1, task="pagination", arm="coached", module="pagination.py",
                  source=initial, source_sha256=sha256(initial.encode()).hexdigest(),
                  answer="已返回第一行", goals=["返回第一行", "支持大列表"])
    pack = tmp_path / "pack"
    prepare_pack(pack, parent, {})
    assert set(p.name for p in pack.iterdir()) == {"answer.md", "TASK.md", "binding.json", "pagination.py.txt"}
    with pytest.raises(ValueError, match="revision_parent_mismatch"):
        proposed_files(pack, dict(parent, goals=["不同的任务"]))
    code = "def page(rows): return rows[:1]"
    (pack / "pagination.py.txt").write_bytes(code.encode())
    source, answer = proposed_files(pack, parent)
    old = {"checks_passed": True, "profile": {"measurement": {"output_matches": True}}}
    report = evaluate_revision(parent, source, answer, check=lambda _: (old, {"checks_passed": True}),
                               style=lambda _: {})
    folder = tmp_path / "verified"
    save_revision(folder, parent, source, answer, report)
    assert not report["adopted"] and report["semantic_status"] == "not_assessed"
    assert load_approved_example(folder, "manifest")["after"] == code
    with pytest.raises(ValueError, match="cannot_teach_same_project"):
        load_approved_example(folder, "pagination")
    (folder / "answer.md").write_text("unverified", encoding="utf-8")
    with pytest.raises(ValueError, match="revised_example_mismatch"):
        load_approved_example(folder, "manifest")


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
    assert report["execution"] == dict(user_turns=1, assistant_turns=5, tool_calls=5,
                                      tool_results=5, max_calls=10, stop_reason="answered")


def test_long_tool_execution_is_one_user_turn_and_does_not_invent_a_final_answer():
    from lib.contexts.workflows.api import inspect_cli_trajectory

    def decide(history, _actions):
        call = dict(id=str(len(history)), function=dict(name="shell", arguments='{"command":"inspect"}'))
        return dict(role="assistant", tool_calls=[call]), {}

    result = dict(exit_code=0, stdout="observed", stderr="", truncated=False)
    box = SimpleNamespace(exercise={"task": "inspect"}, actions={"inspect": "Read"}, environment={},
                          digest="before", run=lambda name: dict(result, command=name), verify=lambda: result)
    actor = SimpleNamespace(tools=[], version="fixture", decide=decide)
    practice = RunCliPractice(box, actor)
    trace, report = practice.execute("one", max_calls=256)
    inspected = inspect_cli_trajectory(trace)
    assert inspected["trajectory"] == dict(user_turns=1, assistant_turns=256,
                                           tool_calls=256, tool_results=256)
    assert not inspected["has_final_response"] and not report["answered"]
    assert report["execution"]["stop_reason"] == "call_limit"
    with pytest.raises(ValueError, match="cli_practice_call_limit"):
        practice.execute("over", max_calls=257)
