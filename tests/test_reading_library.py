"""Freeze reading evidence at creation and never widen a candidate's source."""
from hashlib import sha256
from types import SimpleNamespace

import pytest

from lib.bootstrap.review_evolution import reading_source_text
from lib.bootstrap.workflow_execution import freeze_reading_library
from lib.infrastructure import training_workflow as engine
from lib.infrastructure.workflow_source_context import prepare_source_context_packs
from test_workflow_source_context import cleaned, rows, workflow


@pytest.fixture(scope="session", autouse=True)
def mock_llm_server():
    yield  # Task creation and local lookup need no model.


def test_creation_freezes_only_matching_attachments_by_content(tmp_path, monkeypatch):
    directory = tmp_path / "library"
    directory.mkdir()
    monkeypatch.setenv("DATAFORGE_READING_LIBRARY", str(directory))
    monkeypatch.setenv("DATAFORGE_READING_WRITER", "adaptive")
    text = "第一节\r\n范围与适用条件。\f第二节\n例外。"
    body = text.encode()
    identity = sha256(body).hexdigest()
    sources = [tmp_path / name for name in ("a.txt", "b.txt", "c.md")]
    source_ids = []
    for source in sources:
        source.write_bytes(f"阅读节选 {source.name}".encode())
        source_ids.append(sha256(source.read_bytes()).hexdigest())
    for source_id in source_ids[:2]:
        (directory / f"{source_id}.txt").write_bytes(body)
    (directory / "unrelated.txt").write_bytes(b"unrelated")

    output = tmp_path / "output"
    run_id = engine.create_run(output, sources=sources, targets=["sft"], brief="/goal +cite 根据节选回答")
    path = engine.run_path(output, run_id)
    recipe = engine.read_json(path / "recipe.json")
    assert engine.read_json(path / "state.json")["recipe_hash"] == engine.digest(recipe)
    policy = recipe["production_lead"]["goal"]["reading_composition"]["reference_editor"]["investigation"]
    assert policy["library"] == dict.fromkeys(source_ids[:2], identity)
    assert str(directory) not in str(recipe) and text not in str(recipe)
    snapshot = path / "reading-library" / f"{identity}.txt"
    assert list(snapshot.parent.iterdir()) == [snapshot]
    runtime = SimpleNamespace(path=path, recipe=recipe)
    for source_id in source_ids:
        (directory / f"{source_id}.txt").write_bytes(b"replacement")
    monkeypatch.delenv("DATAFORGE_READING_LIBRARY")
    for source_id in source_ids[:2]:
        assert reading_source_text(runtime, {"source_id": source_id}, "片段") == text
    assert reading_source_text(runtime, {"source_id": source_ids[2]}, "片段") == "阅读节选 c.md"
    assert reading_source_text(runtime, {"source_id": "unknown"}, "片段") == "片段"

    snapshot.write_bytes(b"changed")
    with pytest.raises(ValueError, match="source_snapshot_changed"):
        reading_source_text(runtime, {"source_id": source_ids[0]}, "片段")
    (path / "inputs" / recipe["sources"][2]["file"]).unlink()
    with pytest.raises(ValueError, match="source_snapshot_changed"):
        reading_source_text(runtime, {"source_id": source_ids[2]}, "片段")


def test_old_recipe_ignores_even_an_invalid_local_directory(tmp_path, monkeypatch):
    monkeypatch.setenv("DATAFORGE_READING_LIBRARY", str(tmp_path / "absent"))
    recipe = {"production_lead": {"goal": {"reading_composition": {"reference_editor": {}}}}}
    freeze_reading_library(recipe, tmp_path)
    runtime = SimpleNamespace(path=tmp_path, recipe=recipe)
    assert reading_source_text(runtime, {"source_id": "opaque"}, "片段") == "片段"
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(("kind", "expected"), [
    ("document_collection", "同记录首段\n\n同记录尾段"),
    ("pdf", "同记录首段\n\n同记录尾段\n\n另一条记录"),
])
def test_pack_lookup_is_verified_and_stays_in_the_document(tmp_path, kind, expected):
    runtime = workflow(tmp_path)
    runtime.recipe.update(source_context_scope_version=1, sources=[
        {"sha256": "one", "file": "0000.jsonl" if kind == "document_collection" else "0000.pdf", "kind": kind},
        {"sha256": "other", "file": "0001.pdf"}],
        production_lead={"goal": {"reading_composition": {"reference_editor": {"investigation": {"version": 1}}}}})
    units = [cleaned(0, "同记录首段", source="one"), cleaned(1, "同记录尾段", source="one"),
             cleaned(2, "另一条记录", source="one"), cleaned(3, "其他文件", source="other")]
    units[2]["source_location"]["record"] = "chapter:2"
    first, *_, last = prepare_source_context_packs(runtime, rows(tmp_path, units))
    assert first["source_context_pack"] == last["source_context_pack"]
    row = {"source_id": "one", "source_context": first}
    assert reading_source_text(runtime, row, "片段") == expected
    assert reading_source_text(runtime, {"source_id": "one"}, "片段") == "片段"
    first["source_context_pack"]["prefix_sha256"] = "changed"
    with pytest.raises(ValueError, match="source_context_pack_changed"):
        reading_source_text(runtime, row, "片段")
