"""Content-addressed, per-document search. Only accepted text enters this store.

A document index addresses ordered clean chunks by ordinal. The workflow keeps
the mapping to its own unit IDs and signed packs, never another run's metadata.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from functools import lru_cache
from hashlib import sha256

from lib.infrastructure.source_library import SourceLibrary, _hash_file, _sha, _unlinked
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
    return db.execute(
        "SELECT m.item, u.material FROM retrieval_map m "
        "JOIN units u ON u.seq=m.seq WHERE m.source=? ORDER BY m.item",
        (source,),
    )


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
                target.executemany(
                    "INSERT INTO spans VALUES(?,?,?,?)",
                    (
                        (item, start, end, vector.astype("<f4", copy=False).tobytes())
                        for (item, start, end, _), vector in zip(batch, vectors, strict=True)
                    ),
                )
                batch.clear()

            for item, encoded in _chunks(db, source):
                check_cancel()
                text = json.loads(encoded)["text"]
                target.execute(
                    "INSERT INTO search(rowid,terms) VALUES(?,?)", (item, " ".join(terms(text, limit=4096)))
                )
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
        reading_only = director.get("learning_goal") == "document_reading" and not director.get(
            "learning_goal_mix"
        )
        required = recipe.get("require_document_embeddings") is True
        dense = self.sources and (
            required or (recipe.get("answer_retrieval_version") in (1, 2) and not reading_only)
        )
        embedder = document_embeddings.resolve_encoder(required=required) if dense else None
        model = embedder.identity if embedder is not None else ""
        summary = dict(hits=0, misses=0, units_reused=0, embedding_model=model)
        for source, (digest, count) in self.sources.items():
            key = sha256(digest.digest() + model.encode()).hexdigest()
            checksum, hit = _ensure_index(
                self.library, key, self.db, source, embedder, self.terms, self.workflow.check_cancel
            )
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
                self.db.executemany(
                    "INSERT INTO search(rowid,terms) "
                    "SELECT seq,? FROM retrieval_map WHERE source=? AND item=?",
                    ((value, source, item) for item, value in terms),
                )
        self.combined = True


def lookup(
    db,
    run,
    source,
    record,
    question,
    expression,
    expanded_query=None,
    quotes=(),
    *,
    detailed=False,
    required=False,
    complement=False,
):
    """Keep the original three-column lookup API for frozen document indexes."""
    from .document_search import search_document

    info = db.execute("SELECT key,checksum,model FROM retrieval_sources WHERE source=?", (source,)).fetchone()
    if required and (not info or not info[2]):
        raise ValueError("document_embedding_index_unavailable")
    if not info:
        return []
    key, checksum, model = info
    library = SourceLibrary(run.parent.parent)
    path, _ = _paths(library, key)
    if not _verified(path, checksum):
        # A user can clear the shared library without invalidating a completed run.
        # Never repopulate it from unauthenticated run metadata.
        if required:
            raise ValueError("document_embedding_index_unavailable")
        return None
    db.execute("ATTACH DATABASE ? AS doc", (_read_only(path),))
    return search_document(
        db,
        source,
        record,
        question,
        expression,
        expanded_query,
        quotes,
        model,
        detailed=detailed,
        required=required,
        complement=complement,
    )
