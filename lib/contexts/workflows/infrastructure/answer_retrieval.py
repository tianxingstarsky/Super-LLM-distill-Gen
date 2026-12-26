"""Bounded question-time lookup within one frozen workflow document."""
from contextlib import closing
from functools import lru_cache
from hashlib import sha256
import json
import logging
from pathlib import Path
import re
import sqlite3

from lib.infrastructure.workflow_source_context import _terms, load_context_pack
from .generation_source_search import search_generation_sources
from .reading_library import _investigation, _read_snapshot


_LOG = logging.getLogger(__name__)
_MAX_HITS = 3


def _search_text(text):
    # The FTS tokenizer retains decimal dots. Mask only trailing punctuation
    # with equal-length spaces so every offset still addresses the raw text.
    return re.sub(r"\.(?!\w)", " ", text)


@lru_cache(maxsize=2)
def _snapshot(path, identity, stamp):
    # A second question reuses the verified bytes and the passage FTS cache.
    # A replaced snapshot must pass the original digest check again.
    text = _read_snapshot(path, identity)
    return text, _search_text(text)


def _indexed_materials(path, index, source_id, record, question):
    """Use the ingest index for ranking only. Read quotations from verified packs."""
    expression = " OR ".join(_terms(question, limit=64))
    if not expression:
        return
    # Drive the join from the matching FTS rowids, even for large documents.
    sql = """
        SELECT units.unit_id, assignments.reference FROM search
        CROSS JOIN units ON units.seq=search.rowid
        JOIN assignments ON assignments.unit_id=units.unit_id
        WHERE search MATCH ? AND units.source=?
          AND (? IS NULL OR json_extract(units.material, '$.source_location.record') = ?)
        ORDER BY bm25(search), units.seq LIMIT 8
    """
    with closing(sqlite3.connect(index.absolute().as_uri() + "?mode=ro", uri=True)) as db:
        rows = db.execute(sql, (expression, source_id, record, record)).fetchall()
    packs = {}
    for unit_id, reference in rows:
        if reference not in packs:
            pack = load_context_pack(path, json.loads(reference))
            packs[reference] = {m["unit_id"]: m for m in pack["materials"]}
        material = packs[reference].get(unit_id)
        if not material or material["source_id"] != source_id or (
                record is not None and material["source_location"].get("record") != record):
            raise ValueError("source_context_pack_changed")
        yield material


def _passages(runtime, unit, question):
    source_id = unit["source_id"]
    source = next((s for s in runtime.recipe.get("sources", ()) if s["sha256"] == source_id), {})
    location = unit.get("source_location") or {}
    filename = source.get("file", "")
    suffix = Path(filename or location.get("file", "")).suffix.lower()
    collection = source.get("kind") == "document_collection" or suffix in {".json", ".jsonl"}
    record = location.get("record") if collection else None
    if collection and record is None:
        return []
    index = runtime.path / "source-context" / "index.sqlite3"
    reference = unit.get("source_context_pack")
    policy = _investigation(runtime.recipe)
    attachment = policy.get("library", {}).get(source_id) if policy.get("version") == 1 else None
    # A collection-level attachment has no trustworthy record boundaries.
    if attachment and source and not collection:
        if not re.fullmatch(r"[0-9a-f]{64}", attachment):
            raise ValueError("reading_library_digest_invalid")
        snapshot = runtime.path / "reading-library" / f"{attachment}.txt"
        identity = attachment
    elif index.is_file() and not index.is_symlink() and not index.parent.is_symlink():
        return _indexed_materials(runtime.path, index, source_id, record, question)
    elif reference:
        pack = load_context_pack(runtime.path, reference)
        return (m for m in pack["materials"] if m["source_id"] == source_id
                and (record is None or m["source_location"].get("record") == record))
    elif (not collection and suffix in {".txt", ".md"} and filename and Path(filename).name == filename
            and not runtime.recipe.get("source_cleaning")):
        snapshot = runtime.path / "inputs" / filename
        identity = source_id
    else:
        return []
    if snapshot.is_symlink() or snapshot.parent.is_symlink() or not snapshot.is_file():
        raise ValueError("source_snapshot_changed")
    info = snapshot.stat()
    text, searchable = _snapshot(snapshot, identity, (info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns))
    return [{"text": text, "searchable": searchable, "snapshot_sha256": identity,
             "source_location": {"file": snapshot.name}}]


def retrieve_answer_evidence(runtime, unit: dict, question: str) -> list[dict]:
    """Return exact text and half-open character offsets in each identified source."""
    if (unit.get("kind") != "document" or not unit.get("source_id") or unit.get("images")
            or not isinstance(question, str) or not question.strip()):
        return []
    materials = list(_passages(runtime, unit, question))
    passages = [{"id": str(i), "text": m.get("searchable") or _search_text(m["text"])}
                for i, m in enumerate(materials)]
    if not passages:
        return []
    hits, seen = [], set()
    for match in search_generation_sources(passages, question, 8):
        material = materials[int(match["source_id"])]
        start = match["start"]
        end = start + match["length"]
        text = material["text"][start:end]
        if text in seen or text == unit.get("text"):
            continue
        seen.add(text)
        hit = {k: material[k] for k in ("source_location", "unit_id", "snapshot_sha256") if k in material}
        hit.update(source_id=unit["source_id"], start=start, end=end, text_sha256=sha256(text.encode()).hexdigest())
        _LOG.debug("Answer evidence %s", hit)
        hits.append({**hit, "text": text})
        if len(hits) >= _MAX_HITS:
            break
    return hits
