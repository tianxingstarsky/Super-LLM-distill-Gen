"""The comparison sees both drafts and the image, never a target transcript."""
import json
from types import SimpleNamespace

from PIL import Image, ImageDraw, ImageFont
import pytest

from lib.bootstrap.visual_latex import build_visual_latex
from lib.contexts.workflows.application.answer_contrast import learn_answer_contrast
from lib.contexts.workflows.domain.dialogue import dialogue_digest
from lib.contexts.workflows.domain.experience_evolution import digest
from lib.contexts.workflows.infrastructure.paper_recognition import assessed_readings, read_paper_images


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
