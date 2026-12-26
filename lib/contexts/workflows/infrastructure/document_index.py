"""Content-addressed, per-document search. Only accepted text enters this store.

A document index addresses ordered clean chunks by ordinal. The workflow keeps
the mapping to its own unit IDs and signed packs, never another run's metadata.
"""
from __future__ import annotations

from collections import Counter
from contextlib import closing
from functools import lru_cache
from hashlib import sha256
import json
import math
import re
import sqlite3

from lib.infrastructure.source_library import SourceLibrary, _hash_file, _unlinked, _sha
from lib.io_utils import atomic_json
from . import document_embeddings

_INDEX_VERSION = b"document-fts5-v1\0"


def _paths(library, key):
    _sha(key)
    path = library.path / "retrieval" / key[:2] / (key + ".sqlite3")
    receipt = path.with_suffix(".json")
    _unlinked(path)
    _unlinked(receipt)
    return path, receipt


@lru_cache(maxsize=128)
def _checksum(path, stamp):
    return _hash_file(path)


def _verified(path, expected):
    try:
        st = path.stat()
        return _checksum(path, (st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)) == expected
    except FileNotFoundError:
        return False


def _read_only(path):
    return path.absolute().as_uri() + "?mode=ro&immutable=1"


def _chunks(db, source):
    return db.execute("SELECT m.item, u.material FROM retrieval_map m "
                      "JOIN units u ON u.seq=m.seq WHERE m.source=? ORDER BY m.item", (source,))


def _write_index(path, db, source, embedder, terms, check_cancel):
    pending = path.with_suffix(".pending")
    _unlinked(pending)
    pending.unlink(missing_ok=True)
    try:
        with closing(sqlite3.connect(pending)) as target:
            target.executescript("""
                CREATE VIRTUAL TABLE search USING fts5(terms);
                CREATE TABLE spans(item INTEGER, start INTEGER, end INTEGER, vector BLOB);
                CREATE INDEX span_item ON spans(item);
            """)
            batch = []

            def flush():
                if not batch:
                    return
                check_cancel()
                vectors = embedder.embed([piece for _, _, _, piece in batch])
                target.executemany("INSERT INTO spans VALUES(?,?,?,?)",
                    ((item, start, end, vector.astype("<f4", copy=False).tobytes())
                     for (item, start, end, _), vector in zip(batch, vectors, strict=True)))
                batch.clear()

            for item, encoded in _chunks(db, source):
                check_cancel()
                text = json.loads(encoded)["text"]
                target.execute("INSERT INTO search(rowid,terms) VALUES(?,?)",
                               (item, " ".join(terms(text, limit=4096))))
                if embedder is not None:
                    for start, end in document_embeddings.passages(text):
                        batch.append((item, start, end, text[start:end]))
                        if len(batch) >= 32:
                            flush()
            flush()
            target.commit()
        check_cancel()
        digest = _hash_file(pending)
        pending.replace(path)
        return digest
    finally:
        pending.unlink(missing_ok=True)


def _ensure_index(library, key, db, source, embedder, terms, check_cancel):
    path, receipt = _paths(library, key)
    with library._locked(key, check_cancel):
        if receipt.is_file():
            try:
                saved = json.loads(receipt.read_text(encoding="utf-8"))
                if saved["key"] == key and _verified(path, saved["sha256"]):
                    return saved["sha256"], True
            except (ValueError, KeyError, TypeError):
                pass
        path.parent.mkdir(parents=True, exist_ok=True)
        checksum = _write_index(path, db, source, embedder, terms, check_cancel)
        atomic_json(receipt, {"key": key, "sha256": checksum})
        return checksum, False


class DocumentIndexes:
    def __init__(self, workflow, database, terms):
        self.workflow, self.db, self.terms = workflow, database, terms
        self.library = SourceLibrary(workflow.path.parent.parent)
        self.sources = {}
        self.combined = False
        database.executescript("""
            CREATE TABLE retrieval_sources(source TEXT PRIMARY KEY, key TEXT, checksum TEXT, model TEXT);
            CREATE TABLE retrieval_map(source TEXT, item INTEGER, seq INTEGER, PRIMARY KEY(source,item));
        """)

    def add(self, source, seq, material):
        if source not in self.sources:
            self.sources[source] = (sha256(_INDEX_VERSION + source.encode()), 0)
        digest, ordinal = self.sources[source]
        digest.update(bytes.fromhex(material["cleaned_text_sha256"]))
        self.db.execute("INSERT INTO retrieval_map VALUES(?,?,?)", (source, ordinal, seq))
        self.sources[source] = (digest, ordinal + 1)

    def prepare(self):
        recipe = self.workflow.recipe
        director = recipe.get("qa_director") or {}
        reading_only = (director.get("learning_goal") == "document_reading"
                        and not director.get("learning_goal_mix"))
        dense = self.sources and recipe.get("answer_retrieval_version") == 1 and not reading_only
        embedder = document_embeddings.get_embedder() if dense else None
        model = embedder.identity if embedder is not None else ""
        summary = dict(hits=0, misses=0, units_reused=0, embedding_model=model)
        for source, (digest, count) in self.sources.items():
            key = sha256(digest.digest() + model.encode()).hexdigest()
            checksum, hit = _ensure_index(self.library, key, self.db, source, embedder,
                                          self.terms, self.workflow.check_cancel)
            self.db.execute("INSERT INTO retrieval_sources VALUES(?,?,?,?)", (source, key, checksum, model))
            summary["hits" if hit else "misses"] += 1
            if hit:
                summary["units_reused"] += count
        return summary

    def prepare_cross_source_search(self):
        """Only small mixed windows need the original corpus-wide BM25 statistics."""
        if self.combined:
            return
        self.db.execute("CREATE VIRTUAL TABLE temp.search USING fts5(terms)")
        for source, key in self.db.execute("SELECT source,key FROM retrieval_sources"):
            self.workflow.check_cancel()
            path, _ = _paths(self.library, key)
            with closing(sqlite3.connect(_read_only(path), uri=True)) as index:
                terms = index.execute("SELECT rowid,terms FROM search ORDER BY rowid")
                self.db.executemany("INSERT INTO search(rowid,terms) "
                    "SELECT seq,? FROM retrieval_map WHERE source=? AND item=?",
                    ((value, source, item) for item, value in terms))
        self.combined = True


def _context_matches(db, source, candidates, query):
    """Rerank dense candidates by local overlap when a paraphrase has no exact bigrams.

    Rare characters carry more information. Count a character once per passage
    so repeated formulae cannot outvote a shorter, more specific match.
    """
    chars = set(re.findall(r"[\u3400-\u9fff]", query))
    if not chars or len(candidates) < 2:
        return
    markers = ",".join("?" for _ in candidates)
    texts = dict(db.execute(f"""
        SELECT m.item,json_extract(u.material,'$.text') FROM retrieval_map m
        JOIN units u ON u.seq=m.seq WHERE m.source=? AND m.item IN ({markers})
    """, (source, *candidates)))
    counts = Counter(c for text in texts.values() for c in chars.intersection(text))
    idf = {c: math.log((1 + len(texts)) / (1 + count)) for c, count in counts.items()}
    total = math.fsum(idf.values())
    if not total:
        return
    best = {}
    for item, start, end in db.execute(f"SELECT item,start,end FROM doc.spans WHERE item IN ({markers})",
                                      tuple(candidates)):
        overlap = chars.intersection(texts[item][start:end])
        if len(overlap) < 2:
            continue
        score = math.fsum(idf[c] for c in overlap) / total
        if score and (item not in best or score > best[item][0]):
            best[item] = (score, start, end)
    for item, (overlap, start, end) in best.items():
        candidates[item] = (candidates[item][0] + overlap, -item, -start, end)


def _semantic_hits(db, question, model, source, record, fallback_query):
    """Exact cosine on short spans, bounded memory even for long books."""
    import numpy as np

    encoder = document_embeddings.get_embedder()
    if encoder is None or encoder.identity != model:
        return []
    query = encoder.query(question)
    # In a collection the individual record, not the whole JSONL, is the source.
    if record is None:
        candidates = db.execute("SELECT item,start,end,vector FROM doc.spans")
    else:
        candidates = db.execute("""
            SELECT s.item,s.start,s.end,s.vector FROM retrieval_map m
            JOIN units u ON u.seq=m.seq JOIN doc.spans s ON s.item=m.item
            WHERE m.source=? AND json_extract(u.material,'$.source_location.record')=?
        """, (source, record))
    best = {}
    while batch := candidates.fetchmany(1024):
        matrix = np.frombuffer(b"".join(row[3] for row in batch), dtype="<f4").reshape(len(batch), -1)
        scores = np.einsum("ij,j->i", matrix, query)
        # A near neighbour always exists, even for an unrelated question.
        # Admit only positive evidence, never fill the list to a quota.
        for i in np.flatnonzero(scores >= 0.42):
            item, start, end, _ = batch[i]
            candidate = (float(scores[i]), -item, -start, end)
            if item not in best or candidate > best[item]:
                best[item] = candidate
        # Keep distinct source chunks. Adjacent overlapping passages from a
        # single chunk must not consume the shortlist.
        if len(best) > 32:
            best = dict(sorted(best.items(), key=lambda pair: pair[1], reverse=True)[:32])
    if fallback_query:
        _context_matches(db, source, best, fallback_query)
    return [(-item, -start, end) for _, item, start, end in sorted(best.values(), reverse=True)[:8]]


def lookup(db, run, source, record, question, expression, expanded_query=None, quotes=()):
    """Return ranked chunk addresses. All quoted bytes come from the run's verified packs."""
    info = db.execute("SELECT key,checksum,model FROM retrieval_sources WHERE source=?", (source,)).fetchone()
    if not info:
        return []
    key, checksum, model = info
    library = SourceLibrary(run.parent.parent)
    path, _ = _paths(library, key)
    if not _verified(path, checksum):
        # A user can clear the shared library without invalidating a completed run.
        # Never repopulate it from unauthenticated run metadata.
        return None
    db.execute("ATTACH DATABASE ? AS doc", (_read_only(path),))
    lexical = []
    literal = []
    if expression:
        matches = db.execute("""
            SELECT m.item, CASE WHEN ? THEN json_extract(u.material,'$.text') END FROM doc.search
            CROSS JOIN retrieval_map m ON m.item=search.rowid
            JOIN units u ON u.seq=m.seq
            WHERE search MATCH ? AND m.source=?
              AND (? IS NULL OR json_extract(u.material,'$.source_location.record')=?)
            ORDER BY bm25(search), m.item LIMIT 8
        """, (bool(quotes), expression, source, record, record))
        for item, text in matches:
            lexical.append(item)
            if text and any(quote in text for quote in quotes):
                literal.append(item)
    # A literal quotation already located in this source needs no query embedding.
    semantic = []
    if literal:
        lexical = literal
    elif model:
        fallback = None if lexical else (expanded_query or question)
        semantic = _semantic_hits(db, question, model, source, record, fallback)
    spans = {}
    ranks = {}
    for rank, item in enumerate(lexical, 1):
        ranks[item] = 1 / (60 + rank)
    for item, start, end in semantic:
        if item not in spans:
            spans[item] = (start, end)
            ranks[item] = ranks.get(item, 0) + 1 / (60 + len(spans))
    rows = []
    # Reserve the strongest BM25 result before reciprocal rank fusion. Dense
    # neighbours can otherwise crowd out a precise quotation or technical name.
    first = lexical[0] if lexical else None
    for item in sorted(ranks, key=lambda i: (i == first, ranks[i]), reverse=True)[:8]:
        unit_id, ref = db.execute("""
            SELECT u.unit_id, a.reference FROM retrieval_map m
            JOIN units u ON u.seq=m.seq JOIN assignments a ON a.unit_id=u.unit_id
            WHERE m.source=? AND m.item=?
        """, (source, item)).fetchone()
        rows.append((unit_id, ref, spans.get(item)))
    return rows
