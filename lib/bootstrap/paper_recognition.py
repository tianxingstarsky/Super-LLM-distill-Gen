"""Bind academic image recognition to the same local slot and private memory as tutoring."""
from pathlib import Path
from urllib.parse import urlsplit
from lib.contexts.documents.infrastructure.paper_reading import read_paper_region, render_paper_region

from lib.contexts.workflows.application.paper_recognition import learn_transcription
from lib.contexts.workflows.application.answer_contrast import learn_answer_contrast
from lib.contexts.workflows.infrastructure.paper_recognition import assessed_answers, assessed_readings, read_paper_images
from lib.contexts.workflows.infrastructure.strata_vision import local_reader
from lib.contexts.workflows.infrastructure.tutor_endpoint import TutorEndpoint
from .google_reasoning_bank import google_reasoning_bank_application
from .guided_answers import _native_slot_pool
from .guided_teacher_feedback import local_teacher_induction


def _transcription_memory(library, identifier):
    edition = google_reasoning_bank_application(root=library).experience.get_version(identifier)
    sources = [e.get("transcription_source") for e in edition["episodes"]]
    if (edition.get("mode") != "contrast" or edition["scope"] != "answer" or not sources
            or not all(sources)):
        raise ValueError("Select an academic transcription contrast")
    return {"id": edition["id"], "text": edition["text"],
            "papers": {s["paper_id"] for s in sources}, "images": {s["image_sha256"] for s in sources},
            "kinds": {s["kind"] for s in sources}}


def _local_vision(local_url, model, destination, max_tokens, strata_vision_tokens):
    url = urlsplit(local_url)
    if (url.hostname not in ("localhost", "127.0.0.1", "::1") or url.scheme not in ("http", "https")
            or url.username or url.password or url.query or url.fragment):
        raise ValueError("Expected a local vision server")
    root = local_url.rstrip("/").removesuffix("/v1")
    endpoint = TutorEndpoint(root, model, None, 32768, local=True, context=90000,
                             pool=_native_slot_pool(Path.cwd(), root, slots=1))
    endpoint.validate()
    modalities = (endpoint.served_metadata.get("architecture") or {}).get("input_modalities")
    if modalities is not None and "image" not in modalities:
        raise ValueError("Server does not advertise image input for this model")
    endpoint.configure_output(destination, max_tokens)
    return endpoint, local_reader(url.port or (443 if url.scheme == "https" else 80), model, strata_vision_tokens)


def transcribe_regions(*, manifest, destination, local_url, model, direct, selected, examples,
                       memory_id, library, max_tokens, vision_only, max_pixels, strata_vision_tokens=None):
    memory = _transcription_memory(library, memory_id) if memory_id else None
    endpoint, reader = _local_vision(local_url, model, destination, max_tokens, strata_vision_tokens)
    return read_paper_images(endpoint, manifest, destination, guided=not direct, selected=selected,
                             examples=examples, memory=memory, read_program=None if vision_only or direct else read_paper_region,
                             render_program=render_paper_region, max_pixels=max_pixels, reader=reader)


def scan_papers(*, manifest, destination, local_url, model, layout_python, layout_model,
                max_tokens=None, strata_vision_tokens=None, training_only=False):
    """Discover every page and deliver only independently supported transcriptions."""
    from functools import partial
    from filelock import FileLock

    from lib.contexts.datasets.infrastructure.visual_latex import check_visual_latex_release
    from lib.contexts.documents.infrastructure.paper_discovery import discover_paper
    from lib.contexts.documents.infrastructure.paper_reading import page_reader, paper_text_pages
    from lib.contexts.workflows.infrastructure.paper_batch import (
        collect_paper_decisions, prepare_papers, text_evidence_reader, verify_release_sources,
    )
    from lib.io_utils import atomic_json
    from .visual_latex import build_visual_latex

    destination.mkdir(parents=True, exist_ok=True)
    with FileLock(destination / "scan.lock", timeout=0):
        readings = destination / "readings"
        endpoint, reader = _local_vision(local_url, model, readings, max_tokens, strata_vision_tokens)
        if reader is None:
            raise ValueError("Confirm the local Qwen4 reader or specify its --strata-vision-tokens")
        discover = partial(discover_paper, layout_python=layout_python, model_directory=layout_model)
        regions = prepare_papers(manifest, destination, discover)

        def progress(row, summary, counts):
            atomic_json(destination / "progress.json", dict(
                id=row["id"], page=row["page"], paper_id=row["paper_id"], processed=sum(counts.values()),
                last_decision=summary["draft"].get("decision"), last_status=summary["draft"]["status"]))

        if regions.stat().st_size:
            with page_reader() as read:
                read_paper_images(endpoint, regions, readings, guided=True, automatic=True, reader=reader,
                                  read_program=text_evidence_reader(read, paper_text_pages),
                                  render_program=render_paper_region, progress=progress, training_only=training_only)
        report = collect_paper_decisions(destination)
        report["release"] = None
        output = destination / "release"
        if output.exists() or all(report["eligible"].get(split) for split in ("train", "validation")):
            if not output.exists():
                build_visual_latex(regions, output, assessments=destination / "approved.json")
            report["release"] = check_visual_latex_release(output)
            verify_release_sources(destination)
        atomic_json(destination / "summary.json", report)
        return report


def learn_readings(*, assessments, library, local_url, model, answers=False):
    bank = local_teacher_induction(library, Path.cwd(), model, local_url=local_url, context_tokens=262144,
                                   max_tokens=131072, chat_effort="xhigh")
    proposal = (learn_answer_contrast(bank, assessed_answers(assessments)) if answers
                else learn_transcription(bank, assessed_readings(assessments)))
    return {key: proposal[key] for key in ("id", "status", "text", "source_sha256") if key in proposal}
