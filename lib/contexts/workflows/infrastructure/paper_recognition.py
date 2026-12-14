"""Append-only image-reading receipts. References never enter an inference request."""
from collections import Counter
from base64 import b64decode, b64encode
from hashlib import sha256
from functools import lru_cache
from io import BytesIO
import json
from math import sqrt

from filelock import FileLock

from lib.io_utils import atomic_json
from lib.contexts.datasets.contracts import restore_column_spec, visual_readability
from ..application.paper_recognition import image_identity, read_region
from ..domain.experience_evolution import digest
from ..domain.paper_evidence import source_blocker
from ..domain.tutor_material import unpack
from .tutor_dialogue_records import RecordedDialogue, _digest
from .tutor_images import freeze_image, local_file
from .strata_vision import observed_grid


def _regions(path):
    with path.open(encoding="utf-8-sig") as stream:
        for number, line in enumerate(stream, 1):
            row = json.loads(line)
            if not isinstance(row, dict) or not all(
                isinstance(row.get(key), str) and row[key].strip()
                for key in ("id", "image", "kind", "paper_id")
            ) or type(row.get("page")) is not int or row["page"] < 1:
                raise ValueError(f"Expected a named image, paper, positive page and kind at line {number}")
            yield row


def _examples(path, region, image):
    """One verified demonstration, always from another training paper."""
    for row in _regions(path):
        if (row.get("split") == "train" and row.get("verified") is True and row["kind"] == region["kind"]
                and row["paper_id"] != region["paper_id"] and isinstance(row.get("latex"), str) and row["latex"].strip()):
            other = freeze_image(path.parent, row["image"])
            if image_identity(other) != image_identity(image):
                return [(other, row["latex"])]
    return []


def _page_preview(image, max_pixels, reader):
    from PIL import Image

    with Image.open(BytesIO(b64decode(image.split(",", 1)[1]))) as original:
        page = _fit_image(original, max_pixels)
        return page.size, visual_readability(page), reader.preview(page) if reader else None


def _fit_image(source, max_pixels):
    from PIL import Image

    scale = min(1, sqrt(max_pixels / (source.width * source.height)))
    if scale == 1:
        return source
    size = tuple(max(1, int(d * scale)) for d in source.size)
    return source.resize(size, Image.Resampling.LANCZOS)


def prepare_crop(image, program, max_pixels, rerender=None, *, reader=None, page=False, text_only=False,
                 page_preview=_page_preview):
    """Measure the actual encoded crop, retry from a PDF only, never upscale a bitmap."""
    from PIL import Image

    def measure(source, *, full_page=False):
        if full_page:
            size, cached, preview = page_preview(image, max_pixels, reader)
            score = dict(cached, issues=list(cached["issues"]))
            width, height = program["page_size"]
            x0, y0, x1, y1 = program["bbox"]
            bounds = (x0 / width, y0 / height, x1 / width, y1 / height)
        else:
            source = _fit_image(source, max_pixels)
            size = source.size
            score = visual_readability(source, text_only=text_only)
        visible = size
        if reader:
            visual = (reader.measure_preview(*preview, page_box=bounds, text_only=text_only)
                      if full_page else reader.inspect(source, text_only=text_only))
            score["strata"] = visual
            visible = tuple(min(a, b) for a, b in zip(size, visual["content"]))
            if visual["status"] != "clear":
                score["status"] = "review"
                score["issues"].extend("strata_" + issue for issue in visual["issues"])
        if program and "small_type_pt" in program:
            x0, y0, x1, y1 = program["bbox"]
            pdf_size = program["page_size"] if full_page else (x1-x0, y1-y0)
            small_type = program["small_type_pt"] * min(a / b for a, b in zip(visible, pdf_size))
            score["small_type_px"] = round(small_type, 2)
            if small_type < 10:
                score["status"] = "review"
                score["issues"].append("small_pdf_type")
        return source, score

    if type(max_pixels) is not int or max_pixels < 1:
        raise ValueError("Expected a positive input pixel budget")
    if page and (not program or not rerender or "page_size" not in program):
        raise ValueError("A full-page input requires a PDF, region coordinates and local rendering")
    with Image.open(BytesIO(b64decode(image.split(",", 1)[1]))) as original:
        crop, score = measure(original, full_page=page)
        audit = dict(source_sha256=image_identity(image), source_size=list(original.size),
                     max_pixels=max_pixels, initial=score, rerendered=False)
        if page or (score["status"] != "clear" and rerender and program and program["status"] == "extracted"):
            if program["status"] == "unsupported_coordinate_space":
                raise ValueError("Cannot locate the requested crop on this PDF page")
            audit["reason"] = "low_readability" if score["status"] != "clear" else "isolate_region"
            crop, score = measure(rerender())
            audit["rerendered"] = True
        if crop is not original:
            stream = BytesIO()
            crop.save(stream, format="PNG")
            image = "data:image/png;base64," + b64encode(stream.getvalue()).decode("ascii")
        return image, dict(audit, prepared_size=list(crop.size), final=score)


def read_paper_images(endpoint, manifest, destination, *, guided, selected=None, examples=None, memory=None,
                      read_program=None, render_program=None, max_pixels=2_097_152, reader=None,
                      automatic=False, progress=None, training_only=False):
    if training_only and (not automatic or not read_program):
        raise ValueError("Training selection requires an automatic scan with PDF evidence")
    if not guided and (examples or memory or read_program):
        raise ValueError("A direct reading cannot use demonstrations or learned advice")
    destination.mkdir(parents=True, exist_ok=True)
    counts = Counter()
    seen = set()
    # Both caches live only for this scan. Each region still has its own measured ink.
    freeze = lru_cache(maxsize=1)(freeze_image) if automatic else freeze_image
    preview = lru_cache(maxsize=1)(_page_preview)
    for row in _regions(manifest):
        key = row["id"]
        if selected and key not in selected:
            continue
        if key in seen:
            raise ValueError("Duplicate crop ID")
        seen.add(key)
        if read_program and (not row.get("pdf") or not row.get("bbox")):
            raise ValueError("Provide pdf and bbox for comparison or select --vision-only")
        pdf = local_file(manifest.parent, row["pdf"]) if read_program else None
        program = read_program(pdf, row["page"], row["bbox"], row["kind"]) if read_program else None
        render = (lambda: render_program(pdf, program, max_pixels)) if program and render_program else None
        scope = row.get("image_scope", "region")
        if scope not in ("page", "region"):
            raise ValueError("Expected page or region for image_scope")
        directory = destination / digest(key)
        directory.mkdir(exist_ok=True)
        with FileLock(str(directory / "reading.lock")):
            output = directory / "reading.json"
            saved = json.loads(output.read_bytes()) if output.is_file() else None
            if training_only:
                problem = source_blocker(row["kind"], program)
                if problem:
                    draft = {k: row[k] for k in ("id", "kind", "paper_id", "page")}
                    draft.update(status="deferred", inspection="paper-auto/1", program=program,
                                 issues=[problem["reason"]], transcript=None)
                    summary = dict(draft=draft, sha256=digest(draft), model=endpoint.model,
                                   receipt_sha256=[], calls=0, usage={}, seconds=0)
                    if saved is not None and saved != summary:
                        raise ValueError("Changed deferred region. Use a new output directory")
                    if saved is None:
                        atomic_json(output, summary)
                    counts["deferred"] += 1
                    if progress:
                        progress(row, summary, dict(counts))
                    continue
            image = freeze(manifest.parent, row["image"])
            if saved and saved["draft"].get("program") is not None and "page_size" not in saved["draft"]["program"]:
                # A frozen, pre-profile reading cannot acquire a different input on replay.
                if scope != "region" or not read_program:
                    raise ValueError("Reading changed. Use a new output directory")
                program.pop("page_size", None)
            use_reader = reader
            if saved and "readability" not in saved["draft"]:
                raise ValueError("Different scan mode. Use a new output directory")
            if saved:
                frozen = saved["draft"]["readability"]["initial"].get("strata")
                if frozen is None:
                    use_reader = None
                elif (not reader or (reader.min_tokens, reader.max_tokens) != (frozen["min_tokens"], frozen["max_tokens"])):
                    raise ValueError("The Strata image profile changed. Use a new output directory")
            image, quality = prepare_crop(image, program, max_pixels, render, reader=use_reader,
                                          page=scope == "page", text_only=automatic and row["kind"] == "paragraph",
                                          page_preview=preview)
            receipts = []

            def submit(messages, image, *, recheck=False):
                folder = directory / "recheck" if recheck else directory
                receipts.append(folder / "01-teacher.json")
                simple = automatic and row["kind"] == "paragraph"
                dialogue = RecordedDialogue(folder, endpoint, image=image, task={"teacher_thinking": guided and not simple})
                return dialogue.submit(1, "teacher", messages, [])

            if quality["final"]["status"] != "clear":
                draft = {k: row[k] for k in ("id", "kind", "paper_id", "page")}
                draft.update(status="requires_better_image", issues=quality["final"]["issues"],
                             image_sha256=image_identity(image), program=program, transcript=None)
            else:
                draft = read_region(row, image, submit=submit, guided=guided, program=program, automatic=automatic,
                                    examples=_examples(examples, row, image) if examples else (), memory=memory)
                if use_reader:
                    quality["encoder"] = (saved["draft"]["readability"]["encoder"] if saved and saved["calls"]
                                          else observed_grid(draft["image_sha256"], quality["final"]["strata"]["grid"]))
                    if quality["encoder"]["status"] in ("invalid", "mismatch"):
                        draft["issues"].append("strata_grid_mismatch")
                        draft["status"] = "requires_correction"
            if automatic:
                draft["inspection"] = "paper-auto/1"
            draft["readability"] = quality
            calls = [json.loads(file.read_bytes()) for file in receipts]
            tokens = Counter()
            for call in calls:
                tokens.update({k: v for k, v in (call["response"].get("usage") or {}).items() if type(v) is int})
            summary = {"draft": draft, "sha256": digest(draft), "model": endpoint.model,
                       "receipt_sha256": [_digest(call) for call in calls],
                       "calls": len(calls), "usage": dict(tokens), "seconds": sum(c["elapsed_seconds"] for c in calls)}
            if saved:
                if saved != summary:
                    raise ValueError("Reading changed. Use a new output directory")
            else:
                atomic_json(output, summary)
            counts[draft["status"]] += 1
            if progress:
                progress(row, summary, dict(counts))
    if not seen or selected and seen != set(selected):
        raise ValueError("Missing requested paper regions")
    return dict(counts)


def assessed_readings(path, *, with_image=False):
    """Check the decision's digest against the original response, not a pasted candidate."""
    for decision in json.loads(path.read_bytes()):
        location = f'{decision["run"]}/{digest(decision["id"])}/reading.json'
        file = local_file(path.parent, location)
        summary = json.loads(file.read_bytes())
        row = summary["draft"]
        folders = [file.parent]
        if row.get("decision") in ("retained", "revised", "unresolved"):
            folders.append(file.parent / "recheck")
        if (summary["sha256"] != digest(row) or row["id"] != decision["id"]
                or len(folders) != summary["calls"] or len(summary["receipt_sha256"]) != len(folders)):
            raise ValueError("Expected an unchanged, completed reading")
        outputs = []
        for folder, expected in zip(folders, summary["receipt_sha256"]):
            receipt = json.loads((folder / "01-teacher.json").read_bytes())
            response = receipt["response"]
            request = receipt["request"]
            _, image = unpack(request["messages"][-1]["content"])
            if (_digest(receipt) != expected or receipt["status"] != "complete"
                    or receipt["response_digest"] != _digest(response)
                    or not request["model"] == response["model"] == summary["model"]
                    or len(response["choices"]) != 1 or response["choices"][0]["finish_reason"] != "stop"
                    or not image or image_identity(image) != row["image_sha256"]):
                raise ValueError("Reading receipt is incomplete or changed")
            outputs.append(response["choices"][0]["message"]["content"])
        expected = outputs[-1].strip() if row.get("decision") == "revised" else outputs[0]
        if "format_repair" in row:
            if (row["kind"] != "table" or row["format_repair"] != "flat-tabular/1"
                    or row["model_transcript"] != expected):
                raise ValueError("Unexpected table repair")
            expected = restore_column_spec(outputs[0], expected)
        if (outputs[0] != row.get("visual_draft", row["transcript"]) or row["transcript"] != expected
                or row.get("decision") == "retained" and outputs[-1].strip() not in ("KEEP_ORIGINAL", outputs[0].strip())):
            raise ValueError("Transcript does not match the recorded inference")
        if with_image:
            yield row, decision, b64decode(image.split(",", 1)[1], validate=True)
        else:
            yield row, decision


def assessed_answers(path):
    """Bind each explicit answer-only decision to an unmodified native candidate file."""
    for decision in json.loads(path.read_bytes()):
        raw = local_file(path.parent, decision["file"]).read_bytes()
        if sha256(raw).hexdigest() != decision["sha256"]:
            raise ValueError("The answer file changed after inspection")
        yield json.loads(raw), decision
