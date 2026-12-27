"""The product control protocol is stable without any harness or Node runtime."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest
from filelock import FileLock

from lib.contexts.workflows.infrastructure.run_discussion import (
    post_discussion, post_lead_reply, read_discussion, review_discussion,
)
from lib.domain.control_protocol import ACTIONS, PROTOCOL, VERSION, validate_request
from lib.infrastructure.workflow_control import WorkflowControl, read_events
from lib.infrastructure.workflow_stream_journal import StreamJournal
from lib.infrastructure.training_workflow import atomic_json, digest, run_path

ROOT = Path(__file__).resolve().parent.parent
RUN = "a" * 32


def request(action="capabilities", params=None, request_id="test-1"):
    return {"protocol": PROTOCOL, "version": VERSION, "request_id": request_id,
            "action": action, "params": params or {}}


def cli(value, root, *, mutations=False, only_run=None, agent="", parent_agent=""):
    command = [sys.executable, "-m", "lib.control", "--root", str(root)]
    if only_run is not None:
        command.extend(["--only-run", only_run])
    if mutations:
        command.append("--allow-mutations")
    if agent:
        command.extend(["--agent", agent])
    if parent_agent:
        command.extend(["--parent-agent", parent_agent])
    result = subprocess.run(command, cwd=ROOT, input=json.dumps(value), capture_output=True,
                            env=dict(os.environ, DATAFORGE_AGENT="", DATAFORGE_PARENT_AGENT=""),
                            encoding="utf-8", timeout=30)
    # Exactly one JSON value, never old CLI banners or provider debug output.
    return result, json.loads(result.stdout)


@pytest.mark.parametrize("patch", [
    {"version": True}, {"version": 2}, {"protocol": "dsh"}, {"action": "gate.approve"},
    {"action": "backend.read_keys"}, {"request_id": "../key"}, {"request_id": "x" * 129},
    {"request_id": {"secret": "value"}}, {"params": []}, {"params": {"shell": "pwd"}}, {"extra": 1},
])
def test_unknown_or_ambiguous_protocol_rejected(patch):
    with pytest.raises(ValueError):
        validate_request({**request(), **patch})


@pytest.mark.parametrize("action,params", [
    ("runs.inspect", {"run_id": "../private"}), ("runs.preview", {"run_id": RUN}),
    ("runs.events", {"run_id": RUN, "offset": True}), ("runs.list", {"limit": 101}),
    ("runs.list", {"limit": 0}), ("runs.stream_delta", {"run_id": RUN}),
    ("runs.stream_delta", {"run_id": RUN, "request_id": "a", "limit_bytes": 65537}),
    ("models.limit", {"backend": "b", "model": "m", "max_concurrency": True}),
    ("models.limit", {"backend": "b", "model": "m", "max_concurrency": 257}),
    ("runs.create", {"recipe": {"api_key": "do-not-pass-keys"}}),
    ("runs.create", {"recipe": {"run_id": RUN}}),
    ("runs.live", {"run_id": RUN, "limit": 21}),
    ("runs.supervise", {"run_ids": []}), ("runs.supervise", {"run_ids": RUN}),
    ("runs.supervise", {"run_ids": [RUN], "wait_seconds": 301}),
    ("runs.supervise", {"run_ids": [RUN, RUN]}), ("runs.supervise", {"run_ids": [RUN, "../other"]}),
    ("runs.supervise", {"run_ids": [f"{i:032x}" for i in range(17)]}),
])
def test_action_parameters_fail_before_dispatch(action, params):
    with pytest.raises(ValueError):
        validate_request(request(action, params))


@pytest.mark.parametrize("action,params", [
    ("runs.list", {}), ("runs.create", {"recipe": {"targets": ["sft"]}}),
    ("runs.execute", {"run_id": "b" * 32}), ("runs.supervise", {"run_ids": [RUN, "b" * 32]}),
    ("runs.activity", {"run_id": "b" * 32}),
    ("runs.discussion", {"run_id": "b" * 32}), ("runs.advise", {"run_id": "b" * 32, "text": "check"}),
    ("models.limit", {"backend": "shared", "model": "m", "max_concurrency": 2}),
])
def test_single_run_scope_rejects_sibling_and_workspace_actions(action, params):
    with pytest.raises(ValueError, match="control_run_out_of_scope"):
        validate_request(request(action, params), only_run=RUN)


def test_delegated_monitor_reads_live_receipts_without_cross_run_cancellation(tmp_path):
    output = tmp_path / "data/output"
    sibling = "b" * 32
    run, other = run_path(output, RUN), run_path(output, sibling)
    run.mkdir(parents=True)
    other.mkdir()
    recipe = {"targets": ["sft"], "brief": "private-material"}
    tool = {"kind": "knowledge_agent_tool_completed", "stage": "director", "tool": "lookup",
            "result_sha256": digest("private-material")}
    choice = {"kind": "lead_lessons", "route": "document_reading", "status": "selected",
              "sources": [digest("lesson")], "review": "private-material"}
    proposal = {"kind": "lead_lesson_proposed", "route": "document_reading", "proposal": digest("proposal")}
    state = {"id": RUN, "status": "running", "attempt": 1, "recipe_hash": digest(recipe),
             "stages": {"sft": {"status": "running", "done": 2, "total": 4}},
             "events": [tool, choice, proposal, *[{"kind": "model_started", "role": "generation"}] * 5],
             "production_lead": {"goal": {"objective": "private-material", "conversation": {
                 "recent_failures": [{"id": "case-2", "reason": "unassessed"}]}}}}
    atomic_json(run / "recipe.json", recipe)
    atomic_json(run / "state.json", state)
    atomic_json(other / "recipe.json", {})
    atomic_json(other / "state.json", {**state, "id": sibling})
    _, scoped = cli(request(), tmp_path, only_run=RUN)
    assert set(scoped["data"]["mutations"]) == {"runs.execute", "runs.cancel", "runs.advise"}
    assert scoped["data"]["requires_only_run"] == ["runs.advise"]
    assert "runs.list" not in scoped["data"]["actions"]
    _, rejected = cli(request("runs.cancel", {"run_id": sibling}), tmp_path, mutations=True, only_run=RUN)
    assert rejected["error"]["code"] == "control_run_out_of_scope"
    assert not (other / "cancel.json").exists()
    journal = StreamJournal(run, stage="sft", role="generation", unit="case-3", run_attempt=1)
    with FileLock(run / ".run.lock"):
        journal({"type": "start"})
        try:
            journal({"type": "delta", "channel": "reasoning", "text": "private-material"})
            ids = [sibling, "c" * 32, RUN]
            result, report = cli(request("runs.supervise", {"run_ids": ids}), tmp_path)
            assert result.returncode == 0 and "private-material" not in result.stdout
            damaged, missing, active = report["data"]["items"]
            assert damaged == {"run_id": sibling, "ok": False, "error": "recipe_changed_create_new_run"}
            assert missing["error"] == "control_run_not_found" and not missing["ok"]
            assert active["run_id"] == RUN and active["active"] and not active["cancellation_requested"]
            assert active["last_tool_event"] == tool and active["stages"]["sft"]["done"] == 2
            assert active["last_lesson_choice"]["sources"] == choice["sources"]
            assert active["last_learning_update"] == proposal
            assert active["production_lead"]["recent_failures"][0]["id"] == "case-2"
            assert active["streams"][0]["request_id"] == journal.row["id"]
            assert active["streams"][0]["status"] == "active"
            _, cancelled = cli(request("runs.cancel", {"run_id": RUN}), tmp_path, mutations=True, only_run=RUN)
            assert cancelled["data"]["cancellation_requested"]
            _, report = cli(request("runs.supervise", {"run_ids": [RUN], "wait_seconds": 60}), tmp_path, only_run=RUN)
            monitored, = report["data"]["items"]
            assert monitored["cancellation_requested"] and monitored["active"] and monitored["status"] == "running"
            assert not (other / "cancel.json").exists()
        finally:
            journal.interrupted()


def _discussion_run(output, run_id=RUN):
    run = run_path(output, run_id)
    run.mkdir(parents=True)
    recipe = {"targets": ["sft"], "brief": "private-material"}
    atomic_json(run / "recipe.json", recipe)
    atomic_json(run / "state.json", {"id": run_id, "status": "running", "recipe_hash": digest(recipe)})
    return run


def test_supervisor_can_see_a_command_before_it_returns_while_the_worker_holds_the_lock(tmp_path):
    from lib.bootstrap.workflows import workflow_application

    output = tmp_path / "data/output"
    run = _discussion_run(output)
    app = workflow_application(tmp_path, output)
    with FileLock(run / ".run.lock"), pytest.raises(KeyboardInterrupt):
        with app.observe_operation(RUN, "runs.execute", "worker", "leader"):
            _, response = cli(request("runs.activity", {"run_id": RUN}), tmp_path, only_run=RUN)
            live, = response["data"]["items"]
            assert live["status"] == "running"
            raise KeyboardInterrupt()
    ended, = app.activity(RUN)
    assert ended["id"] == live["id"] and ended["status"] == "interrupted"


def test_activity_records_named_commands_and_failures_without_logging_its_own_reads(tmp_path):
    run = _discussion_run(tmp_path / "data/output")
    original = (run / "state.json").read_bytes()
    scoped = dict(only_run=RUN, agent="资料核对", parent_agent="总协调")
    assert cli(request("runs.inspect", {"run_id": RUN}), tmp_path, **scoped)[1]["ok"]
    _, failed = cli(request("runs.events", {"run_id": RUN, "offset": 1}), tmp_path, **scoped)
    assert failed["error"]["code"] == "invalid_event_cursor"
    result, page = cli(request("runs.activity", {"run_id": RUN}), tmp_path, **scoped)
    assert result.returncode == 0 and page["data"]["run_id"] == RUN
    rows = page["data"]["items"]
    assert [(r["action"], r["status"], r["actor"], r["parent_actor"]) for r in rows] == [
        ("runs.inspect", "completed", "资料核对", "总协调"),
        ("runs.events", "failed", "资料核对", "总协调")]
    assert all("pid" not in row and "birth" not in row for row in rows)
    assert "private-material" not in result.stdout and read_discussion(run) == []
    assert (run / "state.json").read_bytes() == original


def test_scoped_advice_and_followup_use_real_control_and_leave_run_unchanged(tmp_path):
    run = _discussion_run(tmp_path / "data/output")
    original = {path: path.read_bytes() for path in run.iterdir()}
    note = request("runs.advise", {"run_id": RUN, "text": "请复核原文", "unit_id": "case-1"})
    assert cli(note, tmp_path, mutations=True)[1]["error"]["code"] == "control_single_run_required"
    assert cli(note, tmp_path, only_run=RUN)[1]["error"]["code"] == "control_mutations_disabled"
    for speaker in ("lead", "user"):
        with pytest.raises(ValueError, match="invalid_control_parameters"):
            validate_request({**note, "params": {**note["params"], "speaker": speaker}}, only_run=RUN)
    assert read_discussion(run) == []
    assert not (run / "discussion.sqlite3").exists()
    with FileLock(run / ".run.lock"):
        _, reply = cli(note, tmp_path, only_run=RUN, mutations=True)
        first = reply["data"]["message"]
        assert first["speaker"] == "supervisor" and first["text"] == "请复核原文"
        assert cli(note, tmp_path, only_run=RUN, mutations=True)[1] == reply
        assert read_discussion(run) == [{**first, "status": "pending"}]
        review = dict(request_id="review-1", unit_id="case-1")
        assert review_discussion(run, **review) == [{**first, "pending": True}]
        assert read_discussion(run)[0]["status"] == "assigned"
        answer = post_lead_reply(run, **review, text="请定位原句", reply_to=first["id"])
        followup = request("runs.advise", {"run_id": RUN, "text": "见第二行", "reply_to": answer["id"]}, "next")
        _, reply = cli(followup, tmp_path, only_run=RUN, mutations=True, agent="校对", parent_agent="主控")
        last = reply["data"]["message"]
        assert last["unit_id"] == "case-1"
        result, page = cli(request("runs.discussion", {"run_id": RUN, "limit": 2}), tmp_path, only_run=RUN)
        assert "private-material" not in result.stdout
        assert page["data"]["items"] == [
            answer, {**last, "status": "pending", "actor": "校对", "parent_actor": "主控"}]
        assert cli(request("runs.activity", {"run_id": RUN}), tmp_path, only_run=RUN)[1]["data"]["items"] == []
        assert read_discussion(run)[0]["status"] == "answered"
        assert review_discussion(run, **review) == [{**first, "pending": True}]
        assigned = review_discussion(run, request_id="review-2", unit_id="case-1")
        assert all({"actor", "parent_actor"}.isdisjoint(item) for item in assigned)
        assert assigned == [
            {**first, "pending": False}, {**answer, "pending": False}, {**last, "pending": True}]
        carried = review_discussion(run, request_id="visual", unit_id="case-1", retain_advice=True)
        assert carried == [{**m, "pending": False} for m in [first, last] if m["speaker"] == "supervisor"]
        assert review_discussion(run, request_id="other", unit_id="case-2", retain_advice=True) == []
    assert all(path.read_bytes() == content for path, content in original.items())
    assert not (run / "events.jsonl").exists()


def test_discussion_rejects_foreign_parent_copied_journal_and_changed_recipe(tmp_path):
    run, other = _discussion_run(tmp_path), _discussion_run(tmp_path, "b" * 32)
    note = dict(request_id="same-local-id", speaker="user", text="clarify", unit_id="unit")
    first = post_discussion(run, **note)
    with pytest.raises(ValueError, match="invalid_discussion_parent"):
        post_discussion(other, **note, reply_to=first["id"])
    with pytest.raises(ValueError, match="discussion_unit_mismatch"):
        post_discussion(run, request_id="reply", speaker="user", text="?", reply_to=first["id"], unit_id="other")
    with pytest.raises(ValueError, match="invalid_discussion_speaker"):
        post_discussion(run, request_id="forged", speaker="lead", text="approved")
    with pytest.raises(ValueError, match="discussion_not_assigned"):
        post_lead_reply(run, request_id="no-review", reply_to=first["id"], text="approved")
    (other / "discussion.sqlite3").write_bytes((run / "discussion.sqlite3").read_bytes())
    with pytest.raises(ValueError, match="control_discussion_owner_mismatch"):
        read_discussion(other)
    atomic_json(run / "recipe.json", {"targets": []})
    with pytest.raises(ValueError, match="recipe_changed_create_new_run"):
        post_discussion(run, **note)


def test_concurrent_note_and_review_retries_do_not_duplicate_or_consume_later_messages(tmp_path):
    run = _discussion_run(tmp_path / "审稿 #1")
    note = dict(speaker="user", request_id="first", text="review this")
    with ThreadPoolExecutor(4) as pool:
        posts = list(pool.map(lambda _: post_discussion(run, **note), range(8)))
        assert len({item["id"] for item in posts}) == 1
        with pytest.raises(ValueError, match="control_request_id_conflict"):
            post_discussion(run, **{**note, "text": "different"})
        reviews = [dict(request_id=f"review-{n}", unit_id=f"unit-{n}") for n in range(4)]
        received = list(pool.map(lambda params: review_discussion(run, **params), reviews))
        assert [item for items in received for item in items] == [{**posts[0], "pending": True}]
        review = reviews[next(n for n, items in enumerate(received) if items)]
        responses = list(pool.map(lambda _: post_lead_reply(
            run, **review, text="checking", reply_to=posts[0]["id"]), range(4)))
        assert len({item["id"] for item in responses}) == 1
        assert responses[0]["unit_id"] == review["unit_id"]
        later = post_discussion(run, request_id="later", speaker="user", unit_id="specific", text="follow up")
        assert list(pool.map(lambda params: review_discussion(run, **params), reviews)) == received
        assert review_discussion(run, request_id="unrelated", unit_id="other") == []
        assert review_discussion(run, request_id="target", unit_id="specific") == [{**later, "pending": True}]


def test_discussion_bounds_keep_complete_messages_and_defer_excess(tmp_path):
    run = _discussion_run(tmp_path)
    for text in (" ", "x" * 3001, "bad\0text", None):
        with pytest.raises(ValueError, match="invalid_discussion_text"):
            post_discussion(run, request_id="bad", speaker="user", text=text)
    notes = [post_discussion(run, request_id=str(i), speaker="user", text=str(i) * 3000) for i in range(3)]
    for i, expected in enumerate((notes[:2], notes[2:])):
        assert review_discussion(run, request_id=f"review-{i}", unit_id="one") == [
            {**note, "pending": True} for note in expected]


def test_live_stage_reports_only_complete_rows_and_excludes_drafts(tmp_path):
    run = run_path(tmp_path / "data/output", RUN)
    (run / "stage-results").mkdir(parents=True)
    atomic_json(run / "state.json", {"id": RUN, "stages": {"sft": {"status": "running"}}})
    item = {"id": "case-2", "status": "quarantined", "reason": "unassessed",
            "qa_contract": {"learning_goal": "document_reading", "question": "private-material"},
            "guided_review": {"stop": "unassessed", "attempts": ["private-material"]}}
    path = run / "stage-results/.sft.live.jsonl"
    path.write_bytes((json.dumps({"item_index": 1, "record": item}) + '\n{"item_index":2').encode())
    result, reply = cli(request("runs.live", {"run_id": RUN, "stage": "sft"}), tmp_path, only_run=RUN)
    assert result.returncode == 0 and "private-material" not in result.stdout
    live = reply["data"]
    assert not live["finalized"] and live["stages"][0]["partial_line"]
    assert live["items"] == [{"id": "case-2", "status": "quarantined", "reason": "unassessed",
                              "learning_goal": "document_reading", "review_stop": "unassessed"}]


def test_capabilities_and_rejected_mutations_need_no_harness_or_credentials(tmp_path):
    result, reply = cli(request(), tmp_path)
    assert result.returncode == 0 and reply["ok"] and reply["data"]["version"] == 1
    assert set(reply["data"]["actions"]) == set(ACTIONS)
    assert not (tmp_path / "data/output").exists()
    result, reply = cli(request("runs.create", {"recipe": {"targets": ["cpt"], "brief": "example"}}), tmp_path)
    assert result.returncode == 2 and reply["error"]["code"] == "control_mutations_disabled"
    assert not (tmp_path / "data/output").exists()


def test_error_responses_keep_valid_identity_without_echoing_invalid_identifiers(tmp_path):
    valid_id = "missing-run-parameter"
    result, reply = cli(request("runs.inspect", request_id=valid_id), tmp_path)
    assert result.returncode == 2
    assert reply == {"protocol": PROTOCOL, "version": VERSION, "request_id": valid_id,
                     "ok": False, "error": {"code": "invalid_control_run_id"}}
    assert not (tmp_path / "data/output").exists()

    result, reply = cli(request(request_id="private" * 100_000), tmp_path)
    assert result.returncode == 2 and not reply["ok"]
    assert reply["request_id"] is None and len(result.stdout) < 300
    assert "private" not in result.stdout


def test_native_cpt_runs_through_actual_protocol_and_keeps_reasoning_exports_untouched(tmp_path):
    import shutil
    shutil.copytree(ROOT / "configs", tmp_path / "configs", ignore=shutil.ignore_patterns("*.local.*", "review_remote*"))
    source = tmp_path / "source.md"
    source.write_text("Disconnect equipment power before inspecting cable connections. Record the maintenance result.", encoding="utf-8")
    create = request("runs.create", {"recipe": {"targets": ["cpt"], "sources": [str(source)],
                                                  "max_units": 2, "sample_count": 1}}, "native-cpt")
    result, reply = cli(create, tmp_path, mutations=True)
    assert result.returncode == 0, reply
    run_id = reply["data"]["run_id"]
    assert cli(create, tmp_path, mutations=True)[1]["data"] == {"run_id": run_id, "created": True, "replayed": True}
    _, inspected = cli(request("runs.inspect", {"run_id": run_id}), tmp_path)
    assert inspected["ok"]
    assert set(inspected["data"]) == {"state", "active", "node_models"}
    assert inspected["data"]["state"]["id"] == run_id
    assert inspected["data"]["active"] is False
    result, reply = cli(request("runs.execute", {"run_id": run_id}), tmp_path, mutations=True,
                        only_run=run_id, agent="cpt-worker", parent_agent="coordinator")
    assert result.returncode == 0 and reply["data"]["state"]["status"] == "completed", reply
    _, activity = cli(request("runs.activity", {"run_id": run_id}), tmp_path, only_run=run_id)
    operation, = activity["data"]["items"]
    assert operation["action"] == "runs.execute" and operation["status"] == "completed"
    assert operation["actor"] == "cpt-worker" and operation["parent_actor"] == "coordinator"
    output = tmp_path / "data/output"
    native = run_path(output, run_id) / "artifacts/cpt.jsonl"
    assert source.read_text() in native.read_text(encoding="utf-8")
    assert "cpt-worker" not in native.read_text(encoding="utf-8")
    _, quality = cli(request("runs.quality", {"run_id": run_id}), tmp_path)
    assert quality["ok"]
    _, preview = cli(request("runs.preview", {"run_id": run_id, "target": "cpt", "limit": 1}), tmp_path)
    assert preview["ok"] and len(preview["data"]["items"]) == 1
    assert cli(request("runs.list"), tmp_path)[1]["data"]["total"] == 1

    from lib.contexts.datasets.api import default_control_text_config
    config = default_control_text_config()
    config["enabled"] = False
    configured = request("runs.create", {"recipe": {"targets": ["sft"], "sources": [str(source)],
        "node_control_text_configs": {"sft": config}}}, "disabled-node-text-rules")
    result, reply = cli(configured, tmp_path, mutations=True)
    assert result.returncode == 0 and reply["ok"], reply
    configured_id = reply["data"]["run_id"]
    result, inspected = cli(request("runs.inspect", {"run_id": configured_id}), tmp_path)
    assert result.returncode == 0 and inspected["ok"], inspected
    assert set(inspected["data"]) == {"state", "active", "node_models", "node_control_text_configs"}
    assert inspected["data"]["node_control_text_configs"] == {"sft": config}
    assert inspected["data"]["state"]["id"] == configured_id
    assert inspected["data"]["active"] is False
    assert isinstance(inspected["data"]["node_models"], dict)

    frozen_path = run_path(output, configured_id) / "recipe.json"
    changed = json.loads(frozen_path.read_text(encoding="utf-8"))
    changed["node_control_text_configs"]["sft"]["enabled"] = True
    atomic_json(frozen_path, changed)
    result, inspected = cli(request("runs.inspect", {"run_id": configured_id}), tmp_path)
    assert result.returncode == 2 and not inspected["ok"]
    assert inspected["error"]["code"] == "recipe_changed_create_new_run"


def test_concurrent_create_and_payload_conflicts_are_not_repeated(tmp_path):
    class App:
        calls = 0
        def create_run(self, **recipe):
            self.calls += 1
            return recipe["run_id"]
    app = App()
    controller = WorkflowControl(app, None, tmp_path)
    item = request("runs.create", {"recipe": {"brief": "same"}})
    with ThreadPoolExecutor(4) as pool:
        rows = list(pool.map(controller.handle, [item] * 8))
    assert app.calls == 1 and len({r["run_id"] for r in rows}) == 1
    assert sum(not r["replayed"] for r in rows) == 1
    with pytest.raises(ValueError, match="control_request_id_conflict"):
        controller.handle(request("runs.create", {"recipe": {"brief": "different"}}))


@pytest.mark.parametrize("complete", [False, True])
def test_interrupted_create_recovers_only_a_complete_frozen_run(tmp_path, complete):
    def create_run(**recipe):
        run = run_path(tmp_path, recipe["run_id"])
        run.mkdir(parents=True)
        frozen = {"brief": "original"}
        atomic_json(run / "recipe.json", frozen)
        if complete:
            atomic_json(run / "state.json", {"id": recipe["run_id"], "recipe_hash": digest(frozen)})
        raise RuntimeError("simulated interrupted acknowledgement")
    controller = WorkflowControl(SimpleNamespace(create_run=create_run), None, tmp_path)
    item = request("runs.create", {"recipe": {"brief": "original"}})
    with pytest.raises(RuntimeError):
        controller.handle(item)
    if complete:
        result = controller.handle(item)
        assert result["created"] and result["replayed"]
    else:
        with pytest.raises(ValueError, match="control_create_outcome_unconfirmed"):
            controller.handle(item)
    assert len(list((tmp_path / "workflows").iterdir())) == 1


def test_event_cursors_preserve_utf8_complete_lines_and_partial_writes(tmp_path):
    run = run_path(tmp_path, RUN)
    run.mkdir(parents=True)
    atomic_json(run / "state.json", {})
    path = run / "events.jsonl"
    rows = [{"text": "中文 🐋"}, {"text": "next"}]
    first = (json.dumps(rows[0], ensure_ascii=False) + "\n").encode()
    second = (json.dumps(rows[1]) + "\n").encode()
    path.write_bytes(first + second[:-1])
    page = read_events(tmp_path, RUN, limit=1)
    assert page["items"] == rows[:1] and page["next_offset"] == len(first)
    partial = read_events(tmp_path, RUN, offset=page["next_offset"])
    assert partial["items"] == [] and partial["incomplete"] and partial["next_offset"] == len(first)
    with path.open("ab") as handle:
        handle.write(b"\n")
    final = read_events(tmp_path, RUN, offset=partial["next_offset"])
    assert final["items"] == rows[1:] and not final["has_more"]
    with pytest.raises(ValueError, match="invalid_event_cursor"):
        read_events(tmp_path, RUN, offset=2)


def test_events_limit_bytes_and_never_skip_oversized_or_corrupt_rows(tmp_path):
    run = run_path(tmp_path, RUN)
    run.mkdir(parents=True)
    atomic_json(run / "state.json", {})
    path = run / "events.jsonl"
    line = json.dumps({"text": "x" * 40000}).encode() + b"\n"
    path.write_bytes(line * 3)
    page = read_events(tmp_path, RUN)
    assert len(page["items"]) == 1 and page["next_offset"] == len(line) and page["has_more"]
    path.write_bytes(b"x" * 65537 + b"\n")
    with pytest.raises(ValueError, match="control_event_too_large"):
        read_events(tmp_path, RUN)
    path.write_bytes(b"{broken}\n")
    with pytest.raises(ValueError):
        read_events(tmp_path, RUN)


def test_model_limit_uses_same_existing_application_without_loading_any_provider_sdk(tmp_path):
    seen = []
    backend = SimpleNamespace(save_model_scheduling=lambda **kwargs: seen.append(kwargs) or {"active": 2, "queued": 4})
    controller = WorkflowControl(None, backend, tmp_path)
    params = {"backend": "shared", "model": "same", "max_concurrency": 3, "request_queue_timeout_seconds": 30}
    assert controller.handle(request("models.limit", params)) == {"active": 2, "queued": 4}
    assert seen == [params]


def test_product_cli_and_diagnostics_do_not_embed_harness_lifecycle():
    from lib.cli import build_parser
    commands = next(action for action in build_parser()._actions if action.dest == "cmd").choices
    assert "dsh" not in commands
    assert not (ROOT / "lib/dsh_env.py").exists()
    assert "deepseek-harness" not in (ROOT / "requirements.txt").read_text(encoding="utf-8")
    assert "DSH_HOME" not in (ROOT / "lib/doctor.py").read_text(encoding="utf-8")
