"""Academic crop releases and model-visible supervision, without weights or generation."""
from hashlib import sha256
import json
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
import pytest

from lib.bootstrap.visual_latex import build_visual_latex, visual_latex_sft
from lib.contexts.datasets.contracts import visual_latex_issues, visual_latex_prompt
from lib.visual_latex import main


def _lines(path, rows):
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def test_compilable_table_can_still_have_a_spurious_column():
    body = r"\begin{tabular}{lccccc}db & fold & lgbm & xgb & diff \\ sd & & 1 & 2 & 3 \end{tabular}"
    assert "table_column_count_disagrees" in visual_latex_issues("table", body)
    assert not visual_latex_issues("table", body.replace("lccccc", "lcccc"))


@pytest.fixture
def regions(tmp_path):
    rows = []
    for label, split in (("x", "train"), ("y", "validation")):
        image = Image.new("RGB", (400, 128), "white")
        ImageDraw.Draw(image).text((50, 40), f"{label} = 1", fill="black", font=ImageFont.load_default(size=40))
        image.save(tmp_path / f"{label}.png")
        image.save(tmp_path / f"{label}.pdf", resolution=288)
        rows.append({"id": label, "paper_id": f"paper-{label}", "split": split, "kind": "equation",
                     "title": f"Study {label}", "url": f"https://example.org/{label}", "license": "CC BY 4.0",
                     "image": f"{label}.png", "pdf": f"{label}.pdf", "page": 1, "bbox": [0, 0, 100, 32],
                     "latex": r"\[" + label + r"=1\]", "verified": True})
    return rows


def test_cli_replays_inspected_crops_without_exposing_paper_or_holdout(tmp_path, regions, capsys):
    source, release = tmp_path / "regions.jsonl", tmp_path / "release"
    _lines(source, regions)
    main(["build", "--input", str(source), "--output", str(release)])
    manifest = json.loads(capsys.readouterr().out)
    assert manifest["counts"] == manifest["papers"] == {"train": 1, "validation": 1}
    main(["check", "--release", str(release)])
    assert json.loads(capsys.readouterr().out) == manifest
    assert "tabular" in visual_latex_prompt("table")
    assert "$...$" in visual_latex_prompt("paragraph")
    assert "expected_tabular" in visual_latex_issues("table", r"\[a\]")
    audit = [json.loads(line) for line in (release / "audit.jsonl").read_bytes().splitlines()]
    for region, receipt in zip(regions, audit, strict=True):
        split = region["split"]
        row = json.loads((release / f"{split}.jsonl").read_bytes())
        assert set(row) == {"messages", "images"}
        assert row["messages"] == [{"role": "user", "content": visual_latex_prompt("equation")},
                                   {"role": "assistant", "content": region["latex"]}]
        assert row["images"] == [receipt["image"]]
        assert (release / receipt["image"]).read_bytes() == (tmp_path / region["image"]).read_bytes()
        assert receipt["pdf_sha256"] == sha256((tmp_path / region["pdf"]).read_bytes()).hexdigest()
        assert not Path(receipt["image"]).is_absolute()
    with pytest.raises(FileExistsError):
        build_visual_latex(source, release)


@pytest.mark.parametrize("invalid", [
    {"verified": False}, {"verified": "true"}, {"verified": 1}, {"page": 2}, {"bbox": [0, 0, 101, 32]},
    {"image": "../x.png"}, {"paper_id": "paper-x"}, {"pdf": "x.pdf"}, {"image": "x.png"}, {"id": "x"},
    {"latex": r"\[\input{other}\]"}, {"split": "train"}, {"latex": "not display math"},
])
def test_rejects_unverified_mislocated_duplicate_or_leaked_input_atomically(tmp_path, regions, invalid):
    regions[1].update(invalid)
    source, release = tmp_path / "regions.jsonl", tmp_path / "release"
    _lines(source, regions)
    with pytest.raises(ValueError):
        build_visual_latex(source, release)
    assert not release.exists()


@pytest.mark.parametrize("changed", ["image", "train", "audit", "validation"])
def test_changed_release_stops_before_processor_or_optimizer(tmp_path, regions, changed):
    source, release = tmp_path / "regions.jsonl", tmp_path / "release"
    _lines(source, regions)
    build_visual_latex(source, release)
    if changed == "image":
        image = json.loads((release / "train.jsonl").read_bytes())["images"][0]
        (release / image).write_bytes((tmp_path / "y.png").read_bytes())
    elif changed == "audit":
        audit = release / "audit.jsonl"
        audit.write_bytes(audit.read_bytes().replace(b'"verified":true', b'"verified":false'))
    else:
        stream = release / f"{changed}.jsonl"
        stream.write_bytes(stream.read_bytes().replace(b"=1", b"=9"))
    with pytest.raises(ValueError):
        visual_latex_sft().execute(release, model=tmp_path / "missing-model", output=tmp_path / "run")
    assert not (tmp_path / "run").exists()


def test_verified_but_unreadable_source_never_publishes(tmp_path, regions):
    source, release = tmp_path / "regions.jsonl", tmp_path / "release"
    _lines(source, regions)
    with Image.open(tmp_path / "x.png") as image:
        small = image.resize((100, 32))
    small.save(tmp_path / "x.png")
    with pytest.raises(ValueError, match="readability review"):
        build_visual_latex(source, release)
    assert not release.exists()


def test_processor_downsampling_blocks_even_a_clear_source_before_training(tmp_path, regions, monkeypatch):
    import sys
    from functools import partial
    from types import SimpleNamespace
    from lib.contexts.datasets.infrastructure.visual_latex import check_visual_latex_release
    from lib.contexts.training.api import RunVisualLatexSft
    from lib.contexts.training.infrastructure.visual_latex import prepare_visual_latex

    torch = pytest.importorskip("torch")
    source, release, model = tmp_path / "regions.jsonl", tmp_path / "release", tmp_path / "model"
    _lines(source, regions)
    build_visual_latex(source, release)
    model.mkdir()
    config = {"model_type": "qwen3_5", "vision_config": {"patch_size": 16},
              "text_config": {"max_position_embeddings": 128}}
    (model / "config.json").write_text(json.dumps(config), encoding="utf-8")
    (model / "preprocessor_config.json").write_text("{}", encoding="utf-8")
    image_processor = SimpleNamespace(patch_size=16, merge_size=2, temporal_patch_size=2,
                                      do_normalize=False, do_rescale=False)
    processor = SimpleNamespace(image_token_id=9, image_processor=image_processor)
    loader = SimpleNamespace(from_pretrained=lambda *a, **kw: processor)
    monkeypatch.setitem(sys.modules, "transformers", SimpleNamespace(AutoProcessor=loader,
                                                                    Qwen2VLImageProcessor=SimpleNamespace))

    def encode(root, row, processor):
        with Image.open(root / row["images"][0]) as image:
            pixels = image.convert("RGB")
        return {"input_ids": torch.tensor([[9, 9, 9, 1, 2]]), "labels": torch.tensor([[-100, -100, -100, 1, 2]]),
                "pixel_values": torch.ones(12, 1536), "image_grid_thw": torch.tensor([[1, 2, 6]])}, pixels

    app = RunVisualLatexSft(check_visual_latex_release, partial(prepare_visual_latex, encode_pair=encode),
                            lambda *a, **kw: pytest.fail("Must not reach optimizer"))
    report = app.execute(release, model=model, output=tmp_path / "run")
    assert report["status"] == "preflight_blocked"
    example = report["readability"]["train"]["examples"][0]
    assert example["rendered_size"] == [96, 32] and example["image_tokens"] == 3
    assert example["glyph_height"] >= 10 > example["effective_glyph_height"]
    assert "rendered_glyph_too_small" in example["issues"]


def test_qwen_patch_replay_preserves_rgb_and_blocks_loss_of_detail(tmp_path, regions):
    from types import SimpleNamespace
    from PIL import ImageFilter
    from lib.contexts.training.infrastructure.visual_latex import _processor_readability, qwen_processed_image

    torch = pytest.importorskip("torch")
    transformers = pytest.importorskip("transformers")
    image_processor = transformers.Qwen2VLImageProcessor(
        do_resize=False, patch_size=16, merge_size=2, temporal_patch_size=2)
    processor = SimpleNamespace(image_processor=image_processor, image_token_id=9)
    with Image.open(tmp_path / regions[0]["image"]) as original:
        image = original.crop((0, 0, 384, 128))
    ImageDraw.Draw(image).rectangle((270, 55, 290, 71), fill=(200, 80, 30))
    batch = image_processor(images=[image], return_tensors="pt")
    assert qwen_processed_image(batch, image_processor).tobytes() == image.tobytes()

    # Same grid and same source, but lost detail in the pixels actually fed to the model.
    blurred = image_processor(images=[image.filter(ImageFilter.GaussianBlur(3))], return_tensors="pt")
    blurred["input_ids"] = torch.full((1, 48), 9)
    entry = _processor_readability(image, blurred, processor)
    assert entry["status"] == "review" and "processed_blurred" in entry["issues"]
    assert entry["processed"]["edge_strength"] < entry["edge_strength"]
    batch["pixel_values"][0, 0] += 1
    with pytest.raises(ValueError, match="repeated"):
        qwen_processed_image(batch, image_processor)


def test_inspected_source_hash_rejects_replacement_even_at_same_dimensions(tmp_path, regions):
    source = tmp_path / "regions.jsonl"
    _lines(source, regions)
    for name, identity, asset, fields in (
            ("papers.jsonl", "paper_id", "pdf", ("title", "url", "license", "split")),
            ("images.jsonl", "id", "image", ("page", "bbox"))):
        _lines(tmp_path / name, [{**{k: row[k] for k in (identity, asset, *fields)},
                                  "sha256": sha256((tmp_path / row[asset]).read_bytes()).hexdigest()}
                                 for row in regions])
    hashes = {path.name: sha256(path.read_bytes()).hexdigest() for path in tmp_path.glob("*.jsonl")}
    (tmp_path / "verification.json").write_text(json.dumps({"source_hashes": hashes}), encoding="utf-8")
    build_visual_latex(source, tmp_path / "v1")
    (tmp_path / "x.png").write_bytes((tmp_path / "y.png").read_bytes())
    with pytest.raises(ValueError, match="images.jsonl"):
        build_visual_latex(source, tmp_path / "v2")


def test_cpu_inspection_does_not_query_a_hidden_gpu(tmp_path, monkeypatch):
    import sys
    from types import SimpleNamespace
    from lib.contexts.training.infrastructure.transformers_backend import TransformersTrainingBackend

    (tmp_path / "config.json").write_text("{}", encoding="utf-8")
    tokenizer = SimpleNamespace(chat_template="", eos_token="", eos_token_id=1, pad_token_id=0)
    loader = SimpleNamespace(from_pretrained=lambda *a, **kw: tokenizer)
    monkeypatch.setitem(sys.modules, "transformers", SimpleNamespace(AutoTokenizer=loader))
    monkeypatch.setitem(sys.modules, "torch", SimpleNamespace())
    facts = TransformersTrainingBackend().inspect(tmp_path, cpu=True)
    assert facts["cuda_available"] is False and "device" not in facts


def test_visual_batch_keeps_context_and_all_supervised_predictions():
    torch = pytest.importorskip("torch")
    from lib.contexts.training.infrastructure.transformers_backend import _one_visual_batch

    batch = {"input_ids": torch.tensor([[0, 9, 9, 1, 2, 3, 4, 5]]),
             "labels": torch.tensor([[-100, -100, -100, -100, 2, 3, 4, -100]]),
             "pixel_values": torch.ones(8, 16), "image_grid_thw": torch.tensor([[1, 2, 4]])}
    prepared = _one_visual_batch([batch])
    assert prepared["pixel_values"] is batch["pixel_values"]
    assert prepared["input_ids"].shape == (1, 8)
    logits = torch.arange(80).reshape(8, 10).float()
    logits[4, 3] = 100
    loss = torch.nn.functional.cross_entropy
    reference = loss(logits[:-1], batch["labels"][0, 1:])
    actual = loss(logits[-prepared["logits_to_keep"]:-1], prepared["labels"][0, 1:])
    torch.testing.assert_close(actual, reference)
    with pytest.raises(ValueError):
        _one_visual_batch([{"input_ids": batch["input_ids"]}])
