"""Measure a handover on a fresh dialogue, independent of the original author."""
from ..domain.maintenance_metrics import measure_change


def completed(report):
    return all(report[key] for key in ("answered", "tested_final_revision", "checks_passed"))


def stage_evidence(report, style):
    usage = report["usage"]
    events = [entry["observation"] for entry in report["events"]]
    return {
        "completed": completed(report),
        "source_sha256": report["source_sha256"],
        "prompt_version": report["prompt_version"],
        "coaching": report["coaching"],
        "calls": len(usage), "tools": len(events),
        "writes": sum(e.get("status") == "staged_not_tested" for e in events),
        "failed_tests": sum(e.get("command") == "test" and e["exit_code"] != 0 for e in events),
        "tokens": sum(r["total_tokens"] for r in usage),
        "model_seconds": round(sum(r["elapsed_seconds"] for r in usage), 3),
        "style": style(report["final_source"]),
        "change": measure_change(report["initial_source"], report["final_source"]),
    }


class MeasureCliMaintenance:
    """The only handover from the first author is the module, never the conversation."""

    def __init__(self, practice, regression, style):
        self.practice = practice
        self.regression = regression
        self.style = style

    def run(self, *, coached, request):
        first = self.practice("author", coaching=coached, request=request)
        summary = {"author": stage_evidence(first, self.style), "functional_pass": False,
                   "workload_confirmed": False,
                   "semantic_status": "not_assessed", "handover": None}
        if not completed(first):
            summary["status"] = "author_incomplete"
            return summary

        parent = first["final_source"]
        second = self.practice("handover", coaching=False, handover_source=parent)
        if second["initial_source"] != parent:
            raise ValueError("handover_source_mismatch")
        summary["handover"] = stage_evidence(second, self.style)
        regression = self.regression(second["final_source"])
        summary["original_regression"] = regression
        summary["functional_pass"] = completed(second) and regression["checks_passed"]
        measurement = regression.get("profile", {}).get("measurement")
        summary["workload_confirmed"] = bool(measurement and measurement["output_matches"])
        if not summary["functional_pass"]:
            summary["status"] = "handover_failed"
        elif not summary["workload_confirmed"]:
            summary["status"] = "workload_unconfirmed"
        else:
            summary["status"] = "completed"
        return summary
