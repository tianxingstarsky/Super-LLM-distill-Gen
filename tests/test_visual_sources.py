"""Offline visual ingestion, including immutable parser, cache and repair inputs."""
import base64
from hashlib import sha256
import json

from PIL import Image
import pytest

from lib.contexts.workflows.infrastructure.execution_runtime import CheckpointedBatchRuntime
from lib.contexts.workflows.infrastructure.visual_sources import load_visual_sources
from lib.infrastructure import document_vision, training_workflow as engine
from lib.infrastructure.workflow_source_context import load_context_pack
from lib.infrastructure.workflow_store import read_visual_source
from lib.io_utils import atomic_json
from tests.test_document_vision import TEXT, config, image, parser


@pytest.fixture(scope="session", autouse=True)
def mock_llm_server():
    """All transcription replies are supplied locally."""
    yield


def workflow(root, sources, *, targets=("sft",), **options):
    config(root)
    output = root / "output"
    identifier = engine.create_run(output, sources=sources, targets=targets, settings_root=root,
                                   document_parser=parser(), **options)
    runtime = engine.Workflow(output, identifier, root)
    runtime.ask = lambda *args, **kwargs: {"text": TEXT, "uncertain": False}
    return runtime


def prepare(runtime):
    batch = CheckpointedBatchRuntime(runtime)
    return list(batch.prepare_inputs(batch.plan()).generation_candidates)


@pytest.mark.parametrize("extension", ["png", "jpg", "jpeg", "webp"])
def test_visual_original_survives_cleaning_and_cross_run_cache(tmp_path, monkeypatch, extension):
    source = image(tmp_path, "original." + extension)
    original = source.read_bytes()
    stored = "jpg" if extension == "jpeg" else extension
    reference = f"images/{sha256(original).hexdigest()}.{stored}"
    first = workflow(tmp_path, [source], adaptive_sft=True)
    assert first.recipe["visual_sft_version"] == 1
    assert "multiturn" in first.recipe["targets"]
    assert "docling_" not in first.prompt_text("workflow.document_vision", stage="ingest")
    assert first.recipe["prompts"]["workflow.document_vision"]["version"] == "1.0.1"
    rows = prepare(first)
    assert rows[0]["images"] == [reference]
    assert rows[0]["source_cleaning"]["status"] == "accepted"
    assert engine.read_json(first.path / "input_records.json")[0]["images"] == [reference]
    assert (first.path / reference).read_bytes() == original
    assert "data:image" not in (first.path / "input_records.json").read_text(encoding="utf-8")
    second = workflow(tmp_path, [source], targets=["multiturn"])
    monkeypatch.setattr(document_vision, "visual_parts", lambda *a, **kw: pytest.fail("reparsed"))
    second.ask = lambda *args, **kwargs: pytest.fail("reread image")
    assert prepare(second)[0]["images"] == [reference]
    assert second.state["source_library"]["hits"] == 1
    mime = "jpeg" if extension == "jpg" else extension
    assert load_visual_sources(second.path, [reference]) == [
        f"data:image/{mime};base64," + base64.b64encode(original).decode("ascii")]
    (first.path / reference).write_bytes(b"changed")
    with pytest.raises(ValueError, match="invalid_visual_source"):
        load_visual_sources(first.path, [reference])
    assert read_visual_source(second.path, reference) == original


def test_visual_pdf_reuses_readings_and_keeps_pages_separate(tmp_path, monkeypatch):
    source = tmp_path / "two.pdf"
    Image.new("RGB", (60, 80), "red").save(source, save_all=True,
        append_images=[Image.new("RGB", (60, 80), "green")])
    plain = tmp_path / "note.txt"
    plain.write_text(TEXT, encoding="utf-8")
    rasters = list(document_vision.visual_parts(source))
    cpt = workflow(tmp_path, [source], targets=["cpt"])
    assert "visual_sft_version" not in cpt.recipe
    assert not any("images" in row for row in cpt.iter_source_units(cpt.recipe["sources"][0]))
    for attempt in range(2):
        runtime = workflow(tmp_path, [source, plain])
        runtime.ask = lambda *args, **kwargs: pytest.fail("reread PDF")
        if attempt:
            monkeypatch.setattr(document_vision, "visual_part", lambda *a, **kw: pytest.fail("rerendered page"))
        rows = prepare(runtime)
        assert len(rows) == 3 and "images" not in rows[2]
        for raster, row in zip(rasters, rows):
            assert row["source_location"]["record"] == raster["location"]
            assert row["images"] == [f"images/{raster['image_sha256']}.png"]
            assert load_visual_sources(runtime.path, row["images"]) == [raster["image"]]
        for row in rows:
            materials = load_context_pack(runtime.path, row["source_context_pack"])["materials"]
            assert [item["source_location"] for item in materials] == [row["source_location"]]


def test_only_embedded_docx_image_gets_a_visual_reference(tmp_path):
    import docx
    document = docx.Document()
    document.add_paragraph(TEXT)
    document.add_picture(str(image(tmp_path)))
    source = tmp_path / "guide.docx"
    document.save(source)
    runtime = workflow(tmp_path, [source])
    text, visual = list(runtime.iter_source_units(runtime.recipe["sources"][0]))
    assert "images" not in text
    assert visual["source_location"]["record"] == "block:2:image:1"
    assert load_visual_sources(runtime.path, visual["images"]) == [list(document_vision.visual_parts(source))[1]["image"]]


def test_model_cleaning_retains_the_image_for_dialogue_planning(tmp_path):
    from tests.test_cpt_model_processing import CLEAN, MODEL_CONFIG, ORIGINAL, Cleaner, Reviewer
    runtime = workflow(tmp_path, [image(tmp_path)], targets=["cpt", "sft"], cpt_processing=MODEL_CONFIG)
    replies = {"workflow.document_vision": {"text": ORIGINAL, "uncertain": False},
               "workflow.cpt_clean": json.loads(Cleaner().chat([])),
               "workflow.cpt_review": json.loads(Reviewer().chat([]))}
    runtime.ask = lambda key, role, prompt, data, **kwargs: replies[prompt]
    unit, = prepare(runtime)
    original, = engine.read_json(runtime.path / "input_records.json")
    assert original["text"] == ORIGINAL and unit["text"] == CLEAN
    assert unit["images"] == original["images"]


def test_visual_schema_is_still_strict_and_custom_prompts_are_literal(tmp_path):
    runtime = workflow(tmp_path, [image(tmp_path)],
        node_prompts={"ingest": {"workflow.document_vision": "custom transcript"}})
    assert runtime.prompt_text("workflow.document_vision", stage="ingest") == "custom transcript"
    runtime.ask = lambda *args, **kwargs: {"kind": "chart", "text": TEXT, "uncertain": False}
    row, = runtime.iter_source_units(runtime.recipe["sources"][0])
    assert row["status"] == "quarantined" and row["reason"] == "invalid_document_parse_schema"
    assert not (runtime.path / "images").exists()


def test_existing_frozen_vision_run_keeps_original_protocol_and_text_input(tmp_path):
    from lib.prompts import get, render
    queued = workflow(tmp_path, [image(tmp_path)])
    recipe = queued.recipe
    recipe.pop("visual_sft_version")
    old = get("workflow.document_vision", version="1.3.0")
    recipe["node_prompt_templates"]["ingest"][old.id] = render(old)
    recipe["prompts"][old.id] = {"version": old.version, "sha256": engine.digest(old.template)}
    atomic_json(queued.path / "recipe.json", recipe)
    atomic_json(queued.path / "state.json", {**queued.state, "recipe_hash": engine.digest(recipe)})
    resumed = engine.Workflow(tmp_path / "output", queued.path.name, tmp_path)
    resumed.ask = queued.ask
    assert resumed.prompt_text(old.id, stage="ingest") == render(old)
    assert "images" not in prepare(resumed)[0]
    assert not (resumed.path / "images").exists()


def test_cached_raster_is_never_trusted_after_mutation(tmp_path):
    source = tmp_path / "page.pdf"
    Image.new("RGB", (60, 80), "green").save(source)
    first = workflow(tmp_path, [source])
    reference = prepare(first)[0]["images"][0]
    (tmp_path / "output/.source-library" / reference).write_bytes(b"wrong page")
    second = workflow(tmp_path, [source])
    second.ask = lambda *args, **kwargs: pytest.fail("reread PDF")
    with pytest.raises(ValueError, match="invalid_visual_source"):
        prepare(second)
    assert read_visual_source(first.path, reference)
    assert not (second.path / reference).exists()


def test_repair_inherits_vision_binding_and_only_copies_selected_image(tmp_path, monkeypatch):
    from lib.bootstrap.automatic_review import checkpoint_review_input, repair_branch
    from lib.contexts.review.infrastructure.automatic_adapter import AuthenticatedRepairAdapter

    output = tmp_path / "output"
    parent = workflow(tmp_path, [image(tmp_path), image(tmp_path, "second.jpg")])
    first, second = prepare(parent)
    candidate = {**first, "source_context": first, "status": "eligible",
                 "messages": [{"role": "user", "content": "<image>\nWhat is visible?"},
                              {"role": "assistant", "content": TEXT}]}
    engine.write_jsonl(parent.path / "stage-results/sft.jsonl", [candidate])
    atomic_json(parent.path / "state.json", {**parent.state, "status": "cancelled"})
    selected = checkpoint_review_input(output, parent.path.name, "sft", first["id"])
    child_id = engine.create_run(output, targets=["sft"], repair_inputs=[selected],
        review_repair={"mode": "auto", "max_rounds": 0})
    child = engine.Workflow(output, child_id, tmp_path)
    assert child.recipe["visual_sft_version"] == 1
    assert child.recipe["document_parser"] == parent.recipe["document_parser"]
    assert child.recipe["node_models"]["ingest"] == parent.recipe["node_models"]["ingest"]
    assert child.recipe["endpoint_pins"]["ingest"] == parent.recipe["endpoint_pins"]["ingest"]
    assert not (child.path / "images").exists()

    class ReviewStarted(Exception):
        pass

    def stop_before_review(*args):
        raise ReviewStarted

    monkeypatch.setattr(AuthenticatedRepairAdapter, "review", stop_before_review)
    with pytest.raises(ReviewStarted):
        repair_branch(child).execute()
    assert engine.read_json(child.path / "input_records.json")[0]["images"] == first["images"]
    assert load_visual_sources(child.path, first["images"]) == load_visual_sources(parent.path, first["images"])
    assert not (child.path / second["images"][0]).exists()
    (parent.path / first["images"][0]).write_bytes(b"changed")
    with pytest.raises(ValueError, match="invalid_visual_source"):
        repair_branch(child).execute()


def test_visual_reader_rejects_escape_links_and_mislabeled_content(tmp_path):
    raw = image(tmp_path).read_bytes()
    digest = sha256(raw).hexdigest()
    (tmp_path / "images").mkdir()
    wrong = f"images/{digest}.jpg"
    (tmp_path / wrong).write_bytes(raw)
    linked = f"images/{digest}.png"
    (tmp_path / linked).hardlink_to(tmp_path / "scan.png")
    for reference in [None, "images/../scan.png", str(tmp_path / linked), linked, wrong]:
        with pytest.raises(ValueError, match="invalid_visual_source"):
            read_visual_source(tmp_path, reference)
