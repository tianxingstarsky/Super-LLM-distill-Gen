"""Offline reading evidence stays inside the supplied document."""
from hashlib import sha256

import pytest

from lib.contexts.documents.api import ReviewSource


def test_keyword_matches_pdf_whitespace_and_returns_unmodified_page_with_offsets():
    page = "A+B\r\n  observed 12.4%.\n\nLimitations apply."
    text = "摘要🔍\r\nMethods\f" + page + "\fAppendix"
    source = ReviewSource(text)
    hit, = source.search("a+b observed 12.4%")["hits"]
    assert text[hit["match_start"]:hit["match_end"]] == "A+B\r\n  observed 12.4%"
    assert hit["text"] == text[hit["start"]:hit["end"]] == page
    assert (hit["pages"], hit["line_start"], hit["line_end"]) == ([2], 3, 6)
    assert hit["source_sha256"] == sha256(text.encode()).hexdigest()
    assert hit["text_sha256"] == sha256(page.encode()).hexdigest()
    assert source.excerpt_position(page) == {
        "start": hit["start"], "end": hit["end"], "pages": [2], "line_start": 3, "line_end": 6}
    assert source.excerpt_position("missing") is None
    assert ReviewSource("aaaa").excerpt_position("aaa") is None
    assert source.search(r"A.*observed")["hits"] == []
    adjacent = source.read(hit["end"] - 6, 8000)
    assert adjacent["pages"] == [2, 3]
    assert adjacent["text"] == "apply.\fAppendix"
    assert adjacent["end"] == adjacent["total_characters"] == len(text)


def test_citation_requires_a_unique_exact_span_even_when_retrieval_succeeds():
    source = ReviewSource("首段。\fB 组\n有提升。\fB 组没有提升。")
    location = source.citation("B 组 有提升。")
    assert location["pages"] == [2] and location["text"] == "B 组\n有提升。"
    assert source.citation("B 组") == {"ok": False, "issue": "ambiguous_quote"}
    assert source.citation("B 组提升。") == {"ok": False, "issue": "quote_not_found"}
    long_source = ReviewSource("甲" + " " * 8000 + "乙")
    location = long_source.citation("甲 乙")
    assert location["ok"] and location["end"] == 8002 and "text" not in location
    assert not long_source.read(0, 8002)["ok"]


def test_rag_ranks_noncontiguous_terms_within_one_document_and_preserves_line_breaks():
    page = "记录了降水。\nThe measure-\nments used a gauge."
    text = "也记录了降水。\f" + page + "\f仪器未校准。\fOther measurements."
    source = ReviewSource(text)
    query = "降水 measurements"
    assert source.search(query)["hits"] == []
    receipt = source.search(query, "rag", limit=1)
    hit, = receipt["hits"]
    assert receipt["method"] == "coverage_weighted_tfidf_cosine" and receipt["more_hits"]
    assert 0 < hit["score"] <= 1
    assert hit["text"] == text[hit["start"]:hit["end"]] == page
    assert hit["pages"] == [2]
    assert source.read(hit["start"], len(page))["text"] == page
    other = ReviewSource("其他资料。")
    assert other.search(query, "rag")["hits"] == []
    assert source.search(query, "rag", limit=1) == receipt


def test_oversized_table_retains_absolute_offsets_and_bounded_results():
    text = "Intro\f\f| Item | Count |\n|---|---|\n" + "| Case | 3 |\n" * 300 + "| Needle | 7 |\n"
    hit, = ReviewSource(text).search("Needle", "rag")["hits"]
    assert hit["pages"] == [3]
    assert hit["text"] == text[hit["start"]:hit["end"]]
    assert "Needle" in hit["text"] and len(hit["text"]) <= 1200


@pytest.mark.parametrize("start,length", [(-1, 1), (4, 1), (True, 1), (0, 0), (0, 8001)])
def test_invalid_range_cannot_return_text(start, length):
    assert ReviewSource("text").read(start, length) == {"ok": False, "issue": "invalid_review_source_range"}


@pytest.mark.parametrize("query,mode,limit", [
    (" ", "keyword", 1), ("x" * 501, "rag", 1), ("x", "remote", 1), ("x", "rag", True), ("x", "rag", 6),
])
def test_invalid_query_cannot_widen_scope(query, mode, limit):
    assert ReviewSource("text").search(query, mode, limit) == {"ok": False, "issue": "invalid_review_source_query"}
