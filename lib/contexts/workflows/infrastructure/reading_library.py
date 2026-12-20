"""Freeze optional reading attachments and resolve only the candidate's source."""
from hashlib import sha256
import os
from pathlib import Path
import re

from lib.infrastructure.source_snapshot import snapshot_source
from lib.infrastructure.workflow_source_context import load_context_pack


def _investigation(recipe):
    goal = (recipe.get("production_lead") or {}).get("goal") or {}
    editor = (goal.get("reading_composition") or {}).get("reference_editor") or {}
    return editor.get("investigation") or {}


def freeze_reading_library(recipe, path):
    """Snapshot configured attachments once, before the recipe itself is hashed."""
    policy = _investigation(recipe)
    if policy.get("version") != 1 or "library" in policy:
        return
    location = os.environ.get("DATAFORGE_READING_LIBRARY", "").strip()
    if not location:
        return
    directory = Path(location)
    if not directory.is_dir():
        raise ValueError("reading_library_directory_invalid")
    library = {}
    destination = Path(path) / "reading-library"
    for source_id in dict.fromkeys(source["sha256"] for source in recipe["sources"]):
        if not re.fullmatch(r"[0-9a-f]{64}", source_id):
            raise ValueError("reading_library_source_invalid")
        attachment = directory / f"{source_id}.txt"
        if attachment.is_symlink():
            raise ValueError("reading_library_attachment_invalid")
        if not attachment.is_file():
            continue
        destination.mkdir(exist_ok=True)
        snapshot = destination / f"{source_id}.copy"
        identity = snapshot_source(attachment, snapshot, 50 * 1024 * 1024)["sha256"]
        if identity in library.values():
            snapshot.unlink()
        else:
            snapshot.replace(destination / f"{identity}.txt")
        library[source_id] = identity
    policy["library"] = library


def _read_snapshot(path, identity):
    if path.parent.is_symlink() or path.is_symlink() or not path.is_file():
        raise ValueError("source_snapshot_changed")
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != identity:
        raise ValueError("source_snapshot_changed")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("gb18030")


def reading_source_text(runtime, row, excerpt) -> str:
    """A bound attachment takes precedence. A damaged snapshot never falls back."""
    policy = _investigation(runtime.recipe)
    source_id = row.get("source_id")
    if policy.get("version") != 1 or not source_id:
        return excerpt
    source = next((s for s in runtime.recipe.get("sources", ())
                   if isinstance(s, dict) and s.get("sha256") == source_id), None)
    if source is None:
        return excerpt
    library = policy.get("library", {})
    if source_id in library:
        identity = library[source_id]
        if not isinstance(identity, str) or not re.fullmatch(r"[0-9a-f]{64}", identity):
            raise ValueError("reading_library_digest_invalid")
        return _read_snapshot(runtime.path / "reading-library" / f"{identity}.txt", identity)
    filename = source["file"]
    if Path(filename).suffix.lower() in {".txt", ".md"}:
        if Path(filename).name != filename:
            raise ValueError("source_snapshot_changed")
        return _read_snapshot(runtime.path / "inputs" / filename, source_id)
    context = row.get("source_context") or {}
    reference = context.get("source_context_pack") or row.get("source_context_pack")
    if reference is None:
        return excerpt
    pack = load_context_pack(runtime.path, reference)
    materials = (m for m in pack["materials"] if m.get("source_id") == source_id)
    if source.get("kind") == "document_collection":
        # A JSON/JSONL upload can contain several independent documents.
        location = context.get("source_location") or row.get("source_location") or {}
        record = location.get("record")
        if record is None:
            return excerpt
        materials = (m for m in materials if (m.get("source_location") or {}).get("record") == record)
    return "\n\n".join(m["text"] for m in materials) or excerpt
