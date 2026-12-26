"""Cross-run retrieval reuses rankings without sharing another run's evidence."""
import json

import numpy as np
import pytest

from lib.contexts.workflows.infrastructure import document_embeddings
from lib.contexts.workflows.infrastructure.answer_retrieval import retrieve_answer_evidence
from lib.infrastructure.workflow_source_context import prepare_source_context_packs
from test_workflow_source_context import cleaned, rows, workflow


@pytest.fixture(scope="session", autouse=True)
def mock_llm_server():
    """Only the deterministic encoder below is used."""
    yield


@pytest.fixture
def encoded(monkeypatch):
    documents = []

    class Encoder:
        identity = "offline-cold-synonym-v1"

        def embed(self, texts):
            documents.extend(texts)
            return np.array([[1, 0] if "cold" in t else [-1, 0] for t in texts], dtype=np.float32)

        def query(self, text):
            return np.array([1, 0] if "frigid" in text else [0, 1], dtype=np.float32)

    monkeypatch.setattr(document_embeddings, "get_embedder", Encoder)
    monkeypatch.setattr(document_embeddings, "passages", lambda text: [(0, len(text))])
    return documents


def prepare(root, run, units, **config):
    path = root / "workflows" / run
    path.mkdir(parents=True)
    runtime = workflow(path)
    runtime.recipe.update(document_index_version=1, answer_retrieval_version=1, **config)
    prepared = list(prepare_source_context_packs(runtime, rows(path, units)))
    manifest = json.loads((path / "source-context/manifest.json").read_text(encoding="utf-8"))
    return runtime, prepared, manifest["index_reuse"]


def test_reorder_reuses_each_document_with_current_ids_and_only_rebuilds_changed_text(tmp_path, encoded):
    units = [cleaned(0, "opening"), cleaned(1, "cold storage"), cleaned(0, "hot tea", source="tea")]
    _, _, first = prepare(tmp_path, "first", units)
    assert first["misses"] == 2 and len(encoded) == 3
    encoded.clear()

    reordered = [dict(unit, id="new-" + unit["id"]) for unit in [units[2], *units[:2]]]
    runtime, (_, anchor, target), second = prepare(tmp_path, "second", reordered, brief="Another task")
    assert second["hits"] == 2 and second["units_reused"] == 3 and encoded == []
    hit, = retrieve_answer_evidence(runtime, anchor, "frigid")
    assert hit["unit_id"] == target["id"] and hit["text"] == target["text"]

    reordered[0] = cleaned(0, "iced tea", source="tea")
    _, _, third = prepare(tmp_path, "third", reordered)
    assert third["hits"] == third["misses"] == 1 and encoded == ["iced tea"]


def test_semantic_only_answer_quotes_authenticated_span_without_lexical_overlap(tmp_path, encoded, monkeypatch):
    prefix = "Introduction. " * 150
    body = prefix + "cold storage"
    monkeypatch.setattr(document_embeddings, "passages", lambda text:
                        [(0, len(prefix)), (len(prefix), len(text))] if text == body else [(0, len(text))])
    runtime, (anchor, _), _ = prepare(tmp_path, "semantic", [cleaned(0, "opening"), cleaned(1, body)])
    hit, = retrieve_answer_evidence(runtime, anchor, "frigid")
    assert hit["start"] > 0 and hit["text"] == body[hit["start"]:hit["end"]]
    assert "cold storage" in hit["text"]
    assert retrieve_answer_evidence(runtime, anchor, "unrelated") == []


def test_lexical_search_survives_missing_model_and_deleted_shared_index(tmp_path, monkeypatch):
    monkeypatch.setattr(document_embeddings, "get_embedder", lambda: None)
    runtime, (anchor, target), _ = prepare(tmp_path, "lexical", [cleaned(0, "opening"), cleaned(1, "cold storage")])
    hit, = retrieve_answer_evidence(runtime, anchor, "storage")
    assert hit["text"] == target["text"]
    index, = (tmp_path / ".source-library/retrieval").rglob("*.sqlite3")
    index.unlink()
    assert retrieve_answer_evidence(runtime, anchor, "storage") == [hit]
    assert not index.exists()


def test_lexical_and_semantic_results_cannot_cross_jsonl_records(tmp_path, encoded):
    units = [cleaned(i, text) for i, text in enumerate(["opening", "cold storage", "cold unrelated storage"])]
    units[-1]["source_location"]["record"] = "chapter:2"
    runtime, (anchor, allowed, _), _ = prepare(tmp_path, "records", units,
        sources=[{"sha256": "manual", "file": "0000.jsonl"}], source_context_scope_version=1)
    for question in ("storage", "frigid"):
        hit, = retrieve_answer_evidence(runtime, anchor, question)
        assert hit["unit_id"] == allowed["id"]
        assert retrieve_answer_evidence(runtime, dict(anchor, source_location={}), question) == []
