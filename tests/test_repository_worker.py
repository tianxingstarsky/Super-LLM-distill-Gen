"""Exercise the actual SQLite queues across restarts. No model or Docker calls."""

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
