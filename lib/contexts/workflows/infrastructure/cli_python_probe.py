"""Check a recorded Python function in offline containers. Expectations stay on the host."""

import ast
from hashlib import sha256
import json
import keyword

from ..domain.tutor_code import same_value
from .cli_sandbox import _LIMIT, _docker_run


def _wire(value):
    return json.dumps(value, allow_nan=False, sort_keys=True, separators=(",", ":"))


def _call_key(case):
    if (
        not isinstance(case, dict)
        or case.keys() - {"args", "kwargs", "expected"}
        or not isinstance(case.get("args"), list)
        or "expected" not in case
        or not isinstance(case.get("kwargs", {}), dict)
    ):
        raise ValueError("invalid_probe_case")
    return _wire([case["args"], case.get("kwargs", {})])


def validate_probe(spec):
    """Accept distinct JSON calls only. No user-authored test programs or shell arguments."""
    if not isinstance(spec, dict) or spec.keys() != {"function", "public", "hidden"}:
        raise ValueError("invalid_probe_fields")
    name = spec["function"]
    if (
        not isinstance(name, str)
        or not name.isidentifier()
        or keyword.iskeyword(name)
        or name.startswith("__")
    ):
        raise ValueError("invalid_probe_function")
    try:
        payload = _wire(spec)
        if len(payload) > 65536 or not same_value(json.loads(payload), spec):
            raise ValueError("invalid_probe_payload")
    except (TypeError, ValueError, RecursionError, OverflowError) as exc:
        raise ValueError("invalid_probe_json_or_size") from exc
    seen = set()
    for group in ("public", "hidden"):
        cases = spec[group]
        if not isinstance(cases, list) or not 1 <= len(cases) <= 64:
            raise ValueError("invalid_probe_case_count")
        for case in cases:
            key = _call_key(case)
            if key in seen:
                raise ValueError("duplicate_probe_input")
            seen.add(key)
        # Leave room for per-call status and allocation counts in the bounded stdout channel.
        if len(_wire([case["expected"] for case in cases])) > 12288:
            raise ValueError("probe_expected_output_too_large")


def _unsupported(source, name):
    """Identify unsupported module shapes. Docker enforces isolation, not this syntax check."""
    if not source.strip() or len(source.encode()) > _LIMIT:
        return "invalid_module_size"
    try:
        tree = ast.parse(source)
    except (SyntaxError, RecursionError, ValueError):
        return "invalid_syntax"
    if len(tree.body) != 1 or not isinstance(tree.body[0], ast.FunctionDef):
        return "expected_single_function"
    if tree.body[0].name != name:
        return "wrong_entry_point"
    for node in ast.walk(tree):
        if isinstance(node, ast.Import | ast.ImportFrom | ast.Global | ast.Nonlocal | ast.ClassDef):
            return "unsupported_statement"
        if isinstance(node, ast.FunctionDef) and node.decorator_list:
            return "unsupported_decorator"
        if isinstance(node, ast.Name) and (
            node.id.startswith("__")
            or node.id
            in {
                "open",
                "input",
                "exec",
                "eval",
                "compile",
                "globals",
                "locals",
                "vars",
                "getattr",
                "setattr",
                "delattr",
                "breakpoint",
                "exit",
                "quit",
            }
        ):
            return "unsupported_name"
        if isinstance(node, ast.Attribute) and node.attr.startswith("__"):
            return "unsupported_attribute"
    return None


# The runner gets only arguments, never expected results. Reloading the function
# isolates default values across calls. A pure function must leave inputs intact.
_RUNNER = r"""
import json, runpy, tracemalloc

def wire(value):
    return json.dumps(value, allow_nan=False, sort_keys=True, separators=(",", ":"))

def json_value(value):
    if type(value) is list:
        return all(map(json_value, value))
    if type(value) is dict:
        return all(type(k) is str and json_value(v) for k, v in value.items())
    return type(value) in (int, float, str, bool, type(None))

def observe(name, args, kwargs):
    before = wire([args, kwargs])
    function = runpy.run_path("candidate.py")[name]
    tracemalloc.start()
    try:
        value = function(*args, **kwargs)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    if not json_value(value) or wire([args, kwargs]) != before or len(wire(value)) > 12288:
        return None
    return [value, peak]

with open("inputs.json", encoding="utf8") as stream:
    name, calls = json.load(stream)
observations = []
for args, kwargs in calls:
    try:
        observations.append(observe(name, args, kwargs))
    except Exception:
        observations.append(None)
print(wire(observations))
"""


def _observe(name, source, cases):
    calls = [[case["args"], case.get("kwargs", {})] for case in cases]
    record = _docker_run(
        {
            "files": {"candidate.py": source, "probe.py": _RUNNER, "inputs.json": _wire([name, calls])},
            "argv": ["probe.py"],
            "patch": None,
        }
    )
    output = record["stdout"]
    if record["exit_code"] or record["stderr"] or len(output) > _LIMIT:
        return None
    try:
        rows = json.loads(output)
        if (
            isinstance(rows, list)
            and len(rows) == len(cases)
            and output == _wire(rows) + "\n"
            and all(
                row is None
                or (isinstance(row, list) and len(row) == 2 and type(row[1]) is int and row[1] >= 0)
                for row in rows
            )
        ):
            return rows
    except (ValueError, RecursionError, OverflowError):
        pass
    return None


def probe_delivery(spec, source):
    """Compare typed JSON outside the sandbox. No case values or output reach the reviewer."""
    validate_probe(spec)
    if not isinstance(source, str):
        raise ValueError("invalid_module_source")
    report = {
        "passed": False,
        "peak_bytes": None,
        "source_sha256": sha256(source.encode()).hexdigest(),
        **{g: {"total": len(spec[g]), "passed": 0} for g in ("public", "hidden")},
    }
    if reason := _unsupported(source, spec["function"]):
        return dict(report, status="unsupported", reason=reason)
    peaks = []
    for group in ("public", "hidden"):
        cases = spec[group]
        rows = _observe(spec["function"], source, cases)
        if rows is None:
            return dict(report, status="failed", reason="invalid_probe_output")
        failed = [
            i
            for i, (row, case) in enumerate(zip(rows, cases, strict=True))
            if row is None or not same_value(row[0], case["expected"])
        ]
        report[group]["passed"] = len(cases) - len(failed)
        if group == "public":
            report[group]["failed_indices"] = failed
        peaks.extend(row[1] for row in rows if row is not None)
    report["peak_bytes"] = max(peaks, default=None)
    report["passed"] = all(report[g]["passed"] == report[g]["total"] for g in ("public", "hidden"))
    if not report["passed"]:
        return dict(report, status="failed", reason="probe_case_failed")
    return dict(report, status="passed")
