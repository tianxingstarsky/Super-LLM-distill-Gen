"""The comparison sees both drafts and the image, never a target transcript."""
import json
from types import SimpleNamespace

from PIL import Image, ImageDraw, ImageFont
import pytest

from lib.bootstrap.visual_latex import build_visual_latex
from lib.contexts.datasets.contracts import restore_column_spec, visual_latex_issues
from lib.contexts.workflows.application.answer_contrast import learn_answer_contrast
from lib.contexts.workflows.domain.dialogue import dialogue_digest
from lib.contexts.workflows.domain.experience_evolution import digest
from lib.contexts.workflows.infrastructure.paper_recognition import assessed_readings, read_paper_images
from lib.contexts.workflows.infrastructure.strata_vision import StrataVision, observed_grid


def test_qwen4_preprocessing_matches_strata_native_grids(tmp_path):
    import struct

    reader = StrataVision(300)
    # Real SVE1 observations for the full page and two different crop aspect ratios.
    assert reader.canvas((1786, 2526)) == (448, 640)
    assert reader.canvas((3739, 823)) == (1152, 256)
    canvas, box = reader.preview(Image.new("RGB", (1781, 479), "white"))
    assert canvas.size == (1056, 256) and box == (52, 0, 1004, 256)
    assert canvas.getpixel((51, 80)) == (0, 0, 0) and canvas.getpixel((52, 80)) == (255, 255, 255)
    name = "a" * 32
    folder = tmp_path / "strata-vision-test"
    folder.mkdir()
    header = folder / (name + ".sve")
    header.write_bytes(struct.pack("<4s4I", b"SVE1", 280, 14, 20, 1) + bytes(280 * 4))
    assert observed_grid(name, [14, 20], root=tmp_path)["status"] == "matched"
    assert observed_grid(name, [20, 14], root=tmp_path)["status"] == "mismatch"
    header.write_bytes(header.read_bytes()[:20])
    assert observed_grid(name, [14, 20], root=tmp_path)["status"] == "invalid"


def test_page_preflight_isolates_region_and_never_submits_failed_rerenders(tmp_path):
    page = Image.new("RGB", (1600, 2000), "white")
    ImageDraw.Draw(page).text((200, 400), "letter height 16", font=ImageFont.load_default(size=16), fill="black")
    page.save(tmp_path / "p.png")
    page.save(tmp_path / "p.pdf")
    region = dict(id="p", paper_id="paper", kind="paragraph", page=1, image="p.png",
                  image_scope="page", pdf="p.pdf", bbox=[40, 90, 140, 120])
    manifest = tmp_path / "regions.jsonl"
    manifest.write_text(json.dumps(region), encoding="utf8")
    endpoint = _endpoint("letter height 16", "KEEP_ORIGINAL")

    def run(directory, crop):
        read_paper_images(endpoint, manifest, directory, guided=True, reader=StrataVision(300),
                          read_program=lambda *args: dict(status="extracted", marks={}, text="letter height 16",
                                                         page_size=[400, 500], bbox=region["bbox"]),
                          render_program=lambda *args: crop)
        return json.loads((directory / digest("p") / "reading.json").read_bytes())["draft"]

    assert run(tmp_path / "low", page)["status"] == "requires_better_image"
    assert not endpoint.calls
    local = Image.new("RGB", (500, 150), "white")
    ImageDraw.Draw(local).text((30, 30), "letter height 16", font=ImageFont.load_default(size=40), fill="black")
    draft = run(tmp_path / "clear", local)
    assert draft["readability"]["initial"]["strata"]["status"] == "review"
    assert draft["readability"]["final"]["strata"]["status"] == "clear"
    assert draft["readability"]["source_sha256"] != draft["image_sha256"]
    assert draft["readability"]["rerendered"] and len(endpoint.calls) == 2


def test_missing_table_preamble_requires_both_flat_grids_to_agree():
    bad = r"\begin{tabular} A & B & C \\ 2 & 73.0 & 5 \\ \end{tabular}"
    revised = bad.replace("73.0", "73.3")
    assert "table_preamble_missing" in visual_latex_issues("table", bad)
    fixed = restore_column_spec(bad, revised)
    assert fixed.replace("{lcc}", "") == revised and fixed != revised
    assert not visual_latex_issues("table", fixed)
    assert restore_column_spec(bad.replace("& B", ""), revised) == revised
    nested = bad.replace("A", r"\multicolumn{2}{c}{A}")
    assert restore_column_spec(nested, nested) == nested


@pytest.fixture
def inputs(tmp_path):
    image = Image.new("RGB", (380, 100), "white")
    ImageDraw.Draw(image).text((25, 20), "x = 1", font=ImageFont.load_default(size=50), fill="black")
    image.save(tmp_path / "a.png")
    manifest = tmp_path / "regions.jsonl"
    manifest.write_text(json.dumps(dict(id="a", paper_id="paper", page=1, kind="equation", image="a.png",
                                        latex="DO_NOT_SEND", pdf="paper.pdf", bbox=[0, 0, 95, 25])), encoding="utf8")
    image.save(tmp_path / "paper.pdf", resolution=288)
    return manifest, tmp_path / "run"


def _endpoint(*responses):
    calls = []
    def request(body):
        text = responses[len(calls)]
        calls.append(body)
        return dict(model="vision", choices=[dict(message=dict(content=text), finish_reason="stop")])
    return SimpleNamespace(model="vision", cap=32768, request=request, calls=calls)


@pytest.mark.parametrize("training_only", [False, True])
def test_scan_projects_only_independent_matches_and_resumes_with_no_model_calls(tmp_path, monkeypatch, training_only):
    from test_document_model_parser import text_pdf
    from lib.bootstrap import paper_recognition
    from lib.contexts.documents.infrastructure import paper_discovery
    from lib.contexts.workflows.infrastructure import paper_recognition as records

    manifest, output = tmp_path / "papers.jsonl", tmp_path / "run"
    with manifest.open("w", encoding="utf8") as stream:
        for i, split in enumerate(("train", "validation")):
            text_pdf(tmp_path, pages=(f"Data version {i}",), name=f"p{i}.pdf")
            print(json.dumps(dict(paper_id=f"p{i}", pdf=f"p{i}.pdf", title=f"Volume {i}", split=split,
                                  url=f"https://example.org/{i}", license="CC BY 4.0")), file=stream)

    endpoint = _endpoint("Data version 0", "Data version 4", "Data version 1")
    monkeypatch.setattr(paper_recognition, "_local_vision", lambda *a: (endpoint, StrataVision(300)))
    monkeypatch.setattr(paper_discovery, "_layout", lambda *a: {1: dict(
        size=[1224, 1584], boxes=[dict(label="text", coordinate=[65, 69, 245, 107], score=.9),
                                 dict(label="display_formula", coordinate=[60, 240, 205, 285], score=.9)])})
    monkeypatch.setattr(records, "observed_grid", lambda image, grid: dict(status="matched", grid=grid))
    for _ in range(2):
        report = paper_recognition.scan_papers(manifest=manifest, destination=output, model="vision",
                                               training_only=training_only,
                                               local_url="http://localhost", layout_python=None, layout_model=None)
        assert report["total"]["pages"] == 2 and report["total"]["rechecked"] == 1
        assert report["total"]["deferred" if training_only else "unclear"] == 2
        assert report["release"]["counts"] == {"train": 1, "validation": 1}
    assert len(endpoint.calls) == 3
    assert "Data version 1" not in json.dumps(endpoint.calls[1])
    pair = json.loads((output / "release/validation.jsonl").read_bytes())
    assert pair["messages"][-1]["content"] == "Data version 1"
    (output / "inputs/p0-1.png").write_bytes(b"replaced")
    with pytest.raises(ValueError, match="page image changed"):
        paper_recognition.scan_papers(manifest=manifest, destination=output, model="vision",
                                      local_url="http://localhost", layout_python=None, layout_model=None)


@pytest.mark.parametrize("revision,status", [
    ("KEEP_ORIGINAL", "requires_correction"),
    (r"\[x=1\tag{2}\]", "unverified"),
    ("UNRESOLVED", "requires_correction"),
])
def test_program_cannot_prime_visual_reading_and_retention_cannot_clear_conflicts(inputs, revision, status):
    manifest, output = inputs
    def program(*args):
        return dict(text="program_only", marks={"number": "2"}, status="extracted")
    endpoint = _endpoint(r"\[x=1\]", revision)
    for _ in range(2):
        assert read_paper_images(endpoint, manifest, output, guided=True, read_program=program) == {status: 1}
    first, second = endpoint.calls
    assert "DO_NOT_SEND" not in json.dumps(endpoint.calls)
    assert "program_only" not in json.dumps(first) and "program_only" in json.dumps(second)
    assert first["messages"][-1]["content"][1] == second["messages"][-1]["content"][1]
    assert "x=1" in second["messages"][-1]["content"][0]["text"]
    folder = output / digest("a")
    reading = json.loads((folder / "reading.json").read_bytes())
    assert reading["draft"]["visual_draft"] == r"\[x=1\]"
    audit = output.parent / "assessment.json"
    audit.write_text(json.dumps([dict(run="run", id="a", sha256=reading["sha256"])]), encoding="utf8")
    [(row, _)] = assessed_readings(audit)
    assert row["transcript"] == (revision if status == "unverified" else row["visual_draft"])
    parent = folder / "01-teacher.json"
    parent.write_bytes(parent.read_bytes().replace(b"x=1", b"x=9"))
    with pytest.raises(ValueError, match="receipt"):
        list(assessed_readings(audit))


def test_unreadable_images_make_no_calls_and_missing_text_cannot_be_comparison(inputs):
    manifest, output = inputs
    endpoint = _endpoint(r"\[x=1\]")
    assert read_paper_images(endpoint, manifest, output, guided=True, max_pixels=256) == {"requires_better_image": 1}
    assert not endpoint.calls
    def empty(*args):
        return dict(text="", marks={}, status="no_text_layer")
    assert read_paper_images(endpoint, manifest, output.parent / "scan", guided=True,
                             read_program=empty) == {"requires_correction": 1}
    assert len(endpoint.calls) == 1


def test_approval_releases_reconciled_text_and_rejects_source_substitution(tmp_path):
    from hashlib import sha256

    manifest, readings = tmp_path / "regions.jsonl", tmp_path / "review"
    rows, approvals = [], []
    for label, split in (("a", "train"), ("b", "validation")):
        image = Image.new("RGB", (400, 128), "white")
        ImageDraw.Draw(image).text((50, 40), f"{label} = 1", fill="black", font=ImageFont.load_default(size=40))
        image.save(tmp_path / f"{label}.png")
        image.save(tmp_path / f"{label}.pdf", resolution=288)
        rows.append(dict(id=label, paper_id=label, page=1, bbox=[0, 0, 100, 32], split=split, kind="equation",
                         title=label, url="https://example.org/" + label, license="CC BY 4.0",
                         image=f"{label}.png", pdf=f"{label}.pdf", latex="unchecked"))
    manifest.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf8")
    def program(path, page, box, kind):
        return dict(status="extracted", text=path.stem, bbox=box, page=page,
                    pdf_sha256=sha256(path.read_bytes()).hexdigest(), marks={})
    endpoint = _endpoint(r"\[A\]", r"\[a=1\]", r"\[b=1\]", "KEEP_ORIGINAL")
    read_paper_images(endpoint, manifest, readings, guided=True, read_program=program)
    for row in rows:
        reading = json.loads((readings / digest(row["id"]) / "reading.json").read_bytes())
        approvals.append(dict(id=row["id"], run="review", sha256=reading["sha256"], outcome="success",
                              evidence="The glyph and the equality now match the crop."))
    path = tmp_path / "approved.json"
    path.write_text(json.dumps(approvals), encoding="utf8")
    build_visual_latex(manifest, tmp_path / "release", assessments=path)
    pair = json.loads((tmp_path / "release/train.jsonl").read_bytes())
    assert pair["messages"][-1]["content"] == r"\[a=1\]"
    (tmp_path / "a.png").write_bytes((tmp_path / "b.png").read_bytes())
    with pytest.raises(ValueError, match="changed since comparison"):
        build_visual_latex(manifest, tmp_path / "tampered", assessments=path)


def test_answer_contrast_requires_same_evidence_and_untouched_answer():
    def observation(answer, source, outcome):
        row = dict(qa_contract=dict(question="Which item?", learning_goal="knowledge_application",
                                    visible_context="", evidence_quotes=["item"]),
                   messages=[dict(role="user", content="Which item?"),
                             dict(role="assistant", content=answer, reasoning_content="original")],
                   native_generation={"content_sha256": dialogue_digest(["original", answer])},
                   answer=answer, reasoning=["original"], source_id="doc", source_context={"text": source})
        return row, dict(outcome=outcome, evidence="The first item is explicitly named in the text.", sha256=digest(row))
    bank = SimpleNamespace(learn_contrast=lambda _, episodes: episodes)
    good, bad = observation("one", "item one", "success"), observation("two", "item one", "failure")
    assert len(learn_answer_contrast(bank, [good, bad])) == 2
    with pytest.raises(ValueError, match="identical"):
        learn_answer_contrast(bank, [good, observation("two", "item two", "failure")])
    bad[0]["reasoning"].clear()
    with pytest.raises(ValueError, match="rationale"):
        learn_answer_contrast(bank, [good, bad])
