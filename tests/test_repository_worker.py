"""Exercise the actual SQLite queues across restarts. No model or Docker calls."""

import json
from types import SimpleNamespace

import pytest

from lib.bootstrap.cli_repository_worker import (
    LocalRepositoryWorker,
    run_repository_worker,
)
from lib.contexts.workflows.domain.dialogue import dialogue_digest
from lib.contexts.workflows.infrastructure.cli_production_jobs import JobFiles
from lib.contexts.workflows.infrastructure.cli_repository_queue import RepositoryQueue


def _paths(root):
    for name in ("inbox", "projects", "dependencies"):
        (root / name).mkdir(exist_ok=True)
    return dict(
        inbox=root / "inbox",
        projects=root / "projects",
        dependencies=root / "dependencies",
        out=root / "queue",
        local_url="http://127.0.0.1:8080",
        model="local",
        context_tokens=262144,
        max_tokens=250000,
        trial_size=2,
    )


def test_worker_resumes_existing_plan_isolates_bad_input_and_does_not_repeat_unknown_request(
    tmp_path, monkeypatch
):
    settings = _paths(tmp_path)
    inbox, queue = settings["inbox"], settings["out"]
    (inbox / "batch.jsonl").write_text(
        'invalid\n{"project":"../outside"}\n{"project":"first"}\n{"project":"next"}\n'
        '{"id":"reissued","project":"first"}\n',
        encoding="utf-8",
    )
    attempts = []
    real_load = LocalRepositoryWorker.load

    def load(worker, row):
        if row["project"].startswith("."):
            return real_load(worker, row)
        return SimpleNamespace(problem=row["project"], digest=dialogue_digest(row))

    def dispatch(pack, *, out, before_request, **options):
        attempts.append(pack.problem)
        if pack.problem == "first":
            receipts = out / "author/requests"
            receipts.mkdir(parents=True)
            (receipts / "01-assistant.json").write_text('{"status":"submitted"}')
            (queue / "stop.request").touch()
            before_request(2)
            pytest.fail("stop was ignored")
        (out / "inputs.json").write_text('{"output":{}}')
        return dict(status="checks_passed")

    monkeypatch.setattr(LocalRepositoryWorker, "load", load)
    monkeypatch.setattr(
        "lib.bootstrap.cli_repository_worker.run_repository_pack", dispatch
    )
    paused = run_repository_worker(**settings)
    assert paused["status"] == "stopped" and paused["pending"] == 2
    assert paused["calls"] == paused["arms"]["control"]["unconfirmed"] == 1
    (queue / "stop.request").unlink()
    final = run_repository_worker(**settings)
    assert (
        final["accepted"] == 1
        and final["quarantined"] == 3
        and final["unconfirmed_jobs"] == 1
    )
    assert run_repository_worker(**settings) == final
    assert attempts == ["first", "next"]
    with pytest.raises(ValueError, match="checkpoint_mismatch"):
        run_repository_worker(**dict(settings, model="changed"))


def test_crash_during_induction_and_adoption_never_change_an_inflight_plan(tmp_path):
    def seed(queue, names):
        with queue.db:
            for name in names:
                queue.remember(dict(issue=dialogue_digest(name)))
        return queue.begin_cycle(2)

    with RepositoryQueue(tmp_path) as store:
        store.initialize()
        seed(store, ["unknown-a", "unknown-b"])
    with RepositoryQueue(tmp_path) as store:
        store.initialize()
        store.recover_learning()
        assert store.progress()["cycles"] == {"blocked": 1}
        assert not store.begin_cycle(2)
        cycle = seed(store, ["first", "second"])
        JobFiles(tmp_path / "cycles" / str(cycle["id"])).checkpoint(
            "proposal", cycle, lambda: ["edition:1"]
        )
    with RepositoryQueue(tmp_path) as store:
        store.initialize()
        store.recover_learning()
        assert (
            store.plan("source", SimpleNamespace(problem="first", digest="a"))["trial"]
            is None
        )
        task = SimpleNamespace(problem="third", digest="b")
        plan = store.plan("key", task)
        assert plan["stable"] == [] and plan["trial"]["lessons"] == ["edition:1"]
        with pytest.raises(ValueError, match="pack_changed"):
            store.plan("key", SimpleNamespace(problem="third", digest="drifted"))
        with pytest.raises(ValueError, match="production_job_not_pending"):
            store.complete(
                "absent", None, ["incomplete"], None, (cycle["id"], [], "adopt")
            )
        assert store.active() == []
        with store.db:
            store.decide(cycle["id"], [], "adopt")
        assert store.plan("key", task) == plan
        assert store.plan("future", SimpleNamespace(problem="fourth", digest="c"))[
            "stable"
        ] == ["edition:1"]
        new = seed(store, ["fifth", "sixth"])
        assert new["parent"] == "edition"
        store.end_cycle(new["id"], ["second:1"])
        with store.db:
            store.decide(new["id"], [], "reject")
        assert store.active() == ["edition:1"]


def test_contrast_reserves_one_issue_without_consuming_failures_or_reusing_the_source(tmp_path):
    with RepositoryQueue(tmp_path) as store:
        store.initialize()
        group = dict(issue=dialogue_digest("source"), episodes=[{"id": "a"}, {"id": "b"}])
        with store.db:
            store.remember(dict(issue="ordinary"))
            store.remember(group)
        cycle = store.begin_cycle(3)
        assert cycle["failures"] == [group]
        store.end_cycle(cycle["id"], ["contrast:1"])
        assert store.progress()["waiting_failures"] == 1
        source = store.plan("seen", SimpleNamespace(problem="source", digest="a"))
        assert not source["trial"] and source["exclude_comparison"]
        task = SimpleNamespace(problem="future", digest="b")
        assert store.plan("future", task)["trial"]["sources"] == [group["issue"]]
        with store.db:
            store.remember(dict(issue=dialogue_digest("future")))
        assert not store.plan("future", task)["trial"]


def test_adaptive_recovers_only_a_checked_patch_and_counts_every_arm_once(tmp_path, monkeypatch):
    settings = dict(_paths(tmp_path), matts="adaptive", evolve_after=0)
    queue = settings["out"]
    (settings["inbox"] / "batch.jsonl").write_text('{"project":"easy"}\n{"project":"hard"}\n')
    monkeypatch.setattr(LocalRepositoryWorker, "load", lambda _, row: SimpleNamespace(
        problem=row["project"], digest=dialogue_digest(row)
    ))
    attempts = []

    def dispatch(pack, *, out, capture_draft=None, resume_draft=None, **kwargs):
        attempts.append((pack.problem, out.name))
        if capture_draft:
            capture_draft(original=pack.problem)
        else:
            assert resume_draft == {"original": "hard"}
        (out / "inputs.json").write_text('{"output":{}}')
        requests = out / "author/requests"
        requests.mkdir(parents=True)
        (requests / "01-assistant.json").write_text(json.dumps(dict(
            status="complete", response=dict(usage=dict(total_tokens=17)), elapsed_seconds=0.5
        )))
        good = dict(status="passed", total=2, failures=0, errors=0, skipped=0, exit_code=0, ok=True)
        bad = dict(good, status="failed", failures=1, exit_code=1, ok=False)
        failed = pack.problem == "hard" and out.name == "control"
        return dict(
            status="holdout_failed" if failed else "checks_passed",
            baseline=dict(public=good, holdout=bad),
            candidate=dict(public=good, holdout=bad if failed else good),
            usage=JobFiles(out).usage(), activity=dict(submitted=True),
            evidence=dict(public="passed", checks={}),
        )

    monkeypatch.setattr("lib.bootstrap.cli_repository_worker.run_repository_pack", dispatch)
    report = run_repository_worker(**settings)
    assert report == run_repository_worker(**settings)
    assert attempts == [("easy", "control"), ("hard", "control"), ("hard", "refine")]
    assert report["accepted"] == 2 and report["total_tokens"] == 51
    assert report["exploration"] == dict(tasks=1, first_pass=0, recovered=1, unresolved=0)
    assert "/refine/submission.json" in (queue / "accepted.jsonl").read_text()
    with pytest.raises(ValueError, match="checkpoint_mismatch"):
        run_repository_worker(**dict(settings, matts="parallel"))
