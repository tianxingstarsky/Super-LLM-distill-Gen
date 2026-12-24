"""Replay ordinary repository author, checkpoint and evaluation paths with offline tools."""

import json
from types import SimpleNamespace

import pytest

from lib.bootstrap import cli_repository
from lib.contexts.workflows.domain.dialogue import dialogue_digest
from lib.contexts.workflows.infrastructure.cli_repository_lessons import (
    repository_contrast_episodes,
    repository_contrast_observation,
)
from lib.contexts.workflows.infrastructure.tutor_dialogue_records import RecordedDialogue


_FILE = "pkg/private_module.py"
_EDIT = ("edit", dict(path=_FILE, before="return private_value", after="return private_value or []"))
_CORRECT = ("edit", dict(path=_FILE, before="return private_value or []",
                         after="return [] if private_value is None else private_value"))
_TEST = ("test", {})
_FINISH = ("finish", dict(answer="private_answer"))


def _record(monkeypatch, folder, actions, *, problem="private_problem", pack_id="pack", max_calls=12, **options):
    script = iter(enumerate(actions))

    def request(body):
        index, (name, args) = next(script)
        call = dict(id=str(index), type="function", function=dict(name=name, arguments=json.dumps(args)))
        message = dict(role="assistant", reasoning_content="private_reasoning", tool_calls=[call])
        return dict(model="fixture", usage=dict(total_tokens=21),
                    choices=[dict(message=message, finish_reason="tool_calls")])

    def dialogue(directory, **settings):
        requests = directory / "requests"
        requests.mkdir(parents=True)
        return RecordedDialogue(requests, SimpleNamespace(model="fixture", cap=2048, request=request))

    def check(group, changes):
        failed = group == "holdout" and "is None" not in changes.get(_FILE, "")
        output = "1 failed" if failed else "1 passed"
        return dict(exit_code=int(failed), stdout=f"private_{group}\n{output} in 0.1s", stderr="", truncated=False)

    monkeypatch.setattr(cli_repository, "local_cli_dialogue", dialogue)
    source = folder.parent / "source"
    pack = SimpleNamespace(
        source=source, dependencies=source, overlay=source, runner="pytest", package="pkg",
        problem=problem, digest=pack_id, files={_FILE: "def private_api(private_value):\n    return private_value\n"},
        targets=("public", "holdout"), check=check, confirm=lambda: None,
        experiment=lambda changes, code: dict(exit_code=int("is None" not in changes.get(_FILE, "")),
                                              stdout="", stderr="private_log", truncated=False),
    )
    cli_repository.run_repository_pack(pack, out=folder, max_calls=max_calls, model="fixture",
                                       max_tokens=2048, context_tokens=8192, **options)
    return folder


def test_revision_zero_is_a_recoverable_draft_and_inherited_checks_need_fresh_receipts(tmp_path, monkeypatch):
    draft = {}
    probe = ("experiment", dict(code="assert private_api(0) == 0", retain=True))
    control = _record(monkeypatch, tmp_path / "control", [_EDIT, _CORRECT, probe, _TEST, _FINISH],
                      capture_draft=draft.update)
    regress = ("edit", dict(path=_FILE, before=_CORRECT[1]["after"], after=_EDIT[1]["after"]))
    refine = _record(monkeypatch, tmp_path / "refine", [_TEST, regress, _FINISH], max_calls=3,
                     resume_draft=draft, exploration="refine")
    submission = json.loads((refine / "submission.json").read_bytes())
    trace = json.loads((refine / "trace.json").read_bytes())
    assert trace["inherited_dialogue_sha256"] == dialogue_digest(draft["dialogue"])
    assert submission["activity"]["trace_sha256"] == dialogue_digest(trace)
    assert trace["execution"] == dict(user_turns=1, assistant_turns=3, tool_calls=3, tool_results=3,
                                      max_calls=3, stop_reason="submitted")
    assert "private_holdout" not in str(trace)
    assert trace["messages"][-2]["reasoning_content"] == "private_reasoning"
    assert trace["messages"][-2]["tool_calls"][0]["function"]["name"] == "finish"
    assert trace["messages"][-1]["role"] == "tool"
    assert json.loads(trace["messages"][-1]["content"])["submitted"] is True
    assert submission["recovery"]["to_revision"] == 0 and submission["edits"] == draft["edits"]
    assert submission["answer"] and submission["evidence"]["checks"] == {"1": "passed"}
    request = json.loads((refine / "author/requests/01-assistant.json").read_bytes())["request"]
    assert "unmodified checkout" not in request["messages"][0]["content"]
    assert "private_holdout" not in str(request)
    assert repository_contrast_observation([control, refine])
    key = dialogue_digest([submission["digest"], probe[1]["code"]])
    (refine / f"example-{key}.json").unlink()
    with pytest.raises(ValueError, match="missing_checkpoint"):
        repository_contrast_episodes([control, refine])


def test_verified_refinement_links_probes_edits_and_restore_without_private_text(tmp_path, monkeypatch):
    draft = {}
    control = _record(monkeypatch, tmp_path / "control", [_EDIT, _TEST, _FINISH], capture_draft=draft.update)
    probe = ("experiment", dict(code="assert private_api(0) == 0", retain=False))
    refine = _record(monkeypatch, tmp_path / "refine", [
        probe, _CORRECT, _TEST, ("restore", dict(revision=0)), ("restore", dict(revision=1)), _FINISH,
    ], resume_draft=draft, exploration="refine")
    observation = repository_contrast_observation([control, refine])
    assert observation["issue"] == dialogue_digest("private_problem")
    assert "private_" not in json.dumps(observation)
    failed, passed = observation["episodes"]
    assert (failed["status"], passed["status"]) == ("fail", "success")
    assert passed["assessment_source"]["revision_zero"] == "inherited_draft"
    assert "holdout 1 -> 1" in failed["feedback"] and "holdout 1 -> 0" in passed["feedback"]
    actions = [json.loads(turn)[0] for turn in passed["action_list"]]
    assert "Assert" in actions[0]["syntax"] and actions[0]["exit_code"] == 1
    assert "IfExp" in actions[1]["added"] and "Or" in actions[1]["removed"]
    assert actions[2]["public"] == "passed"
    assert [action["revision"] for action in actions[3:5]] == [0, 1]
    assert len(passed["think_list"]) == len(actions) == passed["activity"]["turns"]
    with pytest.raises(ValueError, match="unbound_draft"):
        repository_contrast_episodes([refine])
    next(refine.glob("example-*.json")).unlink()
    with pytest.raises(ValueError, match="missing_checkpoint"):
        repository_contrast_observation([control, refine])


def test_duplicate_runs_do_not_hide_a_distinct_success_or_create_a_contrast(tmp_path, monkeypatch):
    actions = [_EDIT, _CORRECT, _TEST, _FINISH]
    first = _record(monkeypatch, tmp_path / "a", actions)
    same = _record(monkeypatch, tmp_path / "b", actions, exploration="independent")
    other = _record(monkeypatch, tmp_path / "c", [_EDIT, _TEST, _CORRECT, _TEST, _FINISH])
    incomplete = _record(monkeypatch, tmp_path / "d", [_EDIT], max_calls=1)
    assert repository_contrast_observation([first, same]) is None
    episodes = repository_contrast_episodes([first, same, incomplete, other])
    assert [item["status"] for item in episodes] == ["success", "success"]
    assert episodes[0]["id"] != episodes[1]["id"]
    request = other / "author/requests/05-assistant.json"
    body = json.loads(request.read_bytes())
    observed = body["request"]["messages"][-1]
    observed["content"] = json.dumps(dict(json.loads(observed["content"]), stdout="replacement"))
    request.write_text(json.dumps(body), encoding="utf-8")
    with pytest.raises(ValueError, match="changed_observation"):
        repository_contrast_episodes([first, other])


def test_same_query_template_cannot_join_different_issues_or_checkouts(tmp_path, monkeypatch):
    actions = [_EDIT, _TEST, _FINISH]
    first = _record(monkeypatch, tmp_path / "a", actions)
    changed = _record(monkeypatch, tmp_path / "b", actions, problem="another task")
    with pytest.raises(ValueError, match="different_issues"):
        repository_contrast_observation([first, changed])
    other = _record(monkeypatch, tmp_path / "c", actions, pack_id="other")
    with pytest.raises(ValueError, match="different_baseline"):
        repository_contrast_observation([first, other])
