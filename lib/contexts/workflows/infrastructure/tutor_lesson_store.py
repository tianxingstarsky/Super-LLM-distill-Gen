"""Construct immutable, explicitly selectable context editions from local tutor receipts."""
from pathlib import Path

from filelock import FileLock

from lib.io_utils import atomic_json
from lib.prompts.workflow_tutor_review import INITIAL_MODEL_REVIEW_VERSION, MODEL_REVIEW_VERSION
from ..application.tutor_lessons import compose_lessons
from .tutor_dialogue_records import _digest, _read, replay_teacher_case


def build_tutor_prefix(run, output, *, selected=(), reviews=(), checks=None, scopes=None, false_passes=None):
    run, output = Path(run), Path(output)
    source = _read(run / "manifest.json")
    if source["version"] not in (INITIAL_MODEL_REVIEW_VERSION, MODEL_REVIEW_VERSION):
        raise ValueError("Select a model-reviewed single-teacher batch")
    if scopes and not selected:
        raise ValueError("Select the approved solutions for code checks")
    if checks and not scopes:
        raise ValueError("Specify which notebook checks to include with --verify")
    if checks:
        checks = Path(checks)
        archive = _read(checks / "manifest.json")
        by_id = {row["case_id"]: row for row in archive["cases"]}

    def evidence(case):
        original = by_id.get(case["case_id"])
        if not original or original["question"] != case["question"]:
            return {}, []
        return replay_teacher_case(checks, archive, original)

    edition = compose_lessons(source, selected=set(selected), reviews=set(reviews),
                              scopes=scopes or {}, false_passes=false_passes or {},
                              load=lambda case: replay_teacher_case(run, source, case),
                              evidence=evidence if checks else None)
    edition["source_manifest"] = _digest(source)
    if checks:
        edition["check_manifest"] = _digest(archive)
    edition["sha256"] = _digest(edition)
    output.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(str(output) + ".lock", timeout=0):
        if output.exists():
            if _read(output) != edition:
                raise ValueError("Choose a new filename for a changed tutor edition")
        else:
            atomic_json(output, edition)
    return edition
