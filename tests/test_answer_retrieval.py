"""Question-time evidence stays within the original document across windows."""
from hashlib import sha256
from types import SimpleNamespace

import pytest

from lib.contexts.workflows.infrastructure import answer_retrieval
from lib.infrastructure.workflow_source_context import load_context_pack, prepare_source_context_packs
from test_workflow_source_context import cleaned, rows, workflow


def test_lookup_crosses_windows_and_authenticates_hit_without_mixing_documents(tmp_path, caplog):
    runtime = workflow(tmp_path, context=24000, output=2048)
    units = [cleaned(i, f"Part {i}. " + "pump testing " * 125) for i in range(24)]
    units += [cleaned(24, "检修前必须断开电源。" + "pump repair " * 150),
              cleaned(25, "断开电源错误答案", source="other")]
    first, *_, last, other = prepare_source_context_packs(runtime, rows(tmp_path, units))
    assert first["source_context_pack"]["id"] != last["source_context_pack"]["id"]
    assert not any(m["unit_id"] == last["id"] for m in
                   load_context_pack(tmp_path, first["source_context_pack"])["materials"])
    with caplog.at_level("DEBUG", logger=answer_retrieval.__name__):
        hit, = answer_retrieval.retrieve_answer_evidence(runtime, first, "检修前如何断开电源？")
    assert hit["text"] == last["text"][hit["start"]:hit["end"]]
    assert hit["unit_id"] == last["id"] and hit["source_location"] == last["source_location"]
    assert hit["unit_id"] in caplog.text and hit["text"] not in caplog.text
    assert answer_retrieval.retrieve_answer_evidence(runtime, first, "unmatched") == []
    (tmp_path / last["source_context_pack"]["relative_path"]).write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="source_context_pack_invalid"):
        answer_retrieval.retrieve_answer_evidence(runtime, first, "断开电源")


def test_collection_lookup_is_record_scoped_even_if_materials_share_the_same_pack(tmp_path):
    runtime = workflow(tmp_path)
    runtime.recipe.update(source_context_scope_version=1, sources=[
        {"sha256": "manual", "kind": "document_collection", "file": "0000.jsonl"}])
    units = [cleaned(i, text) for i, text in enumerate(("anchor", "valve gasket", "valve excluded"))]
    units[-1]["source_location"]["record"] = "chapter:2"
    first, second, third = prepare_source_context_packs(runtime, rows(tmp_path, units))
    assert first["source_context_pack"] == third["source_context_pack"]
    for _ in range(2):
        hit, = answer_retrieval.retrieve_answer_evidence(runtime, first, "valve")
        assert hit["text"] == second["text"]
        assert answer_retrieval.retrieve_answer_evidence(runtime, dict(first, source_location={}), "valve") == []
        (tmp_path / "source-context/index.sqlite3").unlink(missing_ok=True)


def test_frozen_attachment_is_reused_and_checked_again_after_replacement(tmp_path, monkeypatch):
    body = b"Calibration: use a certified gauge."
    identity = sha256(body).hexdigest()
    snapshot = tmp_path / "reading-library" / f"{identity}.txt"
    snapshot.parent.mkdir()
    snapshot.write_bytes(body)
    runtime = SimpleNamespace(path=tmp_path, recipe={
        "sources": [{"sha256": "manual", "file": "0000.pdf"}],
        "production_lead": {"goal": {"reading_composition": {"reference_editor": {
            "investigation": {"version": 1, "library": {"manual": identity}}}}}}})
    reads = []
    original = answer_retrieval._read_snapshot
    def counted(path, digest):
        reads.append(path)
        return original(path, digest)
    monkeypatch.setattr(answer_retrieval, "_read_snapshot", counted)
    for question in ("calibration", "gauge"):
        hit, = answer_retrieval.retrieve_answer_evidence(runtime, cleaned(0, "anchor"), question)
        assert hit["snapshot_sha256"] == hit["text_sha256"] == identity
    assert reads == [snapshot]
    snapshot.write_bytes(b"changed")
    with pytest.raises(ValueError, match="source_snapshot_changed"):
        answer_retrieval.retrieve_answer_evidence(runtime, cleaned(0, "anchor"), "gauge")


def test_plain_input_fallback_is_bounded_and_never_bypasses_cleaning(tmp_path):
    text = "Valve calibration. " * 500
    identity = sha256(text.encode()).hexdigest()
    snapshot = tmp_path / "inputs" / "0000.md"
    snapshot.parent.mkdir()
    snapshot.write_bytes(text.encode())
    runtime = SimpleNamespace(path=tmp_path, recipe={"sources": [{"sha256": identity, "file": snapshot.name}]})
    unit = cleaned(0, "anchor", source=identity)
    hits = answer_retrieval.retrieve_answer_evidence(runtime, unit, "calibration")
    assert 1 <= len(hits) <= 3
    for hit in hits:
        assert len(hit["text"]) <= 1400
        assert hit["text"] == text[hit["start"]:hit["end"]]
    runtime.recipe["source_cleaning"] = True
    assert answer_retrieval.retrieve_answer_evidence(runtime, unit, "calibration") == []


def test_complete_only_the_unfinished_sentence_without_crossing_focus_or_displacing_hits():
    from lib.contexts.workflows.domain.passage_ranking import complete_passage_ends, PASSAGE_CHARS

    text = "The gain is 2.4% on retrieval; the effect on QA is marginal. Do not include this."
    materials = [{"unit_id": "page", "text": text}]
    hit = {"source_id": "0", "start": 0, "length": 13}
    expanded, = complete_passage_ends(materials, [hit], {})
    assert text[:expanded["length"]] == text.split(" Do not")[0]
    second = {"source_id": "0", "start": 30, "length": 20}
    assert list(complete_passage_ends(materials, [hit, second], {}))[0] == hit
    full = [hit, {"source_id": "1", "start": 0, "length": 3 * PASSAGE_CHARS - 13}]
    assert list(complete_passage_ends([*materials, {"text": "a" * (3 * PASSAGE_CHARS)}], full, {})) == full
    unit = {"text": "的限制。\n", "qa_contract": {"source_line_ranges": [
        {"material_id": "page", "start_line": 2, "end_line": 2}]}}
    materials[0]["text"] = "这是有条件的实验结果和测量\n的限制。\n"
    assert list(complete_passage_ends(materials, [hit], unit)) == [hit]
