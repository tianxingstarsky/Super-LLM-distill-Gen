"""Real isolated counterexamples and failure receipts, with no model calls."""
from hashlib import sha256
import sys

import pytest

from lib.bootstrap.review_evolution import run_review_python


def test_missing_worker_never_falls_back_to_host_python(monkeypatch):
    monkeypatch.setitem(sys.modules, "pydantic_monty", None)
    receipt = run_review_python("print(42)")
    assert receipt["status"] == "unavailable"
    assert "requirements-tutor.txt" in receipt["error"]
    assert "output" not in receipt


def test_review_can_find_a_counterexample_and_each_cell_starts_fresh():
    pytest.importorskip("pydantic_monty")
    code = (
        "from math import gcd\n"
        "for n in range(2, 12):\n"
        "    if gcd(n, 15) > 1 and n % 5:\n"
        "        print('反例', n)\n"
        "        break"
    )
    assert run_review_python(code) == {
        "status": "executed", "engine": "monty/1.7.0",
        "code_sha256": sha256(code.encode()).hexdigest(), "output": "反例 3",
    }
    assert run_review_python("n")["status"] == "failed"
    assert run_review_python("all(x*x >= 0 for x in range(-3, 4))")["output"] == "True"


@pytest.mark.parametrize(("code", "error"), [
    ("import os", "Unsupported notebook import"),
    ("# " + "字" * 1400, "4096"),
    ("x = 1", "Print a value"),
    ("print('partial')\n1 / 0", "ZeroDivisionError"),
    ("while True: pass", "TimeoutError"),
    ("[0] * 1_000_000", "MemoryError"),
    ("print('x' * 2049)", "2048"),
])
def test_rejected_or_incomplete_cells_supply_errors_without_partial_output(code, error):
    pytest.importorskip("pydantic_monty")
    receipt = run_review_python(code)
    assert receipt["status"] == "failed"
    assert receipt["code_sha256"] == sha256(code.encode()).hexdigest()
    assert error in receipt["error"]
    assert "output" not in receipt


def test_review_cell_cannot_write_to_host(tmp_path):
    pytest.importorskip("pydantic_monty")
    target = tmp_path / "probe.txt"
    receipt = run_review_python(f"open({str(target)!r}, 'w').write('probe')")
    assert receipt["status"] == "failed"
    assert not target.exists()
