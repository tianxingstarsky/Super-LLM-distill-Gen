"""Rank source offsets. Scores describe retrieval, never factual support."""

import math
import re
from collections import Counter
from dataclasses import dataclass, replace

MAX_CHUNKS = 8
MAX_PASSAGES = 3
PASSAGE_CHARS = 1400
MIN_COSINE = 0.42
BACKOFF_COSINE = 0.35
_SENTENCE_END = re.compile(r"[。！？]|[.!?](?=\s|$)|\n\s*\n")


@dataclass(frozen=True)
class VectorMatch:
    item: int
    start: int
    end: int
    cosine: float
    overlap: float = 0
    nearby: tuple[int, int] | None = None

    @property
    def span(self):
        return self.nearby or (self.start, self.end)

    @property
    def order(self):
        start, end = self.span
        return self.cosine + self.overlap, -self.item, -start, end


def rerank_characters(query, candidates, texts, spans):
    """Without exact bigrams, prefer rare shared characters in one passage.

    Keep the true cosine and its own offsets even if nearby words identify
    another passage of the same shortlisted chunk.
    """
    chars = set(re.findall(r"[\u3400-\u9fff]", query))
    counts = Counter(c for text in texts.values() for c in chars.intersection(text))
    idf = {c: math.log((1 + len(texts)) / (1 + count)) for c, count in counts.items()}
    total = math.fsum(idf.values())
    result = dict(candidates)
    if total:
        for item, start, end in spans:
            overlap = chars.intersection(texts[item][start:end])
            if len(overlap) < 2:
                continue
            score = math.fsum(idf[c] for c in overlap) / total
            if score > result[item].overlap:
                result[item] = replace(candidates[item], overlap=score, nearby=(start, end))
    return result


def fuse_rankings(lexical, semantic, model):
    """Reserve the strongest BM25 result, then use reciprocal rank fusion."""
    lexical_rank = {item: rank for rank, item in enumerate(lexical, 1)}
    vectors = {hit.item: (rank, hit) for rank, hit in enumerate(semantic, 1)}
    scores = {item: 1 / (60 + rank) for item, rank in lexical_rank.items()}
    for item, (rank, _) in vectors.items():
        scores[item] = scores.get(item, 0) + 1 / (60 + rank)
    first = lexical[0] if lexical else None
    for item in sorted(scores, key=lambda i: (i == first, scores[i]), reverse=True)[:MAX_CHUNKS]:
        details = {}
        if item in lexical_rank:
            details["document_bm25_rank"] = lexical_rank[item]
        span = None
        if item in vectors:
            rank, hit = vectors[item]
            span = hit.span
            details.update(
                vector_rank=rank,
                cosine=hit.cosine,
                vector_model=model,
                vector_start=hit.start,
                vector_end=hit.end,
            )
            if hit.overlap:
                details.update(character_overlap=hit.overlap, overlap_start=span[0], overlap_end=span[1])
        yield item, span, details


def _literal_passages(materials, quotes):
    for i, material in enumerate(materials):
        text = material["text"]
        starts = [pos for quote in quotes if (pos := text.find(quote)) >= 0]
        if starts:
            left = max(0, min(min(starts) - 480, len(text) - PASSAGE_CHARS))
            yield {
                "source_id": str(i),
                "start": left,
                "length": min(len(text), PASSAGE_CHARS),
                "literal": True,
            }


def ranked_passages(materials, lexical, quotes, *, complement=False):
    """A literal quotation wins. Otherwise interleave chunks before repeats."""
    if quotes and (literal := list(_literal_passages(materials, quotes))):
        yield from literal
        if not complement:
            return
    lexical = [{**match, "bm25_rank": rank} for rank, match in enumerate(lexical, 1)]
    if not any("semantic_span" in m for m in materials):
        yield from lexical
        return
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
                right = min(len(material["text"]), end + 240, left + PASSAGE_CHARS)
                matches.append({"source_id": str(i), "start": left, "length": right - left})
        if matches:
            yield matches.pop(0)
    for matches in grouped:
        yield from matches


def passage_contributions(material, match):
    """Distinguish document shortlist scores from the actual returned window."""
    details = dict(material.get("retrieval", {}))
    channels = []
    if match.get("literal"):
        channels.append("literal")
    if "bm25_rank" in match:
        channels.append("bm25")
        details["bm25_rank"] = match["bm25_rank"]
    if "vector_rank" in details:
        channels.append("vector")
        details["contains_vector_span"] = (
            match["start"] <= details["vector_start"]
            and match["start"] + match["length"] >= details["vector_end"]
        )
    return {**details, "channels": channels}


def complete_passage_ends(materials, chosen, unit):
    """Spend spare space on the unfinished sentence, within the same clean source.

    Do this after ranking: an earlier hit cannot displace another hit. Reapply
    the focus exclusion so a continuation cannot cross a selected line.
    """
    spare = MAX_PASSAGES * PASSAGE_CHARS - sum(hit["length"] for hit in chosen)
    for hit in chosen:
        text = materials[int(hit["source_id"])]["text"]
        start = hit["start"]
        stop = start + hit["length"]
        if spare > 0 and stop < len(text) and not text[start:stop].rstrip().endswith(tuple("。！？.!?")):
            limit = min(stop + spare, stop + PASSAGE_CHARS, len(text))
            boundary = _SENTENCE_END.search(text, stop, limit + 1)
            if boundary and boundary.end() <= limit:
                end = boundary.end()
                overlaps = any(other["source_id"] == hit["source_id"]
                               and other["start"] < end and stop < other["start"] + other["length"]
                               for other in chosen)
                expanded = {**hit, "length": end - start}
                if not overlaps and next(outside_focus(materials, [expanded], unit), None) == expanded:
                    spare -= end - stop
                    hit = expanded
        yield hit


def outside_focus(materials, matches, unit, *, disjoint=False):
    """Remove already supplied source lines without joining text across a gap."""
    ranges = (unit.get("qa_contract") or {}).get("source_line_ranges") or ()
    selected = {}
    for match in matches:
        material = materials[int(match["source_id"])]
        identity = material.get("unit_id")
        if not disjoint and (not identity or not ranges):
            yield match
            continue
        if not identity:
            identity = ("snapshot", match["source_id"])
        if identity not in selected:
            blocks = [block for block in ranges if block["material_id"] == identity]
            lines = material["text"].splitlines(keepends=True) if blocks else ()
            intervals = []
            for block in blocks:
                start = len("".join(lines[: block["start_line"] - 1]))
                end = len("".join(lines[: block["end_line"]]))
                if start < end and material["text"][start:end] in unit["text"]:
                    intervals.append((start, end))
            selected[identity] = sorted(intervals)
        cursor = match["start"]
        stop = cursor + match["length"]
        for left, right in selected[identity]:
            if left >= stop:
                break
            if left > cursor:
                yield {**match, "start": cursor, "length": left - cursor}
            cursor = max(cursor, right)
        if cursor < stop:
            yield {**match, "start": cursor, "length": stop - cursor}
        if disjoint:
            # BM25 scans overlapping windows. Only unseen source intervals
            # may consume a second slot, even when the vector hit is offset.
            selected[identity].append((match["start"], stop))
            selected[identity].sort()
