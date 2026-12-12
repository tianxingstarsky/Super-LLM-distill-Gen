from hashlib import sha256
import json
from pathlib import Path

import pytest

from lib.bootstrap.tutor_code_check import check_tutor_code
from lib.contexts.workflows.domain.tutor_code import validate_function
from lib.contexts.workflows.infrastructure.tutor_dialogue_records import run_tutor_batch
from test_tutor_dialogue import Endpoint, reply


@pytest.mark.parametrize("source", [
    "def other(items): return []",
    "def pick(values): return []",
    "def pick(items, *args): return []",
    "def pick(items=None): return []",
    "def pick(items, /): return []",
    "def pick(*, items): return []",
    "@staticmethod\ndef pick(items): return []",
    "def pick(items): return []\npick([])",
    "def pick(items):\n    import math\n    return []",
    "def pick(items): return print(items)",
])
def test_single_pure_function_contract(source):
    with pytest.raises(ValueError):
        validate_function(source, "pick", ["items"])


@pytest.fixture
def recorded(tmp_path):
    pytest.importorskip("pydantic_monty")
    profile = Path(__file__).parents[1] / "configs/tutor-code.json"
    question = "实现 def pick(items)，返回含第一个整数的列表，输入为空则返回空列表。保持输入不变。"
    source = tmp_path / "input.jsonl"
    source.write_text(json.dumps(dict(case_id="sample", question=question)), encoding="utf-8")
    spec = dict(question_sha256=sha256(question.encode()).hexdigest(), function="pick", parameters=["items"],
                tests=[dict(args=[[]], expected=[]), dict(args=[[0, 9]], expected=[0])])
    checks = tmp_path / "checks.json"
    checks.write_text(json.dumps({"sample": spec}), encoding="utf-8")
    run = tmp_path / "batch"

    def record(code):
        endpoint = Endpoint(reply(code), reply("可以交付。\nPASS A"))
        run_tutor_batch(endpoint, source, run, None, teacher_drafts=1, task_profile=profile)
        assert "[0, 9]" not in str(endpoint.sent)
        return run, checks

    return record


@pytest.mark.parametrize(("source", "status", "failure"), [
    ("def pick(items): return items[:1]", "passed", None),
    ("def pick(items): return [False] if items else []", "failed", "wrong_return"),
    ("def pick(items): return [items.pop(0)] if items else []", "failed", "input_changed"),
    ("def pick(items): return [items[0]]", "error", "execution_error"),
    ("def pick(items, n=1): return items[:n]", "invalid", "wrong_signature"),
])
def test_hidden_examples_independent_of_model_pass(recorded, source, status, failure):
    report = check_tutor_code(*recorded(source))
    row, = report["cases"]
    assert row["teacher_work_sha256"] == sha256(source.encode()).hexdigest()
    assert row["review_status"] == "review_passed"
    assert row["status"] == status and report["total"] == 2
    if failure:
        assert row["failures"][0]["reason"] == failure
        assert report["passed"] < 2
    else:
        assert report["passed"] == 2 and row["failures"] == []


def test_checks_bind_question_and_replay_delivery(recorded):
    run, checks = recorded("def pick(items): return items[:1]")
    spec = json.loads(checks.read_bytes())
    checks.write_text(json.dumps({"sample": dict(spec["sample"], question_sha256="changed")}))
    with pytest.raises(ValueError, match="Question"):
        check_tutor_code(run, checks)
    checks.write_text(json.dumps({"sample": dict(spec["sample"], tests=[])}))
    with pytest.raises(ValueError, match="tests"):
        check_tutor_code(run, checks)
    checks.write_text('{"sample": {},' + json.dumps(spec)[1:])
    with pytest.raises(ValueError, match="Duplicate"):
        check_tutor_code(run, checks)
    checks.write_text(json.dumps(spec))
    path = run / "sample/outcome.json"
    outcome = json.loads(path.read_bytes())
    path.write_text(json.dumps(dict(outcome, teacher_work="def pick(items): return []")))
    with pytest.raises(ValueError, match="outcome"):
        check_tutor_code(run, checks)
    (run / "manifest.json").write_text("{}")
    with pytest.raises(ValueError, match="manifest"):
        check_tutor_code(run, checks)
