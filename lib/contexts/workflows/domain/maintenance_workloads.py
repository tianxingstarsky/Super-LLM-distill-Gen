"""Comparable post-task observations, never instructions or scoring thresholds."""
from .cli_exercises import EXERCISES

# Inputs are built outside the measured interval. Include only allocations by
# the submitted callable and the result, not interpreter startup or the input.
_WORKLOADS = {
    "pagination": (
        "Read 25 of 1,000,000 retained rows after 100 new rows arrive",
        """rows = list(range(1_000_100))
def invoke():
    return module["page"](rows, 40_000, 25, snapshot_size=1_000_000)
expected = (list(range(999_975, 1_000_000)), False)
"""),
    "manifest": (
        "Combine 50,000 entries with 100 distinct names",
        """entries = [{"name": str(i % 100), "rows": 1} for i in range(50_000)]
def invoke():
    return module["manifest"](entries, combine=True)
expected = [(str(i), 500) for i in range(100)]
"""),
    "receipts": (
        "Stream 50,000 orphan end events before one successful pair",
        """def events():
    for i in range(50_000):
        yield ("orphan", str(i), "end", 0)
    yield ("a", "1", "start", None)
    yield ("a", "1", "end", 2)
def invoke():
    return module["reconcile"](events(), success_codes={2})
expected = [("a", "1", "ok")]
"""),
}


def workload(task):
    label, setup = _WORKLOADS[task]
    script = f"""from runpy import run_path
import json, time, tracemalloc
module = run_path({EXERCISES[task]["module"]!r})
{setup}
tracemalloc.start()
start = time.perf_counter_ns()
actual = invoke()
duration = time.perf_counter_ns() - start
_, peak = tracemalloc.get_traced_memory()
tracemalloc.stop()
print(json.dumps(dict(output_matches=actual == expected, peak_bytes=peak, elapsed_ns=duration)))
"""
    return label, script
