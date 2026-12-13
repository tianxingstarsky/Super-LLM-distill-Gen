"""Read only authenticated final deliveries. Running this projection makes no model calls."""
from hashlib import sha256
from pathlib import Path

from .tutor_dialogue_records import _digest, _read, replay_teacher_case
from .tutor_task_profile import is_geometry_sketch


def _checked_code(report, case, outcome):
    if not report:
        return None
    if (report["question_sha256"] != sha256(case["question"].encode()).hexdigest()
            or report["teacher_work_sha256"] != sha256(outcome["teacher_work"].encode()).hexdigest()
            or report["review_status"] != outcome["status"]):
        raise ValueError(f"Stale code inspection for {case['case_id']}")
    return {field: report[field] for field in ("status", "passed", "total", "failures")}


def _render_reports(paths):
    reports = {}
    for path in map(Path, paths):
        report = _read(path)
        image = path.with_name("render.png").read_bytes()
        source = report["sha256"]
        if (source in reports or sha256(image).hexdigest() != report.get("png_sha256")
                or not isinstance(report.get("issues"), list) or not isinstance(report.get("warnings"), list)):
            raise ValueError("Missing, duplicate or changed design inspection")
        reports[source] = dict(inspection=_digest(report), png_sha256=report["png_sha256"],
                               issues=report["issues"], warnings=report["warnings"])
    return reports


def iter_deliveries(runs, code_reports=(), render_reports=()):
    renders = _render_reports(render_reports)
    unused_renders = set(renders)
    reports = {}
    for path in code_reports:
        report = _read(path)
        digest = report["manifest_sha256"]
        if digest in reports:
            raise ValueError("Duplicate code inspection")
        reports[digest] = report

    for root in map(Path, runs):
        manifest = _read(root / "manifest.json")
        profile = manifest.get("task_profile")
        if not profile:
            raise ValueError("Use a task-scoped teacher batch for dataset release")
        if is_geometry_sketch(profile):
            raise ValueError("A geometry sketch is intermediate work. Export the solution run instead.")
        batch = _digest(manifest)
        report = reports.pop(batch, None)
        checks = {}
        if report:
            checks = {item["case_id"]: item for item in report["cases"]}
            if (profile["id"] != "code" or len(checks) != len(report["cases"])
                    or checks.keys() != {c["case_id"] for c in manifest["cases"]}):
                raise ValueError("Code inspection must cover exactly the same batch")
        for case in manifest["cases"]:
            key = case["case_id"]
            outcome, receipts = replay_teacher_case(root, manifest, case)
            usage = [r["response"].get("usage") or {} for r in receipts]
            timings = [r["response"].get("timings") or {} for r in receipts]
            engine_seconds = None
            if timings and all("prompt_ms" in t and "predicted_ms" in t for t in timings):
                engine_seconds = round(sum(t["prompt_ms"] + t["predicted_ms"] for t in timings) / 1000, 3)
            facts = dict(case_id=key, task=profile["id"], version=profile["version"],
                         model=manifest["model"], batch=batch, review=outcome["status"],
                         receipts=outcome["receipts"], calls=outcome["calls"], engine_seconds=engine_seconds,
                         imported_draft=bool(case.get("teacher_work")),
                         elapsed_seconds=round(sum(r["elapsed_seconds"] for r in receipts), 3))
            for metric in ("prompt_tokens", "completion_tokens"):
                facts[metric] = sum(u[metric] for u in usage) if all(metric in u for u in usage) else None
            if "revision" in case:
                facts["parent"] = case["revision"]["parent"]
            if report:
                facts.update(code_check=_checked_code(checks[key], case, outcome),
                             checks_sha256=report["checks_sha256"])
            if profile["id"] == "design":
                source = sha256(outcome["teacher_work"].encode()).hexdigest()
                facts["render_check"] = renders.get(source)
                unused_renders.discard(source)
            # Bind approval to this exact prompt, image, answer, receipt history and external checks.
            facts["fingerprint"] = _digest((facts, case, outcome["teacher_work"]))
            yield facts, case["question"], case.get("image"), outcome["teacher_work"]
    if reports or unused_renders:
        raise ValueError("Unmatched code or design inspection")
