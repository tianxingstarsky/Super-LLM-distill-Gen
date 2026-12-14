"""Require an independent PDF grid and exact cell contents before release."""
from lib.contexts.workflows.domain.paper_evidence import assess_transcription
from lib.contexts.workflows.domain.paper_table import assess_table_agreement


TABLE = r"""\begin{tabular}{|l|c|}
\hline
\textbf{A} & \textbf{B} \\
1.5 & 2 \\
\hline
\end{tabular}"""


def source():
    glyphs = [dict(text=text, x0=x, x1=x+5, top=y, bottom=y+10,
                   fontname="ABCDEF+NimbusRomNo9L-" + ("Medi" if not y else "Regu"))
              for text, x, y in [("A", 0, 0), ("B", 25, 0), ("1", 0, 12), (".", 5, 12),
                                 ("5", 10, 12), ("2", 25, 12)]]
    return dict(status="extracted", table_glyphs=glyphs, text="AB1.52")


def test_same_character_stream_does_not_prove_table_structure_or_cell_weight():
    program = source()
    assert assess_table_agreement(program, TABLE)["eligible"]
    for error in ("1.52 & ", "1 & .52", "1.5 & 3", r"1.5 & \textbf{2}", r"1.5 & $^2$",
                  r"1.5 & \foo{2}", r"\multicolumn{2}{c}{1.52}"):
        assert not assess_table_agreement(program, TABLE.replace("1.5 & 2", error))["eligible"]
    assert not assess_table_agreement(program, TABLE.replace("|l|c|", "lcc"))["eligible"]
    assert not assess_table_agreement({**program, "text": "AB1.5-2"}, TABLE)["eligible"]


def test_source_scripts_or_nonmatching_column_positions_need_review():
    for shift in (dict(bottom=19, top=9), dict(bottom=20, top=12), dict(fontname="CMMI9"),
                  dict(x0=8, x1=13)):
        program = source()
        program["table_glyphs"][-1].update(shift)
        assert not assess_table_agreement(program, TABLE)["eligible"]


def test_simple_table_still_requires_a_completed_visual_comparison():
    draft = dict(kind="table", decision="revised", visual_draft=TABLE.replace("1.5", "1.6"),
                 transcript=TABLE, program=source(), status="unverified", issues=[], finish_reason="stop",
                 comparison="academic-reconciliation/1",
                 readability=dict(final=dict(status="clear", strata=dict(status="clear", grid=[33, 8])),
                                  encoder=dict(status="matched", grid=[33, 8])))
    assert assess_transcription(draft)["reason"] == "exact_table"
    for decision in ("exact", "retained", "unresolved"):
        assert not assess_transcription({**draft, "decision": decision})["eligible"]
