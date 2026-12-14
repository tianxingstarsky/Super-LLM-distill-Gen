"""Failure modes of long, model-authored repository changes."""

import json
from types import SimpleNamespace

import pytest

from lib.contexts.workflows.application.repair_repository import RepairRepository, evaluate_repository
from lib.contexts.workflows.domain.cli_repository import RepositoryDraft, suite_evidence, repository_verdict
from lib.contexts.workflows.infrastructure.cli_production_jobs import JobFiles
from lib.contexts.workflows.infrastructure.cli_repository_input import RepositoryPack
from lib.prompts.cli_repository import LEARNING_VERSION, repository_protocol, repository_tools, SYSTEM, VERSION


def _run(output, code=0):
    return dict(stdout=output, stderr="", exit_code=code, truncated=False)


def test_repository_learning_replays_actions_without_copying_the_private_task(tmp_path):
    from lib.bootstrap.google_reasoning_bank import google_reasoning_bank_application
    from lib.contexts.workflows.application.repository_learning import (
        propose_repository_lesson, select_repository_lessons,
    )
    from lib.contexts.workflows.infrastructure.cli_repository_lessons import repository_attempts
    from lib.contexts.workflows.infrastructure.tutor_dialogue_records import RecordedDialogue
    from lib.prompts.cli_repository import repository_demonstrations

    folder = tmp_path / "old" / "author" / "requests"
    folder.mkdir(parents=True)
    action = dict(role="assistant", tool_calls=[dict(id="r", type="function", function=dict(
        name="read", arguments=json.dumps(dict(path="private_test_case.py", first=1, last=5))
    ))])
    endpoint = SimpleNamespace(model="fixture", cap=32000, request=lambda body: dict(
        model="fixture", choices=[dict(message=action, finish_reason="tool_calls")]
    ))
    messages = [dict(role="user", content="private issue text")]
    RecordedDialogue(folder, endpoint).submit(1, "assistant", messages, repository_tools(), tool_choice="required")
    (tmp_path / "old/submission.json").write_text(
        json.dumps(dict(calls=1, edits={}, tested_latest=False, answer=None)), encoding="utf-8"
    )
    attempts = repository_attempts([tmp_path / "old"])
    seen = []

    class Coach:
        client = SimpleNamespace(close=lambda: None)

        def chat(self, messages, **options):
            seen.append(json.dumps(messages))
            return "# Memory Item 1\n## Title Verify\n## Description Repair\n## Content Compare behaviour"

    bank = google_reasoning_bank_application(
        dict(backend="fixture", model="fixture"), root=tmp_path / "bank", user_key="test",
        client_factory=lambda binding: (Coach(), "fixture"),
    )
    lesson = propose_repository_lesson(bank, attempts, outcome="failure", evidence="Only a read. No patch.")
    assert len(seen) == 1 and "read" in seen[0]
    assert "private issue" not in seen[0] and "private_test_case" not in seen[0]
    key = lesson["id"] + ":1"
    chosen = select_repository_lessons(bank.experience, [key])
    assert chosen[0]["sha256"] == lesson["sha256"]
    demo = repository_demonstrations(chosen)
    assert "Compare behaviour" in demo[-1]["content"] and "No patch." not in str(demo)
    with pytest.raises(ValueError, match="invalid_repository_lesson_item"):
        select_repository_lessons(bank.experience, [key, key])
    submission = tmp_path / "old/submission.json"
    original = submission.read_text(encoding="utf-8")
    submission.write_text(json.dumps(dict(json.loads(original), tested_latest="untrusted")), encoding="utf-8")
    with pytest.raises(ValueError, match="repository_lesson_invalid_submission"):
        repository_attempts([tmp_path / "old"])
    submission.write_text(original, encoding="utf-8")
    response = folder / "01-assistant.json"
    response.write_text(response.read_text("utf-8").replace("private_test_case", "altered"), encoding="utf-8")
    with pytest.raises(ValueError, match="changed receipt"):
        repository_attempts([tmp_path / "old"])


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


def _repair(tmp_path, actions, public, experiment, *, version=LEARNING_VERSION, runner="pytest"):
    system, tools = repository_protocol(version)
    observations = []
    examples = [dict(role="user", content="different issue"), dict(role="assistant", content="example")]

    def submit(index, role, messages, tools, **kwargs):
        if index == 1:
            assert messages == [
                dict(role="system", content=system),
                *examples,
                dict(role="user", content="repair pkg"),
            ]
        name, args = actions[index - 1]
        call = dict(id=str(index), function=dict(name=name, arguments=json.dumps(args)))
        return dict(finish_reason="tool_calls", message=dict(role=role, tool_calls=[call]))

    agent = RepairRepository(
        RepositoryDraft({"pkg/a.py": "a=1", "pkg/b.py": "b=1"}, "pkg"),
        dialogue=SimpleNamespace(submit=submit),
        system=system,
        tools=tools,
        public=public,
        experiment=experiment,
        checkpoint=JobFiles(tmp_path).checkpoint,
        progress=lambda index, fn, result, draft: observations.append(result),
        learning=True,
        recovery=version == VERSION,
        runner=runner,
        reserve_delivery=True,
        demonstrations=examples,
    )
    return agent.run("repair pkg", len(actions)), observations


def test_public_success_does_not_hide_a_regression_and_restore_recovers_the_tested_patch(tmp_path):
    code = "from pkg.a import a\nassert a == 2"
    submit = "finish", dict(answer="Updated a")
    actions = [
        ("edit", dict(path="pkg/a.py", before="1", after="2")),
        ("experiment", dict(code=code, retain=True)),
        ("test", {}),
        ("edit", dict(path="pkg/a.py", before="2", after="3")),
        ("test", {}),
        submit,
        ("history", {}),
        ("restore", dict(revision=99)),
        ("restore", dict(revision=1)),
        ("edit", dict(path="pkg/b.py", before="1", after="2")),
        ("edit", dict(path="pkg/b.py", before="2", after="1")),
        submit,
    ]
    public, experiments = [], []

    def regression(changes):
        public.append(changes.copy())
        return _run("1 passed in 0.2s")

    def example(changes, script):
        experiments.append((changes.copy(), script))
        return _run("") if changes["pkg/a.py"] == "a=2" else _run("AssertionError", 1)

    submission, feedback = _repair(tmp_path, actions, regression, example)
    assert feedback[1]["check"] == 1
    assert feedback[4]["exit_code"] == 0 and feedback[4]["last_passing_revision"] == 1
    assert feedback[4]["retained_checks"][0]["status"] == "failed"
    assert "error" in feedback[5]
    assert feedback[6]["revisions"][2]["checks"] == {"1": "failed"}
    assert feedback[7]["error"] and feedback[7]["revision"] == 2
    assert feedback[8]["public_exit_code"] == 0
    assert feedback[10]["revisited"] and submission["revision"] == 1
    assert submission["answer"] and submission["edits"] == {"pkg/a.py": "a=2"}
    assert submission["revisions"][3]["parent"] == 1
    assert submission["digest"] == submission["revisions"][1]["digest"]
    assert submission["retained_checks"][0]["status"] == "passed"
    assert _repair(tmp_path, actions, regression, example) == (submission, feedback)
    assert public == [{"pkg/a.py": "a=2"}, {"pkg/a.py": "a=3"}]
    assert experiments == [(changes, code) for changes in public]
    pack = SimpleNamespace(
        runner="pytest",
        targets=["public", "holdout"],
        digest="input",
        confirm=lambda: None,
        check=lambda suite, changes: (
            _run("1 failed in 0.2s", 1) if suite == "holdout" else _run("1 passed in 0.2s")
        ),
    )
    assert evaluate_repository(pack, JobFiles(tmp_path), lambda: submission)["status"] == "holdout_failed"


def test_restored_code_cannot_borrow_later_assertions_or_lock_in_a_bad_assumption(tmp_path):
    code = "from pkg.a import a\nassert a == 3"
    actions = [
        ("edit", dict(path="pkg/a.py", before="1", after="2")),
        ("test", {}),
        ("experiment", dict(code='print("assert")', retain=True)),
        ("experiment", dict(code="assert False", retain=True)),
        ("edit", dict(path="pkg/a.py", before="2", after="3")),
        ("experiment", dict(code=code, retain=True)),
        ("restore", dict(revision=1)),
        ("finish", dict(answer="stale")),
        ("test", {}),
        ("retire", dict(check=1, reason=" ")),
        ("retire", dict(check=1, reason="The issue does not require 3.")),
        ("finish", dict(answer="Restored and checked the narrower change.")),
    ]

    def example(changes, script):
        if script == "assert False":
            return _run("AssertionError", 1)
        assert script == code
        return _run("") if changes["pkg/a.py"] == "a=3" else _run("", 124)

    submission, feedback = _repair(tmp_path, actions, lambda changes: _run("1 passed in 0.2s"), example)
    assert "error" in feedback[2] and not feedback[3]["retained"]
    assert "error" in feedback[7] and feedback[7]["retained_checks"][0]["status"] == "unknown"
    assert feedback[8]["retained_checks"][0]["exit_code"] == 124 and "error" in feedback[9]
    assert submission["answer"] == actions[-1][1]["answer"] and not submission["retained_checks"]
    assert submission["retired_checks"] == [
        dict(
            check=1,
            revision=2,
            code=code,
            retired_revision=1,
            status="unknown",
            reason=actions[10][1]["reason"],
        )
    ]


def test_reserved_replay_is_bounded_and_available_after_eight_experiments(tmp_path):
    scripts = ["from pkg.a import a\nassert a == 2", "from pkg.b import b\nassert b > 0"]
    actions = [
        ("edit", dict(path="pkg/a.py", before="1", after="2")),
        *(("experiment", dict(code=code, retain=True)) for code in scripts),
        ("experiment", dict(code="assert 1", retain=True)),
        *(("experiment", dict(code=f"print({n})", retain=False)) for n in range(7)),
        ("edit", dict(path="pkg/b.py", before="1", after="2")),
        ("finish", dict(answer="Checked both.")),
    ]
    executed = []

    def example(changes, code):
        executed.append(code)
        return _run("")

    submission, feedback = _repair(tmp_path, actions, lambda changes: _run("1 passed in 0.2s"), example)
    assert "error" in feedback[3] and "error" in feedback[-3]
    assert len(executed) == 10 and executed[-2:] == scripts
    assert submission["answer"] and feedback[-2]["workspace_regression"]["retained_checks"] == [
        {"check": 1, "status": "passed"},
        {"check": 2, "status": "passed"},
    ]


def test_failed_script_blocks_delivery_until_it_passes_on_the_corrected_code(tmp_path):
    script = "from pkg.a import a\nassert a == 3, a"
    actions = [
        ("edit", dict(path="pkg/a.py", before="1", after="2")),
        ("experiment", dict(code=script, retain=True)),
        ("test", {}),
        ("finish", dict(answer="This revision passed.")),
        ("edit", dict(path="pkg/a.py", before="2", after="3")),
        ("finish", dict(answer="Corrected and checked a.")),
    ]

    def example(changes, code):
        assert code == script
        return _run("") if changes["pkg/a.py"] == "a=3" else _run("AssertionError: 2", 1)

    def public(changes):
        return dict(_run(""), stderr="Ran 116 tests in 1s\n\nOK\n")

    submission, feedback = _repair(tmp_path, actions, public, example, version=VERSION, runner="django")
    assert feedback[1]["retained"] and feedback[1]["status"] == "failed"
    assert feedback[2]["evidence"]["public"] == "passed"
    assert feedback[2]["evidence"]["checks"] == {"1": "failed"} and "error" in feedback[3]
    assert submission["answer"] == actions[-1][1]["answer"]
    assert submission["revisions"][1]["checks"] == {"1": "failed"}
    assert submission["evidence"]["checks"] == {"1": "passed"}


def test_last_call_restores_only_a_patch_with_the_same_checks_verified(tmp_path):
    script = "from pkg.a import a\nassert a == 2"
    actions = [
        ("edit", dict(path="pkg/a.py", before="1", after="2")),
        ("experiment", dict(code=script, retain=True)),
        ("test", {}),
        ("edit", dict(path="pkg/a.py", before="2", after="3")),
        ("test", {}),
        ("history", {}),
        ("finish", dict(answer="Kept a=2. The later change broke the assertion.")),
    ]
    tested = []

    def example(changes, code):
        tested.append(changes.copy())
        return _run("") if changes["pkg/a.py"] == "a=2" else _run("AssertionError", 1)

    def public(changes):
        return _run("1 passed in 0.2s")

    submission, feedback = _repair(tmp_path, actions, public, example, version=VERSION)
    assert feedback[4]["evidence"]["restore_revision"] == 1
    assert (
        feedback[5]["recovery"]
        == submission["recovery"]
        == dict(from_revision=2, to_revision=1, public="passed", checks={"1": "failed"})
    )
    assert feedback[5]["evidence"]["revision"] == 1 and submission["edits"] == {"pkg/a.py": "a=2"}
    assert submission["answer"] and submission["evidence"]["checks"] == {"1": "passed"}
    assert _repair(tmp_path, actions, public, example, version=VERSION) == (submission, feedback)
    assert tested == [{"pkg/a.py": "a=2"}, {"pkg/a.py": "a=3"}]


@pytest.mark.parametrize("exit_code,expected", [(1, "failed"), (124, "unknown")])
def test_unverified_old_revision_cannot_rescue_a_failed_or_timed_out_script(tmp_path, exit_code, expected):
    actions = [
        ("edit", dict(path="pkg/a.py", before="1", after="2")),
        ("test", {}),
        ("edit", dict(path="pkg/a.py", before="2", after="3")),
        ("experiment", dict(code="from pkg.a import a\nassert a == 4", retain=True)),
        ("finish", dict(answer="Unverified.")),
    ]
    submission, feedback = _repair(
        tmp_path,
        actions,
        lambda changes: _run("1 passed in 0.2s"),
        lambda changes, code: _run("", exit_code),
        version=VERSION,
    )
    assert "recovery" not in submission and submission["revision"] == 2
    assert not submission["answer"] and "error" in feedback[-1]
    pack = SimpleNamespace(
        runner="pytest",
        targets=["public", "holdout"],
        digest="input",
        confirm=lambda: None,
        check=lambda suite, changes: (
            _run("1 failed in 0.2s", 1) if suite == "holdout" and not changes else _run("1 passed in 0.2s")
        ),
    )
    summary = evaluate_repository(pack, JobFiles(tmp_path), lambda: submission)
    assert summary["status"] == "incomplete" and summary["evidence"]["checks"] == {"1": expected}


def test_skipped_public_run_cannot_support_delivery_or_restore(tmp_path):
    actions = [
        ("edit", dict(path="pkg/a.py", before="1", after="2")),
        ("test", {}),
        ("finish", dict(answer="The exit code was zero.")),
        ("edit", dict(path="pkg/a.py", before="2", after="3")),
        ("finish", dict(answer="Unverified.")),
    ]

    def public(changes):
        return _run("1 skipped in 0.2s") if changes["pkg/a.py"] == "a=2" else _run("1 failed in 0.2s", 1)

    submission, feedback = _repair(tmp_path, actions, public, None, version=VERSION)
    assert feedback[1]["evidence"]["public"] == "inconclusive" and "error" in feedback[2]
    assert not submission["answer"] and "recovery" not in submission


def test_last_experiment_import_error_allows_one_corrected_assertion(tmp_path):
    incorrect = "from pkg.a import value\nassert value == 2"
    corrected = "from pkg.a import a\nassert a == 2"
    actions = [
        ("edit", dict(path="pkg/a.py", before="1", after="2")),
        *(("experiment", dict(code=f"print({n})", retain=False)) for n in range(7)),
        ("experiment", dict(code=incorrect, retain=True)),
        ("retire", dict(check=1, reason="The export is a, not value.")),
        ("experiment", dict(code="assert (", retain=True)),
        ("experiment", dict(code=corrected, retain=True)),
        ("experiment", dict(code="assert True", retain=True)),
        ("finish", dict(answer="Verified the actual export.")),
    ]
    executed = []

    def example(changes, code):
        executed.append(code)
        return _run("ImportError: cannot import name 'value'", 1) if code == incorrect else _run("")

    submission, feedback = _repair(
        tmp_path,
        actions,
        lambda changes: _run("1 passed in 0.2s"),
        example,
        version=VERSION,
    )
    assert feedback[8]["evidence"]["repair_available"]
    assert feedback[10]["status"] == "not_run" and not feedback[10]["retained"]
    assert len(executed) == 9 and executed[-1] == corrected and "error" in feedback[-2]
    assert submission["answer"] and submission["evidence"]["checks"] == {"2": "passed"}
    assert submission["retired_checks"][0]["code"] == incorrect
    assert submission["retired_checks"][0]["status"] == "failed"
