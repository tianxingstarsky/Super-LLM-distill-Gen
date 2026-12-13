"""Prepare a second representation from frozen local solutions and render approved sketches."""
from base64 import b64decode
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from .tutor_dialogue_records import _read, replay_teacher_case
from .tutor_task_profile import is_geometry_sketch


def _freeze(file, payload):
    if file.exists():
        if file.read_bytes() != payload:
            raise ValueError("The selected exercises changed. Use a new output directory")
    else:
        with file.open("xb") as stream:
            stream.write(payload)


def companion_input(run, output, selected):
    """Only publish the original exercise. The dialogue adapter replays the author from receipts."""
    source = _read(run / "manifest.json")
    profile = source.get("task_profile") or {}
    if profile.get("id") != "olympiad-vision" or is_geometry_sketch(profile):
        raise ValueError("Start with a completed geometry solution, not a sketch")
    selected = set(selected)
    if not selected and profile["version"] != "geometry-proof-1.0" and not all(
            c.get("revision", {}).get("geometry_sketch") for c in source["cases"]):
        raise ValueError("Select geometry exercises from a mixed olympiad batch with --case")
    cases = [c for c in source["cases"] if not selected or c["case_id"] in selected]
    if selected - {c["case_id"] for c in cases}:
        raise ValueError("Unknown geometry exercise")
    rows, skipped = [], {}
    output.mkdir(exist_ok=True, parents=True)
    for case in cases:
        key = case["case_id"]
        outcome, _ = replay_teacher_case(run, source, case)
        if outcome["status"] != "review_passed":
            skipped[key] = outcome["status"]
            continue
        previous = case.get("revision", {})
        if previous.get("protocol") or "teacher_work" in case:
            raise ValueError(f"Start from a first, locally authored solution: {key}")
        action = "text" if previous.get("geometry_sketch") else "draw"
        row = dict(case_id=key, question=case["question"], geometry_followup=action)
        if "image" in case:
            header, encoded = case["image"].split(",", 1)
            row["image"] = key + (".png" if header == "data:image/png;base64" else ".jpg")
            _freeze(output / row["image"], b64decode(encoded, validate=True))
        rows.append(row)
    if not rows:
        return source["model"], None, skipped
    if len({r["geometry_followup"] for r in rows}) != 1:
        raise ValueError("Select reviewed solutions of one kind with --case")
    text = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)
    _freeze(output / "input.jsonl", text.encode())
    return source["model"], rows[0]["geometry_followup"], skipped


def render_companion(draw, figures):
    """Stage both layers together. A partial render cannot replace a previous inspection."""
    if not figures.exists():
        renderer = Path(__file__).resolve().parents[4] / "scripts/design/render_geometry.cjs"
        with TemporaryDirectory(dir=figures.parent) as temp:
            stage = Path(temp) / "figures"
            process = subprocess.run(["node", str(renderer), "--run", str(draw), "--output", str(stage)])
            if process.returncode != 2:
                process.check_returncode()
            if not (stage / "solve.jsonl").is_file():
                raise ValueError("No approved drawings rendered. Check the drawing receipts")
            stage.rename(figures)
    return figures / "solve.jsonl"
