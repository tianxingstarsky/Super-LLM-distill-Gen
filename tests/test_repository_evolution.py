"""Offline attribution, batch induction and holdout comparisons for repository lessons."""

import json
from types import SimpleNamespace

import pytest

from lib.bootstrap.google_reasoning_bank import google_reasoning_bank_application
from lib.contexts.workflows.application.evolve_repository import (
    propose_repository_evolution,
    repository_trial_lessons,
)
from lib.contexts.workflows.application.repository_learning import (
    select_repository_lessons,
)
from lib.contexts.workflows.domain.cli_repository import (
    repository_verdict,
    suite_evidence,
)
from lib.contexts.workflows.domain.dialogue import dialogue_digest
from lib.contexts.workflows.domain.repository_evolution import (
    compare_repository_trials,
    repository_evolution_decision,
    repository_failure,
)
from lib.prompts.cli_repository import LEARNING_VERSION, VERSION
from lib.contexts.workflows.infrastructure.cli_production_jobs import JobFiles
from lib.contexts.workflows.infrastructure.cli_repository_lessons import (
    verified_previous_failure,
)


def _suite(output="2 passed", code=0):
    return suite_evidence("pytest", dict(stdout=output + " in 0.1s", exit_code=code))


def _summary(*, holdout=None, supplement=None, submitted=True, edited=True):
    baseline = dict(public=_suite(), holdout=_suite("2 failed", 1), supplement=_suite())
    current = dict(
        public=_suite(), holdout=holdout or _suite(), supplement=supplement or _suite()
    )
    if not edited:
        current = {}
    return dict(
        status=repository_verdict(baseline, current, submitted),
        baseline=baseline,
        candidate=current,
        activity=dict(protocol=VERSION, submitted=submitted, files=["private_path.py"]),
        evidence=dict(public="passed" if edited else "untested", checks={}),
        usage=dict(calls=1, unconfirmed=0),
    )


def _attempt(submitted=True):
    return dict(
        receipts=["receipt"],
        submitted=submitted,
        tested_latest=submitted,
        actions=[[dict(action="finish" if submitted else "read")]],
        changed_files=int(submitted),
    )


def test_learning_uses_distinct_problems_once_and_leaves_the_global_bank_unchanged(
    tmp_path,
):
    requests = []

    class Coach:
        client = SimpleNamespace(close=lambda: None)

        def chat(self, messages, **options):
            requests.append(json.dumps(messages))
            if len(requests) > 1:
                return "<no-new-memory/>"
            return (
                "# Memory Item 1\n## Title Verify\n## Description Repair\n## Content Compare behaviour\n\n"
                "# Memory Item 2\n## Title Deliver\n## Description Time\n## Content Reserve a final call"
            )

    bank = google_reasoning_bank_application(
        dict(backend="fixture", model="fixture"),
        root=tmp_path,
        user_key="test",
        client_factory=lambda binding: (Coach(), "fixture"),
    )
    summary = _summary(holdout=_suite("1 failed, 1 passed", 1))
    summary["candidate"]["holdout"]["stdout"] = "private_check"
    failed = repository_failure("private_issue", summary, _attempt())
    missed = repository_failure(
        "another_issue", _summary(edited=False, submitted=False), _attempt(False)
    )
    gap = repository_failure(
        "third", _summary(supplement=_suite("1 passed")), _attempt()
    )
    assert failed["counts"]["independent_failures"] == 1
    assert (
        missed["counts"]["independent_failures"] is None
        and not missed["counts"]["submitted"]
    )
    assert gap["counts"]["missing_tests"] == 1
    batch = [failed, missed, failed, gap]
    proposal = propose_repository_evolution(bank, batch)
    assert len(proposal["episodes"][0]["action_list"]) == 3
    assert proposal["status"] == "candidate" and not proposal["parent_id"]
    assert "private_" not in requests[0] and "independent_failures" in requests[0]
    lessons = repository_trial_lessons(proposal)
    assert select_repository_lessons(bank.experience, lessons)[0]["items"] == [1, 2]
    assert propose_repository_evolution(bank, batch)["id"] == proposal["id"]
    assert len(requests) == 1
    followup = propose_repository_evolution(bank, [failed], parent_id=proposal["id"])
    assert len(requests) == 2 and followup["parent_id"] == proposal["id"]
    assert followup["status"] == "no_update" and not repository_trial_lessons(followup)
    assert not bank.active()["scopes"]


def _arm(issue, summary, *, edition=None, **settings):
    manifest = dict(
        pack="pack-" + issue,
        protocol=VERSION,
        prompt="author",
        model="fixture",
        max_calls=20,
        context_tokens=8192,
        max_tokens=1024,
        lesson_items=[edition] if edition else [],
        demonstration_sha256=edition or "initial",
    )
    manifest.update(settings)
    return dict(issue=issue, summary=summary, manifest=manifest)


def _compare(issue, before, after, *, sources=(), **settings):
    return compare_repository_trials(
        _arm(issue, before),
        _arm(issue, after, edition="candidate", **settings),
        source_issues=sources,
    )


def test_old_author_can_supply_only_confirmed_independent_failures_and_never_a_trial():
    for summary, eligible in [
        (_summary(holdout=_suite("2 failed", 1)), True),
        (_summary(supplement=_suite("1 passed")), False),
        (_summary(submitted=False, edited=False), False),
    ]:
        summary["activity"]["protocol"] = LEARNING_VERSION
        del summary["evidence"]
        assert (
            bool(
                repository_failure(
                    "old", summary, _attempt(summary["activity"]["submitted"])
                )
            )
            == eligible
        )
        assert _compare("old", summary, _summary())["status"] == "inconclusive"


def test_old_test_receipts_bind_all_groups_to_the_actual_pack_and_edits(tmp_path):
    job = JobFiles(tmp_path)
    manifest = dict(pack="recorded", protocol=LEARNING_VERSION)
    job.checkpoint("inputs", manifest, lambda: manifest)
    edits = {"pkg/source.py": "updated"}
    summary = _summary(supplement=_suite("2 failed", 1))
    summary["activity"]["protocol"] = LEARNING_VERSION
    del summary["evidence"]
    submission = dict(
        edits=edits, digest=dialogue_digest(edits), activity=summary["activity"]
    )
    for phase, changes in (("baseline", {}), ("candidate", edits)):
        for group in summary[phase]:
            failed = group == ("holdout" if phase == "baseline" else "supplement")
            run = dict(
                stdout=("2 failed" if failed else "2 passed") + " in 0.1s",
                stderr="",
                exit_code=int(failed),
            )
            job.checkpoint(
                phase + "-" + group, [manifest["pack"], group, changes], lambda: run
            )
    (tmp_path / "submission.json").write_text(json.dumps(submission), encoding="utf-8")
    path = tmp_path / "summary.json"
    path.write_text(json.dumps(summary), encoding="utf-8")
    assert verified_previous_failure(tmp_path) == summary
    changed = dict(summary, candidate=dict(summary["candidate"], supplement=_suite()))
    path.write_text(json.dumps(changed), encoding="utf-8")
    with pytest.raises(ValueError, match="unverified_checks"):
        verified_previous_failure(tmp_path)
    path.write_text(json.dumps(summary), encoding="utf-8")
    edits["pkg/source.py"] = "other"
    submission["digest"] = dialogue_digest(edits)
    (tmp_path / "submission.json").write_text(json.dumps(submission), encoding="utf-8")
    with pytest.raises(ValueError, match="checkpoint_mismatch"):
        verified_previous_failure(tmp_path)


def test_no_learning_or_promotion_from_unresolved_checks_even_after_a_confirmed_failure():
    early = _suite("2 failed", 1)
    for summary in (
        _summary(holdout=early, supplement=_suite("1 skipped, 1 passed")),
        _summary(holdout=early, supplement=_suite("1 failed", 124)),
        dict(_summary(holdout=early), usage=dict(unconfirmed=1, calls=1)),
        dict(
            _summary(holdout=early),
            evidence=dict(public="passed", checks={"1": "unknown"}),
        ),
        dict(status="blocked"),
        dict(status="baseline_inconclusive"),
    ):
        assert repository_failure("source", summary, _attempt()) is None
        assert _compare("task", summary, _summary())["status"] == "inconclusive"
    assert repository_failure("source", _summary(), _attempt()) is None


@pytest.mark.parametrize(
    "settings",
    [
        dict(sources={"task"}),
        dict(model="different"),
        dict(max_calls=80),
        dict(pack="other"),
        dict(protocol="older"),
        dict(demonstration_sha256="initial"),
        dict(lesson_items=[]),
    ],
)
def test_trial_is_independent_and_changes_only_the_lesson(settings):
    control = _summary(holdout=_suite("2 failed", 1))
    assert _compare("task", control, _summary(), **settings)["status"] == "inconclusive"


def test_only_distinct_matched_trials_with_a_new_pass_and_no_regression_can_win():
    failure = _summary(holdout=_suite("2 failed", 1))
    win = _compare("one", failure, _summary())
    tie = _compare("two", _summary(), _summary())
    assert win["status"] == "improved" and tie["status"] == "unchanged"
    assert repository_evolution_decision([win, win], minimum_trials=2) == "pending"
    assert repository_evolution_decision([win, tie], minimum_trials=2) == "adopt"
    assert repository_evolution_decision([tie], minimum_trials=1) == "reject"
    assert (
        repository_evolution_decision([win, dict(tie, pair="other")], minimum_trials=2)
        == "reject"
    )
    partial = _summary(holdout=_suite("1 passed, 1 failed", 1))
    assert _compare("two", failure, partial)["status"] == "unchanged"
    partial["candidate"]["supplement"] = _suite("1 passed, 1 failed", 1)
    regression = _compare("two", failure, partial)
    assert regression["status"] == "regressed"
    assert (
        repository_evolution_decision([win, regression], minimum_trials=2) == "reject"
    )
    changed = _summary()
    changed["baseline"]["holdout"] = _suite("1 passed, 1 failed", 1)
    for uncertain in (
        changed,
        _summary(supplement=_suite("1 passed")),
        dict(_summary(), evidence=dict(public="passed", checks={"1": "failed"})),
    ):
        comparison = _compare("two", failure, uncertain)
        assert comparison["status"] == "inconclusive"
        assert (
            repository_evolution_decision([win, comparison], minimum_trials=2)
            == "reject"
        )
