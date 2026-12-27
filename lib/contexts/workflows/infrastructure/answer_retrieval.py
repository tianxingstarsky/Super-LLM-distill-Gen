"""Bounded question-time lookup within one frozen workflow document."""

import json
import logging
import re
import sqlite3
from contextlib import closing
from functools import lru_cache
from hashlib import sha256
from pathlib import Path

from lib.infrastructure.workflow_source_context import _terms, load_context_pack

from ..domain.passage_ranking import (
    MAX_CHUNKS,
    MAX_PASSAGES,
    complete_passage_ends,
    outside_focus,
    passage_contributions,
    ranked_passages,
)
from .generation_source_search import search_generation_sources
from .reading_library import _investigation, _read_snapshot

_LOG = logging.getLogger(__name__)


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


def _grounded_quotes(question, unit):
    """Prefer this turn's quotation. Inherit only quotes found in the selected source."""
    boundary = unit.get("current_user_chars")
    current = _quotations(_lexical_query(question[:boundary]))
    if current or boundary is None:
        return current
    previous = _quotations(_lexical_query(question[boundary:]))
    return {quote for quote in previous if quote in unit["text"]}


def _indexed_materials(path, index, source_id, record, question, *, detailed, required, quotes, complement):
    """Use the ingest index for ranking only. Read quotations from verified packs."""
    query = _lexical_query(question)
    terms = _terms(query, limit=64)
    if detailed and quotes:
        # A long follow-up can displace every quoted term from a bounded FTS query.
        terms = list(dict.fromkeys([*_terms(" ".join(sorted(quotes))), *terms]))[:64]
    expression = " OR ".join(terms)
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

            rows = lookup(
                db,
                path,
                source_id,
                record,
                question,
                expression,
                query,
                quotes,
                detailed=detailed,
                required=required,
                complement=complement,
            )
            if rows is None and expression:
                # A moved archive or cleared library still has its own frozen units.
                # Recover lexical ranking locally without publishing an untrusted cache.
                db.execute("CREATE VIRTUAL TABLE temp.search USING fts5(terms)")
                chunks = db.execute("SELECT seq,material FROM units WHERE source=?", (source_id,))
                db.executemany(
                    "INSERT INTO search(rowid,terms) VALUES(?,?)",
                    ((seq, " ".join(_terms(json.loads(raw)["text"], limit=4096))) for seq, raw in chunks),
                )
        if rows is None:
            if required:
                raise ValueError("document_embedding_index_unavailable")
            if not expression:
                return
            rows = db.execute(sql, (expression, source_id, record, record)).fetchall()
    packs = {}
    for unit_id, reference, span, *details in rows:
        if reference not in packs:
            pack = load_context_pack(path, json.loads(reference))
            packs[reference] = {m["unit_id"]: m for m in pack["materials"]}
        material = packs[reference].get(unit_id)
        if (
            not material
            or material["source_id"] != source_id
            or (record is not None and material["source_location"].get("record") != record)
        ):
            raise ValueError("source_context_pack_changed")
        if span:
            material = {**material, "semantic_span": span}
        yield {**material, "retrieval": details[0]} if details else material


def is_document_collection(source, location):
    """Each structured record is a distinct document, including in the deferred index."""
    filename = source.get("file") or location.get("file", "")
    return source.get("kind") == "document_collection" or Path(filename).suffix.lower() in {".json", ".jsonl"}


def _passages(runtime, unit, question, quotes):
    source_id = unit["source_id"]
    source = next((s for s in runtime.recipe.get("sources", ()) if s["sha256"] == source_id), {})
    location = unit.get("source_location") or {}
    filename = source.get("file", "")
    suffix = Path(filename or location.get("file", "")).suffix.lower()
    collection = is_document_collection(source, location)
    record = location.get("record") if collection else None
    if collection and record is None:
        return []
    index = runtime.path / "source-context" / "index.sqlite3"
    reference = unit.get("source_context_pack")
    required = runtime.recipe.get("require_document_embeddings") is True
    detailed = runtime.recipe.get("answer_retrieval_version") == 2
    policy = _investigation(runtime.recipe)
    attachment = policy.get("library", {}).get(source_id) if policy.get("version") == 1 else None
    # A collection-level attachment has no trustworthy record boundaries.
    if attachment and source and not collection:
        if not re.fullmatch(r"[0-9a-f]{64}", attachment):
            raise ValueError("reading_library_digest_invalid")
        snapshot = runtime.path / "reading-library" / f"{attachment}.txt"
        identity = attachment
    elif index.is_file() and not index.is_symlink() and not index.parent.is_symlink():
        return _indexed_materials(
            runtime.path,
            index,
            source_id,
            record,
            question,
            detailed=detailed,
            required=required,
            quotes=quotes,
            complement=runtime.recipe.get("answer_focus_complement") == 1,
        )
    elif required:
        raise ValueError("document_embedding_index_unavailable")
    elif reference:
        pack = load_context_pack(runtime.path, reference)
        return (
            m
            for m in pack["materials"]
            if m["source_id"] == source_id
            and (record is None or m["source_location"].get("record") == record)
        )
    elif (
        not collection
        and suffix in {".txt", ".md"}
        and filename
        and Path(filename).name == filename
        and not runtime.recipe.get("source_cleaning")
    ):
        snapshot = runtime.path / "inputs" / filename
        identity = source_id
    else:
        return []
    if snapshot.is_symlink() or snapshot.parent.is_symlink() or not snapshot.is_file():
        raise ValueError("source_snapshot_changed")
    info = snapshot.stat()
    text, searchable = _snapshot(
        snapshot, identity, (info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
    )
    return [
        {
            "text": text,
            "searchable": searchable,
            "snapshot_sha256": identity,
            "source_location": {"file": snapshot.name},
        }
    ]


def retrieve_answer_evidence(runtime, unit: dict, question: str) -> list[dict]:
    """Return exact text and half-open character offsets in each identified source."""
    if (
        unit.get("kind") != "document"
        or not unit.get("source_id")
        or unit.get("images")
        or not isinstance(question, str)
        or not question.strip()
    ):
        return []
    quotes = _grounded_quotes(question, unit)
    materials = list(_passages(runtime, unit, question, quotes))
    passages = [
        {"id": str(i), "text": m.get("searchable") or _search_text(m["text"])}
        for i, m in enumerate(materials)
    ]
    if not passages:
        return []
    hits, seen = [], set()
    query = _lexical_query(question)
    lexical = search_generation_sources(passages, query, MAX_CHUNKS)
    detailed = runtime.recipe.get("answer_retrieval_version") == 2
    if detailed and "snapshot_sha256" in materials[0]:
        from .document_search import search_snapshot

        materials[0] = search_snapshot(
            materials[0],
            question,
            lexical=lexical,
            required=runtime.recipe.get("require_document_embeddings") is True,
        )
    complement = detailed and runtime.recipe.get("answer_focus_complement") == 1
    matches = ranked_passages(materials, lexical, quotes, complement=complement)
    if detailed:
        matches = outside_focus(materials, matches, unit, disjoint=complement)
    chosen = []
    for match in matches:
        material = materials[int(match["source_id"])]
        start = match["start"]
        end = start + match["length"]
        text = material["text"][start:end]
        if (
            text in seen
            or text == unit.get("text")
            or (detailed and (not text.strip() or text in (unit.get("text") or "")))
        ):
            continue
        seen.add(text)
        chosen.append(match)
        if len(chosen) == MAX_PASSAGES:
            break
    if detailed and runtime.recipe.get("answer_sentence_context") == 1:
        chosen = complete_passage_ends(materials, chosen, unit)
    for match in chosen:
        material = materials[int(match["source_id"])]
        start = match["start"]
        end = start + match["length"]
        text = material["text"][start:end]
        hit = {k: material[k] for k in ("source_location", "unit_id", "snapshot_sha256") if k in material}
        hit.update(
            source_id=unit["source_id"], start=start, end=end, text_sha256=sha256(text.encode()).hexdigest()
        )
        if detailed:
            hit["retrieval"] = passage_contributions(material, match)
        _LOG.debug("Answer evidence %s", hit)
        hits.append({**hit, "text": text})
    return hits
