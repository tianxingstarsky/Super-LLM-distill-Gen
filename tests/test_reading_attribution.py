"""Evidence available to the lead before reading the candidate."""
import pytest

from lib.contexts.review.domain.answer_delivery import review_document
from lib.contexts.review.domain.reading_attribution import locate_reader_quote, trace_claims


def test_table_abbreviations_keep_their_values_and_original_evidence_offsets():
    prompt = "表 5。\r\n只取 Avg. 列，比较 Fig. 2。"
    reason = "四行的 Avg. 列：80.65  80.22  68.56  76.57 是无监督 base。表头 Avg. 为平均列。"
    answer = "Use the Avg. column in Fig. 2. Compare base vs. large.\n  结果为 76.57。"
    messages = [{"role": "user", "content": prompt},
                {"role": "assistant", "content": answer, "reasoning_content": reason}]
    legacy, = review_document(messages)
    assert legacy["reasoning"]["R1.1"] == "四行的 Avg."
    current, = review_document(messages, version=2)
    for field, original in (("user", prompt), ("reasoning", reason), ("answer", answer)):
        assert "".join(current[field].values()) == original
    assert current["reasoning"]["R1.1"] == "四行的 Avg. 列：80.65  80.22  68.56  76.57 是无监督 base。"
    assert current["answer"]["A1.1"] == "Use the Avg. column in Fig. 2."
    quote = "Avg. 列，比较 Fig. 2"
    assert locate_reader_quote(current["user"], quote) == {
        "ok": True, "refs": ["U1.2"], "quote": quote,
        "start": prompt.index(quote), "end": prompt.index(quote) + len(quote),
    }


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
