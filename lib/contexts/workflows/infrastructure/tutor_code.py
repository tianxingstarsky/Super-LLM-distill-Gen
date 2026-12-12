"""Offline replay and bounded execution of selected Python deliveries in the tutor notebook."""
import ast
from hashlib import sha256
import json
import keyword
from pathlib import Path

from ..application.tutor_code import check_code_sample
from .tutor_dialogue_records import _digest, _read, replay_teacher_case


def _distinct_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Duplicate case or field in code checks")
    return fields


def _validate_checks(cases, checks):
    if (not cases or not isinstance(checks, dict) or len(cases) != len(checks)
            or {case["case_id"] for case in cases} != checks.keys()):
        raise ValueError("Supply exactly one set of checks per tutor case")
    for case in cases:
        key = case["case_id"]
        spec = checks[key]
        if not isinstance(spec, dict) or spec.get("question_sha256") != sha256(case["question"].encode()).hexdigest():
            raise ValueError(f"Question does not match checks for {key}")
        parameters, tests = spec.get("parameters"), spec.get("tests")
        if (not isinstance(parameters, list)
                or any(not isinstance(name, str) or not name.isidentifier() or keyword.iskeyword(name)
                       for name in [spec.get("function"), *parameters])
                or len(set(parameters)) != len(parameters)):
            raise ValueError(f"Invalid function signature for {key}")
        if (not isinstance(tests, list) or not tests
                or any(not isinstance(test, dict) or "expected" not in test or not isinstance(test.get("args"), list)
                       or len(test["args"]) != len(parameters) for test in tests)):
            raise ValueError(f"Missing or invalid tests for {key}")


def _verified_samples(root, manifest, spec):
    try:
        _validate_checks(manifest["cases"], spec)
        for case in manifest["cases"]:
            outcome, _ = replay_teacher_case(root, manifest, case)
            yield case, outcome
    except (KeyError, TypeError, IndexError, AttributeError, RuntimeError) as error:
        raise ValueError("Incomplete tutor manifest or dialogue receipts") from error


def check_code_batch(run, checks, notebook):
    root = Path(run)
    manifest = _read(root / "manifest.json")
    spec = json.loads(Path(checks).read_bytes(), object_pairs_hook=_distinct_fields)

    def invoke(source, function, arguments):
        # One fresh worker per example. Keep the expected value outside the worker.
        cell = (f"{source}\n__inputs = {arguments!r}\n"
                f"__returned = {function}(*__inputs)\n[__inputs, __returned]")
        try:
            after, returned = ast.literal_eval(notebook(cell))
        except (SyntaxError, RecursionError, TypeError) as error:
            raise ValueError("Invalid bounded notebook output") from error
        return after, returned

    reports = []
    for case, outcome in _verified_samples(root, manifest, spec):
        reports.append(check_code_sample(case, outcome, spec[case["case_id"]], invoke))
    return dict(manifest_sha256=_digest(manifest), checks_sha256=_digest(spec), cases=reports,
                passed=sum(row["passed"] for row in reports), total=sum(row["total"] for row in reports))
