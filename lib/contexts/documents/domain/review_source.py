"""Read and rank original spans within a single supplied document."""
from bisect import bisect_left, bisect_right
from collections import Counter
from functools import cached_property
from hashlib import sha256
from itertools import accumulate, islice
from math import log, sqrt
import re

from lib.domain.knowledge import search_tokens
from lib.domain.source_line_ranges import source_lines
from .text_chunks import split_text_into_chunks


_PASSAGE_CHARS = 1200
_MAX_READ = 8000


def _terms(text):
    # Join PDF line-end hyphenation only for ranking. Quoted text stays intact.
    return search_tokens(re.sub(r"(?<=[a-zA-Z])-\r?\n[ \t]*(?=[a-zA-Z])", "", text))


class ReviewSource:
    """One document, addressed in Unicode characters. Form feeds separate pages."""

    def __init__(self, text: str):
        if not isinstance(text, str) or not text.strip():
            raise ValueError("review_source_text_required")
        self._text = text
        self.source_sha256 = sha256(text.encode()).hexdigest()
        self._lines = list(accumulate(map(len, source_lines(text)), initial=0))
        self._pages = [0, *(match.end() for match in re.finditer("\f", text))]

    def excerpt_position(self, excerpt: str):
        """Return offsets only for a verbatim excerpt with a single location."""
        start = self._text.find(excerpt)
        if not excerpt.strip() or start < 0 or self._text.find(excerpt, start + 1) >= 0:
            return None
        span = self._span(start, start + len(excerpt))
        return {key: span[key] for key in ("start", "end", "pages", "line_start", "line_end")}

    def read(self, start: int, length: int) -> dict:
        """Return the unchanged half-open slice, clipping at the document end."""
        if (type(start) is not int or type(length) is not int
                or not 0 <= start < len(self._text) or not 1 <= length <= _MAX_READ):
            return {"ok": False, "issue": "invalid_review_source_range"}
        return self._span(start, min(len(self._text), start + length))

    def _span(self, start, end):
        text = self._text[start:end]
        return {"ok": True, "start": start, "end": end, "text": text,
                "source_sha256": self.source_sha256, "text_sha256": sha256(text.encode()).hexdigest(),
                "total_characters": len(self._text),
                "line_start": bisect_right(self._lines, start), "line_end": bisect_left(self._lines, end),
                "pages": list(range(bisect_right(self._pages, start), bisect_left(self._pages, end) + 1))}

    def search(self, query: str, mode: str = "keyword", limit: int = 3) -> dict:
        if (not isinstance(query, str) or not query.strip() or len(query) > 500
                or mode not in ("keyword", "rag") or type(limit) is not int or not 1 <= limit <= 5):
            return {"ok": False, "issue": "invalid_review_source_query"}
        spans = self._keyword(query) if mode == "keyword" else self._ranked(query)
        hits = list(islice(spans, limit + 1))
        return {"ok": True, "mode": mode, "source_sha256": self.source_sha256,
                "method": "case_insensitive_phrase" if mode == "keyword" else "coverage_weighted_tfidf_cosine",
                "hits": hits[:limit], "more_hits": len(hits) > limit}

    def citation(self, quote: str) -> dict:
        """Only a unique verbatim passage can identify a location; ranking is not attribution."""
        if not quote.strip():
            return {"ok": False, "issue": "empty_quote"}
        pattern = re.compile(r"\s+".join(map(re.escape, quote.split())))
        match = pattern.search(self._text)
        if not match:
            return {"ok": False, "issue": "quote_not_found"}
        if pattern.search(self._text, match.start() + 1):
            return {"ok": False, "issue": "ambiguous_quote"}
        citation = self._span(*match.span())
        if len(citation["text"]) > _MAX_READ:
            del citation["text"]
            citation["text_omitted"] = "read_source_in_slices"
        return citation

    def _keyword(self, query):
        # Bound whitespace expansion to keep even the longest phrase readable.
        pattern = re.compile(r"\s{1,16}".join(map(re.escape, query.split())), re.IGNORECASE)
        previous_end = 0
        for match in pattern.finditer(self._text):
            if match.end() <= previous_end:
                continue
            first = bisect_right(self._pages, match.start()) - 1
            after = bisect_left(self._pages, match.end())
            page_end = self._pages[after] - 1 if after < len(self._pages) else len(self._text)
            start = max(self._pages[first], match.start() - 180)
            previous_end = min(page_end, match.end() + 240)
            yield {**self.read(start, previous_end - start),
                   "match_start": match.start(), "match_end": match.end()}

    @cached_property
    def _index(self):
        # Build lazily. No global corpus or index can supply another task's text.
        passages, frequencies = [], Counter()
        for offset, page in zip(self._pages, self._text.split("\f")):
            for block in split_text_into_chunks(page, _PASSAGE_CHARS):
                # Large tables and fences may exceed the structural chunk target.
                for start in range(0, len(block), _PASSAGE_CHARS):
                    piece = block[start:start + _PASSAGE_CHARS]
                    terms = _terms(piece)
                    if terms:
                        frequencies.update(terms)
                        passages.append((offset + start, len(piece), terms))
                offset += len(block)
        # The existing knowledge tokenizer returns each term once per passage.
        # In the dot product both vectors contribute the same IDF factor.
        squared = {term: (1 + log((len(passages) + 1) / (count + 1))) ** 2
                   for term, count in frequencies.items()}
        return passages, squared

    def _ranked(self, query):
        passages, squared = self._index
        terms = {term for term in _terms(query) if term in squared}
        if not terms:
            return
        query_weight = sum(squared[term] for term in sorted(terms))
        matches = []
        for start, length, tokens in passages:
            dot = sum(squared[t] for t in tokens if t in terms)
            if dot:
                # Cosine alone can favor a short heading with only one query
                # term over a paragraph that includes all the requested terms.
                coverage = dot / query_weight
                cosine = dot / sqrt(query_weight * sum(squared[t] for t in tokens))
                matches.append((coverage * cosine, start, length))
        for score, start, length in sorted(matches, key=lambda item: -item[0]):
            yield {**self.read(start, length), "score": round(score, 8)}
