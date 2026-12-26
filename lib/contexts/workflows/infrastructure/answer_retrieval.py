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


@lru_cache(maxsize=1)
def _script_converters():
    try:
        from opencc import OpenCC
        return OpenCC("s2t"), OpenCC("t2s")
    except (ImportError, OSError):
        return ()


def _lexical_query(question):
    """Expand the query only. Conversion of the source could invalidate quotation offsets."""
    if not re.search(r"[\u3400-\u9fff]", question):
        return question
    variants = [question, *(cc.convert(question) for cc in _script_converters())]
    return "\n".join(dict.fromkeys(variants))


def _quotations(query):
    return set(re.findall(r'[“「"]([^”」"\n]{2,120})[”」"]', query))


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
    query = _lexical_query(question)
    expression = " OR ".join(_terms(query, limit=64))
    # Drive the join from the matching FTS rowids, even for large documents.
    sql = """
        SELECT units.unit_id, assignments.reference, NULL FROM search
        CROSS JOIN units ON units.seq=search.rowid
        JOIN assignments ON assignments.unit_id=units.unit_id
        WHERE search MATCH ? AND units.source=?
          AND (? IS NULL OR json_extract(units.material, '$.source_location.record') = ?)
        ORDER BY bm25(search), units.seq LIMIT 8
    """
    with closing(sqlite3.connect(index.absolute().as_uri() + "?mode=ro", uri=True)) as db:
        rows = None
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='retrieval_sources'").fetchone():
            from .document_index import lookup
            rows = lookup(db, path, source_id, record, question, expression, query, _quotations(query))
            if rows is None and expression:
                # A moved archive or cleared library still has its own frozen units.
                # Recover lexical ranking locally without publishing an untrusted cache.
                db.execute("CREATE VIRTUAL TABLE temp.search USING fts5(terms)")
                chunks = db.execute("SELECT seq,material FROM units WHERE source=?", (source_id,))
                db.executemany("INSERT INTO search(rowid,terms) VALUES(?,?)",
                    ((seq, " ".join(_terms(json.loads(raw)["text"], limit=4096))) for seq, raw in chunks))
        if rows is None:
            if not expression:
                return
            rows = db.execute(sql, (expression, source_id, record, record)).fetchall()
    packs = {}
    for unit_id, reference, span in rows:
        if reference not in packs:
            pack = load_context_pack(path, json.loads(reference))
            packs[reference] = {m["unit_id"]: m for m in pack["materials"]}
        material = packs[reference].get(unit_id)
        if not material or material["source_id"] != source_id or (
                record is not None and material["source_location"].get("record") != record):
            raise ValueError("source_context_pack_changed")
        yield {**material, "semantic_span": span} if span else material


def _ranked_matches(materials, passages, question):
    query = _lexical_query(question)
    lexical = search_generation_sources(passages, query, 8)
    # A short window containing a single common bigram can win BM25 over the
    # passage quoting the whole expression multiple times. Use literal evidence
    # first, still taking every offset from the current authenticated material.
    quotes = _quotations(query)
    if quotes:
        literal = []
        for i, material in enumerate(materials):
            text = material["text"]
            starts = [pos for quote in quotes if (pos := text.find(quote)) >= 0]
            if starts:
                left = max(0, min(min(starts) - 480, len(text) - 1400))
                literal.append({"source_id": str(i), "start": left, "length": min(len(text), 1400)})
        if literal:
            yield from literal
            return
    if not any("semantic_span" in m for m in materials):
        yield from lexical
        return
    # Keep the fused document ordering. An exact match and a semantic match
    # can point at different parts of the same long chunk.
    grouped = [[] for _ in materials]
    for match in lexical:
        grouped[int(match["source_id"])].append(match)
    for i, material in enumerate(materials):
        matches = grouped[i]
        if "semantic_span" in material:
            start, end = material["semantic_span"]
            if not 0 <= start < end <= len(material["text"]):
                raise ValueError("source_context_pack_changed")
            if not any(m["start"] <= start and m["start"] + m["length"] >= end for m in matches):
                left = max(0, start - 240)
                right = min(len(material["text"]), end + 240, left + 1400)
                matches.append({"source_id": str(i), "start": left, "length": right - left})
        if matches:
            yield matches.pop(0)
    for matches in grouped:
        yield from matches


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
    for match in _ranked_matches(materials, passages, question):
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
