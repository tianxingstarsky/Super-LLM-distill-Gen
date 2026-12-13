"""Regression checks for unattended recovery and independent release decisions."""

import json
from hashlib import sha256

import pytest

from lib.contexts.workflows.application.produce_cli_delivery import ProduceCliDelivery, recorded_candidate
from lib.contexts.workflows.infrastructure.cli_production_jobs import JobFiles
from lib.contexts.workflows.infrastructure.cli_production_run import consume_inbox
from lib.contexts.workflows.infrastructure.cli_production_store import ProductionStore


def test_restart_preserves_completed_work_and_never_resends_an_uncertain_request(tmp_path):
    source = tmp_path / "queue.jsonl"
    source.write_bytes(b'{"n":1}\n{"id":"repeated","n":1}\n{"n":2}\n[broken\n{"n":3}\n')
    called = []

    def execute(job, row):
        called.append(row["n"])
        if row["n"] == 2:
            pending = job.directory / "original/requests"
            pending.mkdir(parents=True)
            (pending / "01-reviewer.json").write_text('{"status":"submitted"}')
            raise KeyboardInterrupt
        return {
            "messages": [
                {"role": "user", "content": str(row["n"])},
                {"role": "assistant", "content": "complete"},
            ]
        }, []

    with ProductionStore(tmp_path) as store, pytest.raises(KeyboardInterrupt):
        consume_inbox(store, source, execute, 0)
    with ProductionStore(tmp_path) as store:
        result = consume_inbox(store, source, execute, 0)
        assert (result["accepted"], result["quarantined"], result["pending"]) == (2, 2, 0)
        assert result["calls"] == 1
        assert consume_inbox(store, source, execute, 0) == result
    assert called == [1, 2, 3]
    assert "unconfirmed_request" in (tmp_path / "quarantine.jsonl").read_text()


def test_authoritative_failure_blocks_accept_and_rejection_after_revision_does_not_fall_back(tmp_path):
    parent = recorded_candidate(
        {
            "request": "Return a boolean",
            "source": "def f(x): return x",
            "probe": {"function": "f", "public": [], "hidden": ["private"]},
        }
    )
    checks = []
    decisions = []

    def measure(_, source, answer):
        checks.append(source)
        return {
            "probe": {
                "source_sha256": sha256(source.encode()).hexdigest(),
                "public": {},
                "hidden": "private",
                "passed": source != parent["source"],
            },
            "style": {"status": "measured", "format_clean": True, "diagnostics": [], "lint_count": 0},
        }

    def review(stage, **request):
        assert "private" not in json.dumps(request)
        decisions.append(stage)
        if len(decisions) == 1:
            return {"decision": "accept"}
        if stage == "original":
            return dict(decision="revise", source="def f(x): return bool(x)", answer="updated")
        assert not request["allow_edit"]
        return {"decision": "reject"}

    def run(name):
        return ProduceCliDelivery(
            checkpoint=JobFiles(tmp_path / name).checkpoint, measure=measure, review=review, format_source=str
        ).run(parent)

    assert run("wrong-pass") == (None, ["functional_checks"])
    assert run("replacement") == (None, ["semantic_rejection"])
    assert run("replacement") == (None, ["semantic_rejection"])
    assert decisions == ["original", "original", "revision"]
    assert len(checks) == 3


def test_watch_waits_for_missing_backend_and_resumes_pending_job(tmp_path, monkeypatch):
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    (inbox / "source.jsonl").write_bytes(b'{"n":1}\n')
    attempts = []

    def execute(job, row):
        attempts.append(row)
        if len(attempts) == 1:
            raise ValueError("docker_required")
        return None, ["unsupported_project"]

    def clock(_):
        status = json.loads((tmp_path / "summary.json").read_bytes())
        if len(attempts) == 1:
            assert status["status"] == "paused" and status["pending"] == 1
        else:
            (tmp_path / "stop.request").touch()

    monkeypatch.setattr("lib.contexts.workflows.infrastructure.cli_production_run.time.sleep", clock)
    with ProductionStore(tmp_path) as store:
        final = consume_inbox(store, inbox, execute, 20)
        assert final["status"] == "stopped" and final["quarantined"] == 1
        assert attempts == [{"n": 1}, {"n": 1}]


@pytest.mark.parametrize("new_public_failure", [False, True])
def test_a_new_public_regression_gets_a_targeted_correction_but_hidden_cases_stay_hidden(
    tmp_path, new_public_failure
):
    # Optimizing the allocation originally changed the flag but let appended rows leak into the slice.
    old = "def page(rows, cap): return rows[:cap][:2]"
    bad = "def page(rows, cap): return rows[:2]"
    fixed = "def page(rows, cap): return rows[:min(cap, 2)]"
    parent = dict(
        goals=["Return the first two rows inside the snapshot"],
        source=old,
        answer="",
        probe={"function": "page", "public": [], "hidden": ["private"]},
    )
    stages = []

    def measure(_, source, answer):
        failed = source == bad
        public = [0] if failed and new_public_failure else []
        return {
            "probe": {
                "source_sha256": sha256(source.encode()).hexdigest(),
                "public": {"failed_indices": public},
                "passed": not failed,
            },
            "style": {"status": "measured", "format_clean": True, "lint_count": 0, "diagnostics": []},
        }

    def review(stage, **request):
        stages.append(stage)
        if stage == "original":
            return dict(decision="revise", source=bad, answer="One slice")
        if stage == "revision":
            assert request["evidence"]["new_public_failures"] == [0]
            return dict(decision="revise", source=fixed, answer="Bound both ends")
        assert not request["allow_edit"]
        return dict(decision="accept")

    record, issues = ProduceCliDelivery(
        checkpoint=JobFiles(tmp_path).checkpoint, measure=measure, review=review, format_source=str
    ).run(parent)
    if new_public_failure:
        assert stages == ["original", "revision", "correction"]
        assert not issues and fixed in record["messages"][1]["content"]
    else:
        assert stages == ["original"] and record is None and issues == ["functional_checks"]
