"""Failure modes of long, model-authored repository changes."""

import json
from types import SimpleNamespace

import pytest

from lib.contexts.workflows.application.repair_repository import RepairRepository, evaluate_repository
from lib.contexts.workflows.domain.cli_repository import RepositoryDraft, suite_evidence, repository_verdict
from lib.contexts.workflows.infrastructure.cli_production_jobs import JobFiles
from lib.contexts.workflows.infrastructure.cli_repository_input import RepositoryPack
from lib.prompts.cli_repository import repository_tools, SYSTEM


def _run(output, code=0):
    return dict(stdout=output, stderr="", exit_code=code, truncated=False)


def test_only_exact_edits_to_implementation_survive():
    draft = RepositoryDraft(
        {
            "pkg/a.py": "a = 1\n",
            "pkg/b.py": "b = 1\n",
            "pkg/test/runner.py": "old",
            "pkg/tests/test_b.py": "old",
        },
        "pkg",
    )
    for path in ("pkg/test/runner.py", "pkg/tests/test_b.py", "../prefix.py"):
        with pytest.raises(ValueError):
            draft.edit(path, "old", "pass")
    assert draft.edit("pkg/a.py", "1", "(")["error"] == "not_applied"
    assert not draft.changes
    draft.edit("pkg/a.py", "1", "2")
    draft.edit("pkg/b.py", "1", "3")
    assert "+b = 3" in draft.diff()
    assert draft.read("pkg/a.py", 1.0, 10)["lines"] == "1 a = 2"
    draft.edit("pkg/a.py", "2", "1")
    assert list(draft.changes) == ["pkg/b.py"]
    assert draft.search("b = 3", "*.py", patterns=True)["matches"] == ["pkg/b.py:1: b = 3"]
    assert not draft.search("b = 3", "*.py")["matches"]


def test_repeat_checks_cached_and_finish_requires_current_passing_revision(tmp_path):
    def edit(number):
        return "edit", dict(path="pkg/a.py", before=str(number), after=str(number + 1))

    submit = ("finish", dict(answer="done"))
    actions = [edit(1), ("test", {}), submit, ("test", {}), edit(2), submit, ("test", {}), submit]

    def submit_call(index, role, messages, tools, **kwargs):
        name, args = actions[index - 1]
        call = dict(id=str(index), function=dict(name=name, arguments=json.dumps(args)))
        return dict(finish_reason="tool_calls", message=dict(role=role, tool_calls=[call]))

    public = []

    def check(changes):
        public.append(changes.copy())
        return _run("1 failed in 1s", 1) if len(public) == 1 else _run("1 passed in 1s")

    for _ in range(2):
        agent = RepairRepository(
            RepositoryDraft({"pkg/a.py": "a = 1\n"}, "pkg"),
            dialogue=SimpleNamespace(submit=submit_call),
            system=SYSTEM,
            tools=repository_tools(),
            public=check,
            checkpoint=JobFiles(tmp_path).checkpoint,
            progress=lambda *args: None,
        )
        delivery = agent.run("repair", len(actions))
        assert delivery["answer"] == "done" and delivery["calls"] == len(actions)
    assert public == [{"pkg/a.py": "a = 2\n"}, {"pkg/a.py": "a = 3\n"}]


def test_missing_results_skip_and_non_reproduced_failure_are_inconclusive(tmp_path):
    for output in ("", "0 passed in 3s", "1 skipped in 0.6s"):
        assert suite_evidence("pytest", _run(output))["status"] == "inconclusive"
    run = dict(_run(""), stderr="Ran 2 tests in 0.05s\n\nOK (skipped=1)\n")
    assert suite_evidence("django", run)["status"] == "inconclusive"
    pack = SimpleNamespace(
        runner="pytest",
        targets=["public", "holdout"],
        digest="input",
        confirm=lambda: None,
        check=lambda *args: _run("3 passed in 0.2s"),
    )
    status = evaluate_repository(pack, JobFiles(tmp_path), lambda: pytest.fail("unexpected model call"))
    assert status["status"] == "baseline_inconclusive"
    passed = suite_evidence("pytest", _run("3 passed in 0.2s"))
    failed = suite_evidence("pytest", _run("1 failed, 2 passed in 0.2s", 1))
    base = dict(public=passed, holdout=failed)
    assert repository_verdict(base, base, True) == "holdout_failed"
    assert (
        repository_verdict(base, dict(public=passed, holdout=dict(passed, total=2)), True)
        == "holdout_count_changed"
    )
    assert repository_verdict(base, dict(public=passed, holdout=passed), True) == "checks_passed"


def test_private_tests_are_outside_view_and_part_of_task_identity(tmp_path):
    for folder in ("src/pkg", "deps", "overlay/tests"):
        (tmp_path / folder).mkdir(parents=True)
    (tmp_path / "src/pkg/a.py").write_text("a=0")
    extra = tmp_path / "overlay/tests/test_a.py"
    extra.write_text("assert False")
    (tmp_path / "task.json").write_text(
        json.dumps(
            dict(
                problem="repair",
                package="pkg",
                runner="pytest",
                source="src",
                public=["test.py"],
                holdout=["tests/test_a.py"],
            )
        )
    )
    pack = RepositoryPack(tmp_path, tmp_path / "deps")
    assert list(pack.files) == ["pkg/a.py"]
    extra.write_text("assert True")
    assert pack.digest != RepositoryPack(tmp_path, tmp_path / "deps").digest
    (tmp_path / "deps/foo.py").write_text("x=1")
    with pytest.raises(ValueError, match="repository_changed"):
        pack.confirm()


def test_patched_suite_never_requires_obsolete_assertions_in_public_regression(tmp_path):
    for directory in ("src/pkg", "src/tests", "overlay/tests", "deps"):
        (tmp_path / directory).mkdir(parents=True)
    (tmp_path / "src/pkg/m.py").write_text("x=0")
    (tmp_path / "src/tests/test_m.py").write_text(
        "def test_old(): assert x is None\ndef test_stable(): assert y"
    )
    (tmp_path / "overlay/tests/test_m.py").write_text(
        "def test_old(): assert x is False\n\ndef test_stable(): assert y\ndef test_new(): assert z"
    )
    suite = ["tests/test_m.py::test_" + name for name in ("old", "stable", "new")]
    config = dict(package="pkg", source="src", runner="pytest", problem="repair", patched_pytest=suite)
    (tmp_path / "task.json").write_text(json.dumps(config))
    pack = RepositoryPack(tmp_path, tmp_path / "deps")
    assert pack.targets == {"public": [suite[1]], "holdout": suite}
    hidden = tmp_path / "overlay/tests/test_audit.py"
    hidden.write_text("def test_pi_comparison(): assert False")
    extra = RepositoryPack(tmp_path, tmp_path / "deps")
    assert extra.targets["additional"] == ["tests/test_audit.py::test_pi_comparison"]
    assert extra.targets["holdout"] == suite and "tests/test_audit.py" not in extra.files
    config["supplement"] = ["tests/test_audit.py"]
    (tmp_path / "task.json").write_text(json.dumps(config))
    assert "additional" not in RepositoryPack(tmp_path, tmp_path / "deps").targets
    config["patched_pytest"].append("tests/test_m.py::test_typo")
    (tmp_path / "task.json").write_text(json.dumps(config))
    with pytest.raises(ValueError, match="unknown_patched_test"):
        RepositoryPack(tmp_path, tmp_path / "deps")


def test_reserved_delivery_checks_the_whole_last_edit_group(tmp_path):
    checked = []

    def respond(index, role, messages, tools, **kwargs):
        if index == 1:
            actions = [
                ("edit", {"path": path, "before": "1", "after": "2"}) for path in ("pkg/a.py", "pkg/b.py")
            ]
        else:
            assert [item["function"]["name"] for item in tools] == ["finish"]
            assert json.loads(messages[-1]["content"])["workspace_regression"]["exit_code"] == 0
            actions = [("finish", {"answer": "Tested both changes. Additional coverage unknown."})]
        calls = [
            dict(id=f"{index}-{n}", function=dict(name=name, arguments=json.dumps(args)))
            for n, (name, args) in enumerate(actions)
        ]
        return dict(finish_reason="tool_calls", message=dict(role=role, tool_calls=calls))

    def public(changes):
        checked.append(changes.copy())
        return _run("1 passed in 0.2s")

    agent = RepairRepository(
        RepositoryDraft({"pkg/a.py": "x=1", "pkg/b.py": "x=1"}, "pkg"),
        dialogue=SimpleNamespace(submit=respond),
        system=SYSTEM,
        tools=repository_tools(),
        public=public,
        checkpoint=JobFiles(tmp_path).checkpoint,
        progress=lambda *argv: None,
        reserve_delivery=True,
    )
    sub = agent.run("update both", 2)
    assert sub["answer"] and sub["tested_latest"] and sub["calls"] == 2
    assert checked == [{"pkg/a.py": "x=2", "pkg/b.py": "x=2"}]
