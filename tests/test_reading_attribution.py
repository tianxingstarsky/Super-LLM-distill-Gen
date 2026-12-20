"""Evidence available to the lead before reading the candidate."""
import pytest

from lib.contexts.review.domain.answer_delivery import review_document
from lib.contexts.review.domain.reading_attribution import locate_reader_quote, trace_claims


def test_reader_quote_preserves_original_offsets_across_sorted_fragment_keys():
    prefix = "甲。乙。丙。丁。戊。己。庚。辛。附录📝中，"
    original = "占比  10%。\r\n仅限 A 组"
    turn, = review_document([{"role": "user", "content": prefix + original + "，其余未知。"},
                             {"role": "assistant", "content": ""}])
    lines = dict(sorted(turn["user"].items()))
    assert locate_reader_quote(lines, "占比 10%。 仅限 A 组") == {
        "ok": True, "refs": ["U1.9", "U1.10"], "quote": original,
        "start": len(prefix), "end": len(prefix + original),
    }


@pytest.mark.parametrize(("text", "quote", "issue"), [
    ("A 组和 A\t组", "A 组", "ambiguous_quote"),
    ("人人人", "人人", "ambiguous_quote"),
    ("B 组未通过", "B 组…通过", "quote_not_found"),
    ("B 组未通过", "B 组通过", "quote_not_found"),
    ("第 1 2 项", "第 12 项", "quote_not_found"),
    ("题面", " \n", "empty_quote"),
])
def test_reader_quote_requires_one_contiguous_match(text, quote, issue):
    assert locate_reader_quote({"U1.1": text}, quote) == {"ok": False, "issue": issue}


def test_reader_quote_cannot_join_fragments_across_a_gap():
    assert not locate_reader_quote({"U1.1": "B 组", "U1.3": "通过"}, "B 组通过")["ok"]


def test_repeated_author_claim_keeps_both_roles_and_unknown_premises_distinct():
    turn = {"user": {"U1.1": "保留抽样位置。"}, "reasoning": {"R1.1": "只需种子即可。"},
            "answer": {"A1.1": "保存位置，", "A1.2": "或只需种子即可。"}}
    citations = [{"statement": 1, "locations": [{"reader": {"ok": False}}]},
                 {"statement": 2, "locations": [{"reader": {"ok": True, "refs": ["U1.1"]}}]}]
    note, = trace_claims(turn, [{"quote": "只需种子即可。", "sources": ["S1", "S2", "S3"]}], citations)
    assert [m["refs"] for m in note["locations"]] == [["R1.1"], ["A1.2"]]
    assert note["premises"] == {"S1": [], "S2": ["U1.1"], "S3": None}
    turn["reasoning"]["R1.2"] = "只需种子即可。"
    note, = trace_claims(turn, [{"quote": "只需种子即可。", "sources": ["U1.1"]}], citations)
    assert note["ambiguous_sections"] == ["R"]
    assert [m["refs"] for m in note["locations"]] == [["A1.2"]]
