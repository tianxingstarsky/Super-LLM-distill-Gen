"""Prepare full PDF editions and account for every detected region, including abstentions."""
from collections import Counter, defaultdict
from contextlib import contextmanager
from hashlib import sha256
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from lib.io_utils import atomic_json
from ..domain.experience_evolution import digest
from ..domain.paper_evidence import assess_transcription, relevant_words, source_blocker, unbroken_words
from .paper_recognition import _regions
from .tutor_images import local_file


def _rows(file):
    with file.open(encoding="utf-8-sig") as stream:
        for line in stream:
            yield json.loads(line)


def _write(stream, row):
    stream.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n")


def _hash(file):
    with file.open("rb") as stream:
        return sha256(stream.read()).hexdigest()


@contextmanager
def _stage_jsonl(file):
    with TemporaryDirectory(dir=file.parent) as staging:
        temp = Path(staging) / file.name
        with temp.open("w", encoding="utf-8", newline="\n") as stream:
            yield stream
        if not file.exists() or _hash(file) != _hash(temp):
            temp.replace(file)


def _sources(manifest):
    ids, documents = set(), set()
    for record in _rows(manifest):
        key = record["paper_id"]
        if (not isinstance(key, str) or not re.fullmatch(r"[\w-]{1,96}", key)
                or key.casefold() in ids or Path(key).is_reserved()):
            raise ValueError("Choose a unique paper_id of letters, digits, underscores or dashes")
        source = local_file(manifest.parent, record["pdf"])
        fingerprint = _hash(source)
        if (fingerprint in documents or record.get("sha256", fingerprint) != fingerprint
                or source.suffix.lower() != ".pdf"):
            raise ValueError(f"Duplicate, non-PDF or changed source for {key}")
        if record.get("split") not in ("train", "validation"):
            raise ValueError("Assign each entire paper to train or validation")
        for field in ("title", "url", "license"):
            if not isinstance(record.get(field), str) or not record[field].strip():
                raise ValueError(f"Missing paper metadata: {field}")
        ids.add(key.casefold())
        documents.add(fingerprint)
        yield source, dict(record, pdf=key + ".pdf", sha256=fingerprint)
    if not ids:
        raise ValueError("No papers to inspect")


def prepare_papers(manifest, root, discover):
    """Publish one immutable set of page images, layouts and source hashes."""
    output = root / "inputs"
    sources = list(_sources(manifest))
    if output.exists():
        if list(_rows(output / "papers.jsonl")) != [paper for _, paper in sources]:
            raise ValueError("Paper selection or metadata changed. Use a fresh directory")
        frozen = json.loads((output / "verification.json").read_bytes())
        for name in ("papers.jsonl", "images.jsonl", "regions.jsonl", "layout.jsonl"):
            if _hash(output / name) != frozen["source_hashes"][name]:
                raise ValueError(f"Changed full-paper inventory: {name}")
        for _, paper in sources:
            if _hash(output / paper["pdf"]) != paper["sha256"]:
                raise ValueError("A staged paper changed")
        for name, fingerprint in frozen["pages"].items():
            if _hash(local_file(output, name)) != fingerprint:
                raise ValueError("A staged page image changed")
        return output / "regions.jsonl"

    with TemporaryDirectory(dir=root) as staging:
        stage = Path(staging) / "inputs"
        stage.mkdir()
        hashes = {}
        with (stage / "layout.jsonl").open("w", encoding="utf8") as layouts, \
                (stage / "papers.jsonl").open("w", encoding="utf8") as papers, \
                (stage / "images.jsonl").open("w", encoding="utf8") as images, \
                (stage / "regions.jsonl").open("w", encoding="utf8") as regions:
            for source, paper in sources:
                key = paper["paper_id"]
                pdf = stage / paper["pdf"]
                pdf.write_bytes(source.read_bytes())
                if _hash(pdf) != paper["sha256"]:
                    raise ValueError("Source PDF changed during discovery")
                _write(papers, paper)
                for page in discover(pdf, page_directory=stage):
                    number = page["page"]
                    image = f"{key}-{number}.png"
                    _write(layouts, dict(page, paper_id=key))
                    if (stage / image).is_file():
                        hashes[image] = _hash(stage / image)
                    for serial, box in enumerate(page["regions"], 1):
                        if box["kind"] not in ("equation", "table", "paragraph"):
                            continue
                        identity = dict(id=f"{key}-{number:03}-{serial:03}", page=number,
                                        image=image, bbox=box["bbox"])
                        _write(images, dict(identity, sha256=hashes[image], renderer="PDFium", dpi=144))
                        _write(regions, dict(paper, **identity, image_scope="page", kind=box["kind"],
                                             label=box["label"]))
        atomic_json(stage / "verification.json", dict(
            source_hashes={f.name: _hash(f) for f in stage.glob("*.jsonl")}, pages=hashes))
        stage.rename(output)
    return output / "regions.jsonl"


def text_evidence_reader(read_region, text_pages):
    """Keep spelling witnesses local to one paper. Never send them in the first read."""
    current, words = None, None

    def read(pdf, page, bbox, kind):
        nonlocal current, words
        reading = read_region(pdf, page, bbox, kind, text_evidence=True)
        if "spaced_text" in reading:
            if current != pdf:
                words = unbroken_words(text_pages(pdf))
                current = pdf
            reading["word_forms"] = relevant_words(reading["spaced_text"], words)
        return reading
    return read


def verify_release_sources(root):
    """A valid earlier release can have the same split counts but different readings."""
    approved = (row for row in _rows(root / "decisions.jsonl") if row["eligible"])
    exported = _rows(root / "release" / "audit.jsonl")
    for decision, entry in zip(approved, exported, strict=True):
        proof = entry.get("approval", {})
        if (proof.get("policy") != "paper-auto/1" or proof.get("reading_sha256") != decision["sha256"]
                or any(entry[key] != decision[key] for key in ("id", "paper_id", "page", "split", "kind"))):
            raise ValueError("The saved release no longer matches these assessments")


def collect_paper_decisions(root):
    """Separate coverage, model activity, selection and actual release counts."""
    inputs = root / "inputs"
    per_paper = defaultdict(Counter)
    reasons, accepted, usage = Counter(), Counter(), Counter()
    seconds = 0.0
    seen_text, seen_image = set(), set()
    for page in _rows(inputs / "layout.jsonl"):
        stats = per_paper[page["paper_id"]]
        stats["pages"] += 1
        for box in page["regions"]:
            stats["detected"] += 1
            if box["kind"] in ("figure", "other"):
                stats["excluded"] += 1
    with _stage_jsonl(root / "decisions.jsonl") as decisions:
        for region in _regions(inputs / "regions.jsonl"):
            key = region["id"]
            stats = per_paper[region["paper_id"]]
            stats["selected"] += 1
            receipt = root / "readings" / digest(key) / "reading.json"
            summary = json.loads(receipt.read_bytes())
            draft = summary["draft"]
            if (summary["sha256"] != digest(draft) or draft.get("inspection") != "paper-auto/1"
                    or any(draft[k] != region[k] for k in ("id", "paper_id", "page", "kind"))
                    or draft["program"]["bbox"] != region["bbox"]
                    or draft["program"]["pdf_sha256"] != region["sha256"]):
                raise ValueError(f"Changed or foreign reading: {key}")
            if draft["status"] == "deferred":
                assessment = source_blocker(draft["kind"], draft["program"])
                if not assessment or summary["calls"]:
                    raise ValueError("Cannot justify deferring this source")
                stats["deferred"] += 1
            else:
                quality = draft["readability"]
                stats["below_threshold"] += quality["initial"]["status"] != "clear"
                stats["rerendered"] += quality["rerendered"]
                stats["unclear"] += quality["final"]["status"] != "clear"
                stats["read"] += summary["calls"] > 0
                stats["grid_matched"] += quality.get("encoder", {}).get("status") == "matched"
                stats["rechecked"] += summary["calls"] == 2
                assessment = assess_transcription(draft)
            stats["calls"] += summary["calls"]
            seconds += summary["seconds"]
            usage.update(summary["usage"])
            if assessment["eligible"]:
                image = draft["image_sha256"]
                text = digest(" ".join(draft["transcript"].split()))
                if image in seen_image or text in seen_text:
                    assessment = dict(eligible=False, reason="duplicate", evidence="已有完全相同的图像或转录。")
                else:
                    seen_text.add(text)
                    seen_image.add(image)
                    stats["eligible"] += 1
                    accepted[region["split"]] += 1
            reasons[assessment["reason"]] += 1
            _write(decisions, dict(**assessment, id=key, paper_id=region["paper_id"], page=region["page"],
                                   label=region["label"], kind=region["kind"], split=region["split"],
                                   status=draft["status"], sha256=summary["sha256"],
                                   calls=summary["calls"], seconds=summary["seconds"]))
    total = Counter()
    for counts in per_paper.values():
        total.update(counts)
    if total["detected"] != total["selected"] + total["excluded"]:
        raise ValueError("Incomplete paper region manifest")
    approvals = root / "approved.json"
    with _stage_jsonl(approvals) as stream:
        stream.write("[")
        sep = ""
        for row in _rows(root / "decisions.jsonl"):
            if row["eligible"]:
                stream.write(sep)
                _write(stream, dict(run="readings", id=row["id"], outcome="success", policy="paper-auto/1",
                                    evidence=row["evidence"], sha256=row["sha256"]))
                sep = ","
        stream.write("]")
    return dict(papers=dict(per_paper), total=total, reasons=reasons, eligible=accepted,
                usage=usage, model_seconds=round(seconds, 3))
