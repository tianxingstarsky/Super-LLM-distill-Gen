"""Read ranked offsets from a verified SQLite document index, bounded by record."""

import re
from functools import lru_cache
from itertools import islice

import numpy as np

from ..domain.passage_ranking import (
    BACKOFF_COSINE,
    MAX_CHUNKS,
    MIN_COSINE,
    VectorMatch,
    fuse_rankings,
    rerank_characters,
)
from . import document_embeddings


def related_reasoning(fragments, queries, *, limit=12):
    """Look up the author's own premises, even across working languages."""
    if not fragments or not queries:
        return []
    encoder = document_embeddings.get_embedder()
    if encoder is None:
        # The full numbered draft remains in the conversation without a local index.
        return []
    refs, texts = zip(*fragments.items())
    scores = encoder.embed(queries) @ encoder.embed(list(texts)).T
    # Give distinct observations a chance before filling from the global ranking.
    best = scores.argmax(axis=1).tolist()
    ranked = np.argsort(-scores.max(axis=0), kind="stable").tolist()
    return [refs[i] for i in dict.fromkeys(best + ranked)][:limit]


@lru_cache(maxsize=128)
def _snapshot_vectors(model, pieces):
    """Reuse small batches without retaining a whole large attachment as a cache key."""
    encoder = document_embeddings.resolve_encoder(identity=model, required=True)
    return encoder.embed(list(pieces))


def search_snapshot(material, question, *, lexical, required):
    """A frozen reading attachment has its own text and cannot borrow clean-unit offsets."""
    encoder = document_embeddings.resolve_encoder(required=required)
    if encoder is None:
        return material
    text = material["text"]
    spans = iter(document_embeddings.passages(text))
    query = encoder.query(question)
    best = None
    while batch := list(islice(spans, 32)):
        matrix = _snapshot_vectors(encoder.identity, tuple(text[left:right] for left, right in batch))
        scores = np.einsum("ij,j->i", matrix, query)
        i = int(np.argmax(scores))
        candidate = VectorMatch(0, *batch[i], float(scores[i]))
        if best is None or candidate.order > best.order:
            best = candidate
    if best is None or best.cosine < (MIN_COSINE if lexical else BACKOFF_COSINE):
        return material
    _, span, details = next(fuse_rankings([], [best], encoder.identity))
    return {**material, "semantic_span": span, "retrieval": details}


def _rerank(db, source, candidates, query):
    if len(candidates) < 2 or not re.search(r"[\u3400-\u9fff]", query):
        return candidates
    markers = ",".join("?" for _ in candidates)
    texts = dict(
        db.execute(
            f"""
        SELECT m.item,json_extract(u.material,'$.text') FROM retrieval_map m
        JOIN units u ON u.seq=m.seq WHERE m.source=? AND m.item IN ({markers})
    """,
            (source, *candidates),
        )
    )
    spans = db.execute(f"SELECT item,start,end FROM doc.spans WHERE item IN ({markers})", tuple(candidates))
    return rerank_characters(query, candidates, texts, spans)


def _semantic_hits(db, question, model, source, record, fallback_query, *, detailed, required):
    """Scan normalized embeddings in bounded batches and keep distinct source chunks."""
    encoder = document_embeddings.resolve_encoder(identity=model, required=required)
    if encoder is None:
        return []
    query = encoder.query(question)
    # In a collection the individual record, not the whole JSONL, is the source.
    if record is None:
        candidates = db.execute("SELECT item,start,end,vector FROM doc.spans")
    else:
        candidates = db.execute(
            """
            SELECT s.item,s.start,s.end,s.vector FROM retrieval_map m
            JOIN units u ON u.seq=m.seq JOIN doc.spans s ON s.item=m.item
            WHERE m.source=? AND json_extract(u.material,'$.source_location.record')=?
        """,
            (source, record),
        )
    best = {}
    cutoff = BACKOFF_COSINE if detailed and fallback_query else MIN_COSINE
    while batch := candidates.fetchmany(1024):
        matrix = np.frombuffer(b"".join(row[3] for row in batch), dtype="<f4").reshape(len(batch), -1)
        scores = np.einsum("ij,j->i", matrix, query)
        for i in np.flatnonzero(scores >= cutoff):
            item, start, end, _ = batch[i]
            candidate = VectorMatch(item, start, end, float(scores[i]))
            if item not in best or candidate.order > best[item].order:
                best[item] = candidate
        if len(best) > 32:
            best = dict(sorted(best.items(), key=lambda pair: pair[1].order, reverse=True)[:32])
    if cutoff < MIN_COSINE and best:
        # A cross-language query may have no literal overlap. Allow just one
        # lower-confidence neighbour when both ordinary channels are empty.
        strong = {i: match for i, match in best.items() if match.cosine >= MIN_COSINE}
        if not strong:
            return [max(best.values(), key=lambda match: match.order)]
        best = strong
    if fallback_query:
        best = _rerank(db, source, best, fallback_query)
    return sorted(best.values(), key=lambda candidate: candidate.order, reverse=True)[:MAX_CHUNKS]


def search_document(
    db, source, record, question, expression, expanded_query, quotes, model, *, detailed, required, complement=False
):
    """Return row addresses, never evidence bodies from a shared index."""
    lexical = []
    literal = []
    if expression:
        matches = db.execute(
            """
            SELECT m.item, CASE WHEN ? THEN json_extract(u.material,'$.text') END FROM doc.search
            CROSS JOIN retrieval_map m ON m.item=search.rowid
            JOIN units u ON u.seq=m.seq
            WHERE search MATCH ? AND m.source=?
              AND (? IS NULL OR json_extract(u.material,'$.source_location.record')=?)
            ORDER BY bm25(search), m.item LIMIT 8
        """,
            (bool(quotes), expression, source, record, record),
        )
        for item, text in matches:
            lexical.append(item)
            if text and any(quote in text for quote in quotes):
                literal.append(item)
    # v1 bypassed query encoding for exact quotations. v2 ranks both channels
    # and still gives an authenticated literal match precedence at delivery.
    semantic = []
    if literal:
        # A quoted phrase is often the director's own focus. Keep candidates
        # for the rest of the question even if that phrase matches exactly.
        lexical = literal + [item for item in lexical if item not in literal] if complement else literal
    if model and (detailed or not literal):
        fallback = None if lexical else (expanded_query or question)
        semantic = _semantic_hits(
            db, question, model, source, record, fallback, detailed=detailed, required=required
        )
    rows = []
    for item, span, details in fuse_rankings(lexical, semantic, model):
        unit_id, ref = db.execute(
            """
            SELECT u.unit_id, a.reference FROM retrieval_map m
            JOIN units u ON u.seq=m.seq JOIN assignments a ON a.unit_id=u.unit_id
            WHERE m.source=? AND m.item=?
        """,
            (source, item),
        ).fetchone()
        address = (unit_id, ref, span)
        rows.append((*address, details) if detailed else address)
    return rows
