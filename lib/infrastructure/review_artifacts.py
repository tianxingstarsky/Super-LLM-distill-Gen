"""Stream review candidates and attach provenance only to the requested page."""
from __future__ import annotations

import json
from itertools import zip_longest

from lib.contexts.datasets.contracts import admitted_questions, mark_training_control_text, preferred_training_record
from lib.infrastructure.json_stream import iter_json_records
from lib.infrastructure.local_input_cache import _assert_unlinked
from lib.infrastructure.workflow_store import digest, read_json


def review_projection_settings(run):
    """Keep only the frozen fields used to reconstruct native review identities."""
    recipe = run / "recipe.json"
    _assert_unlinked(recipe)
    if not recipe.is_file():
        return {}
    value = read_json(recipe)
    if not isinstance(value, dict):
        raise ValueError("rework_index_integrity_error")
    projection = {key: value.get(key) for key in ("generation_preferences", "sft_output_style")}
    if "training_question_version" in value:
        expected = read_json(run / "artifacts" / "manifest.json").get("recipe_hash")
        if expected and digest(value) != expected:
            raise ValueError("artifact_integrity_error")
        projection["training_question_version"] = value["training_question_version"]
    return projection


def review_training_payload(target, record, projection):
    """Reconstruct the written row while retaining the sealed review candidate."""
    payload = preferred_training_record(target, record, projection.get("generation_preferences"),
                                        sft_output_style=projection.get("sft_output_style"))
    return mark_training_control_text(admitted_questions(target, record, payload, projection))


def iter_review_rows(path, target, validate, identity, *, payload_key="row", id_key="sample_id"):
    seen = set()
    if target == "rlaif":
        projection = review_projection_settings(path)
        records = (row for row in iter_json_records(path / "artifacts" / "rlaif.records.json")
                   if row.get("status") == "eligible")
        with (path / "artifacts" / "rlaif.jsonl").open(encoding="utf-8") as handle:
            native = (json.loads(line) for line in handle if line.strip())
            missing = object()
            for payload, record in zip_longest(native, records, fillvalue=missing):
                if payload is missing or record is missing:
                    raise ValueError("rlaif_feedback_artifact_count_mismatch")
                row = validate(record)
                if review_training_payload(target, row, projection) != payload:
                    raise ValueError("rlaif_feedback_artifact_mismatch")
                sample_id = identity(row)
                if sample_id in seen:
                    raise ValueError("duplicate_preference_pair_id")
                seen.add(sample_id)
                yield {id_key: sample_id, payload_key: row, "evidence": {}, "native": payload}
        return
    with (path / "artifacts" / f"{target}.jsonl").open(encoding="utf-8") as handle:
        for line in handle:
            if not line.strip():
                continue
            row = validate(json.loads(line))
            sample_id = identity(row)
            if sample_id in seen:
                label = "preference_pair" if id_key == "pair_id" else f"{target}_sample"
                raise ValueError(f"duplicate_{label}_id")
            seen.add(sample_id)
            yield {id_key: sample_id, payload_key: row, "evidence": {}}


def iter_review_evidence(path, target, identity):
    records_path = path / "artifacts" / f"{target}.records.json"
    if not records_path.is_file():
        return
    projection = review_projection_settings(path) if target == "sft" else {}
    fields = ("id", "source_id", "kind", "location", "evidence_level", "judge", "quotes", "citations")
    for record in iter_json_records(records_path):
        if record.get("status") != "eligible":
            continue
        if target == "cpt":
            payload = {"text": record.get("text")}
        elif projection.get("training_question_version") == 1:
            payload = review_training_payload(target, record, projection)
        else:
            payload = {"messages": record.get("messages")}
            if record.get("tools"):
                payload["tools"] = record["tools"]
        yield identity(payload), {key: record[key] for key in fields if key in record}


def attach_review_evidence(items, path, target, identity):
    if not items:
        return items
    wanted = {item["sample_id"]: item for item in items}
    for sample_id, evidence in iter_review_evidence(path, target, identity):
        item = wanted.get(sample_id)
        if item is not None and not item["evidence"]:
            item["evidence"] = evidence
    return items
