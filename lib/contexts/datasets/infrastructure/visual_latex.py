"""Stage and authenticate portable paper-region releases. No model imports."""
from collections import Counter
from contextlib import closing, ExitStack
from functools import lru_cache
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path, PureWindowsPath
import re
import sqlite3
from tempfile import TemporaryDirectory

from ..application.visual_latex import visual_latex_examples
from ..domain.visual_latex import RELEASE_FORMAT, SPLITS, checked_region, transcription_pair
from ..domain.visual_readability import visual_readability


def _local(root, name):
    path = PureWindowsPath(name)
    if path.anchor or ".." in path.parts or ":" in name:
        raise ValueError("Expected a relative source path")
    asset = (root / name).resolve(strict=True)
    if not asset.is_relative_to(root) or not asset.is_file():
        raise ValueError("Asset outside dataset directory")
    return asset


def _digest(path):
    digest = sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _line(record):
    return json.dumps(record, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n"


def _paper(path):
    import pypdfium2 as pdfium

    with closing(pdfium.PdfDocument(path)) as document:
        sizes = tuple(document.get_page_size(i) for i in range(len(document)))
    return _digest(path), sizes


def _source_evidence(manifest, db):
    """If the inspection includes source receipts, verify the exact inspected inputs."""
    root = manifest.parent
    if not (root / "verification.json").exists():
        return None
    receipt = json.loads(_local(root, "verification.json").read_bytes())
    hashes = receipt.get("source_hashes", {})
    db.execute("CREATE TABLE evidence (source TEXT, id TEXT, receipt TEXT, PRIMARY KEY(source, id))")
    for name, field in (("papers.jsonl", "paper_id"), ("images.jsonl", "id")):
        path = _local(root, name)
        digest = sha256()
        with path.open("rb") as stream:
            for line in stream:
                digest.update(line)
                try:
                    db.execute("INSERT INTO evidence VALUES (?,?,?)", (name, json.loads(line)[field], line))
                except (KeyError, sqlite3.IntegrityError) as exc:
                    raise ValueError(f"Missing or duplicate identity in {name}") from exc
        if digest.hexdigest() != hashes.get(name):
            raise ValueError(f"Inspection digest mismatch: {name}")

    def verify(region, pdf_hash, image_hash):
        def match(name, identity, fields, expected):
            row = db.execute("SELECT receipt FROM evidence WHERE source=? AND id=?", (name, identity)).fetchone()
            item = json.loads(row[0]) if row else {}
            if item.get("sha256") != expected or any(item.get(k) != region[k] for k in fields):
                raise ValueError(f"Source differs from {name}: {identity}")
            return item

        paper = match("papers.jsonl", region["paper_id"], ("pdf", "title", "url", "license", "split"), pdf_hash)
        crop = match("images.jsonl", region["id"], ("image", "page", "bbox"), image_hash)
        attribution = ("authors", "journal", "year", "attribution_url", "license_url", "changes")
        return {"attribution": {key: paper[key] for key in attribution if key in paper},
                "render": {key: crop[key] for key in ("renderer", "dpi") if key in crop}}

    return verify, hashes.get(manifest.name)


def _crop(raw, box, *, screen_source=False, text_only=False):
    from PIL import Image

    with Image.open(BytesIO(raw)) as source:
        suffix = {"PNG": "png", "JPEG": "jpg"}.get(source.format)
        if not suffix or getattr(source, "n_frames", 1) != 1:
            raise ValueError("Expected one PNG or JPEG crop")
        image = source.convert("RGB")
    width, height = image.size
    x0, y0, x1, y1 = box
    scale = max(width, height) / max(x1 - x0, y1 - y0)
    if abs(width - scale * (x1 - x0)) > 2 or abs(height - scale * (y1 - y0)) > 2:
        raise ValueError("Crop aspect ratio does not match bbox")
    if screen_source:
        quality = visual_readability(image, text_only=text_only)
        if quality["status"] != "clear":
            raise ValueError(f"Crop needs readability review: {', '.join(quality['issues'])}")
    pixels = sha256(str(image.size).encode())
    pixels.update(image.tobytes())
    return f"images/{sha256(raw).hexdigest()}.{suffix}", pixels.hexdigest()


class _ReleaseIndex:
    """Use a temporary on-disk index, including decoded pixels for re-encoded PNGs."""

    def __init__(self, connection):
        self.db = connection
        self.db.executescript("""
            CREATE TABLE papers (
                paper_id TEXT PRIMARY KEY, title TEXT UNIQUE, url TEXT UNIQUE, license TEXT,
                pdf_sha256 TEXT UNIQUE, split TEXT);
            CREATE TABLE regions (region_id TEXT PRIMARY KEY, pixels TEXT UNIQUE, location TEXT UNIQUE);
        """)
        self.counts = dict.fromkeys(SPLITS, 0)
        self.kinds = {split: Counter() for split in SPLITS}

    def add(self, region):
        split = region["split"]
        paper = (region["paper_id"], " ".join(region["title"].casefold().split()), region["url"],
                 region["license"], region["pdf_sha256"], split)
        self.db.execute("INSERT OR IGNORE INTO papers VALUES (?,?,?,?,?,?)", paper)
        if self.db.execute("SELECT * FROM papers WHERE paper_id=?", paper[:1]).fetchone() != paper:
            raise ValueError(f"Inconsistent paper identity or split: {paper[0]}")
        location = [paper[0], region["page"], *map(float, region["bbox"])]
        try:
            self.db.execute("INSERT INTO regions VALUES (?,?,?)",
                            (region["id"], region["pixels_sha256"], _line(location)))
        except sqlite3.IntegrityError as exc:
            raise ValueError(f"Duplicate region, image or ID: {region['id']}") from exc
        self.counts[split] += 1
        self.kinds[split][region["kind"]] += 1
        return self.counts[split]

    def manifest(self, root):
        if not all(self.counts.values()):
            raise ValueError("Both train and validation need verified regions from different papers")
        papers = dict(self.db.execute("SELECT split, count(*) FROM papers GROUP BY split"))
        files = ("train.jsonl", "validation.jsonl", "audit.jsonl")
        return {"format": RELEASE_FORMAT, "counts": self.counts, "papers": papers, "kinds": self.kinds,
                "sha256": {name: _digest(_local(root, name)) for name in files}}


def write_visual_latex_release(manifest, output, *, readings=None):
    manifest, output = Path(manifest).resolve(), Path(output)
    if output.exists():
        raise FileExistsError("Choose a new release directory")
    output.parent.mkdir(parents=True, exist_ok=True)
    read_paper = lru_cache(maxsize=8)(_paper)
    with TemporaryDirectory(dir=output.parent) as staging:
        root = Path(staging).resolve() / "release"
        (root / "images").mkdir(parents=True)

        approved = next(readings, None) if readings is not None else None

        def stage_crop(region):
            pdf_hash, pages = read_paper(_local(manifest.parent, region["pdf"]))
            page, box = region["page"], region["bbox"]
            if page > len(pages) or box[2] > pages[page - 1][0] or box[3] > pages[page - 1][1]:
                raise ValueError("Page or bbox outside the PDF")
            raw = _local(manifest.parent, region["image"]).read_bytes()
            original = sha256(raw).hexdigest()
            provenance = verify(region, pdf_hash, original) if verify else {}
            if approved is not None:
                if (approved["pdf_sha256"] != pdf_hash or approved["source_sha256"] != original
                        or any(approved[key] != region[key] for key in ("id", "paper_id", "page", "kind", "bbox"))):
                    raise ValueError("Inspected region or source changed since comparison")
                raw = approved["image"]
                provenance.update(approval=approved["approval"], source_sha256=original)
            prose = region["kind"] == "paragraph" and provenance.get("approval", {}).get("policy") == "paper-auto/1"
            image, pixels = _crop(raw, box, screen_source=True, text_only=prose)
            (root / image).write_bytes(raw)
            return {"image": image, "source_image": region["image"], "pdf_sha256": pdf_hash,
                    "pixels_sha256": pixels, **provenance}

        with ExitStack() as stack:
            source = stack.enter_context(manifest.open("rb"))
            db = stack.enter_context(closing(sqlite3.connect("")))
            index = _ReleaseIndex(db)
            verify, expected = _source_evidence(manifest, db) or (None, None)
            source_digest = sha256()

            def inspected_rows():
                nonlocal approved
                for line in source:
                    source_digest.update(line)
                    region = json.loads(line.decode("utf-8-sig"))
                    if readings is None:
                        yield region
                    elif approved is not None and approved["id"] == region["id"]:
                        yield dict(region, verified=True, latex=approved["latex"])
                        approved = next(readings, None)
                if approved is not None:
                    raise ValueError("List approved region IDs once, in source order")

            writers = {name: stack.enter_context((root / f"{name}.jsonl").open("x", encoding="utf-8", newline="\n"))
                       for name in (*SPLITS, "audit")}
            for entry, pair in visual_latex_examples(inspected_rows(), stage_crop):
                entry["line"] = index.add(entry)
                writers[entry["split"]].write(_line(pair))
                writers["audit"].write(_line(entry))
            if verify and source_digest.hexdigest() != expected:
                raise ValueError("Region manifest differs from the inspected version")
            for stream in writers.values():
                stream.flush()
            summary = index.manifest(root)
        (root / "manifest.json").write_text(_line(summary), encoding="utf-8")
        root.rename(output)
    return summary


def check_visual_latex_release(directory):
    """Reconstruct the exact model-visible pair from each receipt before authorizing training."""
    root = Path(directory).resolve()
    expected = json.loads(_local(root, "manifest.json").read_text(encoding="utf-8"))
    with ExitStack() as stack:
        db = stack.enter_context(closing(sqlite3.connect("")))
        index = _ReleaseIndex(db)
        readers = {name: stack.enter_context(_local(root, f"{name}.jsonl").open(encoding="utf-8"))
                   for name in (*SPLITS, "audit")}
        for line in readers["audit"]:
            entry = json.loads(line)
            region = checked_region(entry)
            if not re.fullmatch(r"[a-f0-9]{64}", str(entry.get("pdf_sha256", ""))):
                raise ValueError("Missing PDF digest")
            raw = _local(root, region["image"]).read_bytes()
            image, pixels = _crop(raw, region["bbox"])
            if region["image"] != image or pixels != entry.get("pixels_sha256"):
                raise ValueError("Image digest mismatch")
            if entry.get("line") != index.add(entry):
                raise ValueError("Audit line mismatch")
            row = readers[region["split"]].readline()
            if row != _line(transcription_pair(region, image)):
                raise ValueError("Training pair differs from inspected region")
        if any(readers[split].readline() for split in SPLITS):
            raise ValueError("Unaudited training pair")
        summary = index.manifest(root)
    if expected != summary:
        raise ValueError("Release manifest mismatch")
    return summary
