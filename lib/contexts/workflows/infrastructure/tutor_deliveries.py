"""Read only authenticated final deliveries. Running this projection makes no model calls."""
from hashlib import sha256
from pathlib import Path

from lib.prompts.workflow_tutor_task import GEOMETRY_CONTINUATION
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


def iter_deliveries(runs, code_reports=(), render_reports=(), *, geometry_companion=None):
    if geometry_companion is not None:
        if len(runs) != 1 or code_reports or render_reports:
            raise ValueError("Pair one original geometry run with its continuation")
        yield from _geometry_pairs(Path(runs[0]), Path(geometry_companion) / "solution")
        return
    yield from _deliveries(runs, code_reports, render_reports)


def _deliveries(runs, code_reports=(), render_reports=(), *, selected=None):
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
        if selected is None and any(c.get("revision", {}).get("stage") == "illustrated"
                                    for c in manifest["cases"]):
            raise ValueError("Use --geometry-companion so the proof keeps its illustration")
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
            if selected is not None and key not in selected:
                continue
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
            if "environment" in manifest:
                facts["agent_mode"] = ("text" if case.get("available_tools") == []
                                       else manifest["environment"]["mode"])
                facts["python_offered"] = any(
                    any(t["function"]["name"] == "check_python" for t in r["request"].get("tools", []))
                    for r in receipts if r["role"] == "teacher")
                checks = [o for o in outcome["observations"] if "code" in o]
                facts["python_runs"] = len(checks)
                facts["python_errors"] = sum("error" in o for o in checks)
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


def _geometry_pairs(first, second):
    """Project two standalone targets only for a verified continuation of the exact same exercise."""
    original = _read(first / "manifest.json")
    companion = _read(second / "manifest.json")
    first_id, second_id = _digest(original), _digest(companion)
    parents = {case["case_id"]: case for case in original["cases"]}
    children = {case["case_id"]: case for case in companion["cases"]}
    drawing = second.parent / "draw"
    sketches = {}
    if any(c.get("revision", {}).get("stage") == "illustrated" for c in children.values()):
        drawing_batch = _read(drawing / "manifest.json")
        drawing_id = _digest(drawing_batch)
        if drawing_batch["model"] != original["model"] or not is_geometry_sketch(drawing_batch["task_profile"]):
            raise ValueError("Unrelated geometry drawing batch")
        sketches = {c["case_id"]: c for c in drawing_batch["cases"]}
    if (original["model"] != companion["model"] or not children or not children.keys() <= parents.keys()
            or any(m["task_profile"]["id"] != "olympiad-vision" for m in (original, companion))):
        raise ValueError("Mismatched geometry batches")
    for key, case in children.items():
        revision = case.get("revision", {})
        parent = parents[key]
        if (revision.get("protocol") != GEOMETRY_CONTINUATION
                or revision.get("stage") not in ("text", "illustrated")
                or revision.get("origin", revision.get("parent")) != first_id
                or parent["question"] != case["question"] or parent.get("image") != case.get("image")):
            raise ValueError(f"Unrelated geometry solutions: {key}")
        if revision["stage"] == "text":
            previous = parent.get("revision", {})
            if (revision["preview"] != previous.get("preview")
                    or revision["turns"] != [["illustrated", previous.get("draft")], ["text", revision["draft"]]]):
                raise ValueError(f"Different illustration in the text continuation: {key}")
        else:
            sketch = sketches.get(key, {})
            prior = sketch.get("revision", {})
            if (revision["parent"] != drawing_id or prior.get("parent") != first_id
                    or sketch.get("question") != case["question"] or sketch.get("image") != case.get("image")
                    or prior.get("stage") != "draw"
                    or revision["turns"] != [*prior["turns"], ["illustrated", revision["draft"]]]):
                raise ValueError(f"Different drawing in the companion proof: {key}")
            outcome, _ = replay_teacher_case(drawing, drawing_batch, sketch)
            if outcome["status"] != "review_passed" or outcome["receipts"] != revision["receipts"]:
                raise ValueError(f"Unconfirmed drawing: {key}")

    for root, batch in ((first, first_id), (second, second_id)):
        for facts, question, image, answer in _deliveries([root], selected=children):
            key = facts["case_id"]
            child = children[key]["revision"]
            if facts["batch"] != batch:
                raise ValueError("Geometry manifest changed during export")
            illustrated = child["stage"] == "illustrated"
            if root == first:
                initial = sketches[key]["revision"] if illustrated else child
                if (facts["review"] != "review_passed" or facts["imported_draft"] or initial["draft"] != answer
                        or initial["receipts"] != facts["receipts"]):
                    raise ValueError(f"Unconfirmed first solution: {key}")
            sketch = child if illustrated else parents[key]["revision"]
            if not sketch.get("geometry_sketch") or not sketch.get("inspection") or not sketch.get("preview"):
                raise ValueError(f"No inspected geometry rendering: {key}")
            with_code = (root == second) == illustrated
            facts.update(geometry_pair=_digest((first_id, second_id, key)),
                         geometry_variant="illustrated" if with_code else "text",
                         source_has_image=bool(image))
            if with_code:
                svg = sketch["draft"]
                facts.update(sketch_batch=sketch["parent"], sketch_receipts=sketch["receipts"],
                             inspection=sketch["inspection"], svg_sha256=sha256(svg.encode()).hexdigest())
                answer = f"```svg\n{svg}\n```\n\n{answer}"
            facts["fingerprint"] = _digest((facts, answer))
            yield facts, question, image, answer
