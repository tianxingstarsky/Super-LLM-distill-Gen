"""Only independently verifiable paper transcriptions can enter the automatic release."""
from lib.contexts.workflows.domain.paper_evidence import (
    assess_text_agreement, assess_transcription, relevant_words, unbroken_words,
)


def caption():
    # The full-page reading changed the comma and uppercased "for". The PDF
    # provides an intact "example" elsewhere and flags the break on this line.
    text = "Figure 2: SBERT architecture at inference, for example,"
    program = dict(status="extracted", contains_math=False, word_forms=["example"],
                   text="Figure2:SBERTarchitectureatinference,forexam\x02ple,",
                   spaced_text="Figure 2: SBERT architecture at inference, for exam-\nple,")
    return dict(kind="paragraph", decision="exact", comparison="academic-reconciliation/1",
                status="unverified", issues=[], finish_reason="stop", program=program,
                visual_draft=text, transcript=text,
                readability=dict(final=dict(status="clear", strata=dict(status="clear", grid=[38, 7])),
                                 encoder=dict(status="matched", grid=[38, 7])))


def test_exact_admission_rechecks_the_actual_revision_and_visual_grid():
    draft = caption()
    assert assess_transcription(draft)["eligible"]
    draft["visual_draft"] = draft["transcript"].replace(", for", ". For")
    assert not assess_transcription(draft)["eligible"]
    draft["decision"] = "revised"
    assert assess_transcription(draft)["eligible"]
    draft["transcript"] = draft["visual_draft"]
    assert assess_transcription(draft)["reason"] == "text_mismatch"
    draft = caption()
    draft["readability"]["encoder"]["grid"] = [14, 20]
    assert assess_transcription(draft)["reason"] == "unconfirmed_grid"


def test_soft_wrap_cannot_erase_a_compound_or_turn_a_subtraction_into_a_word():
    words = unbroken_words(["left-to\x02right exam\x02ple", "A left-to-right example."])
    spaced = "A left-to-\nright exam-\nple."
    source = dict(status="extracted", text="Aleft-to\x02rightexam\x02ple.", contains_math=False,
                  spaced_text=spaced, word_forms=relevant_words(spaced, words))
    assert assess_text_agreement(source, "A left-to-right example.")["eligible"]
    assert not assess_text_agreement(source, "A left-toright example.")["eligible"]
    source["word_forms"].append("exam-ple")
    assert not assess_text_agreement(source, "A left-to-right example.")["comparable"]
    source.update(text="x-y", spaced_text="x-\ny", word_forms=["xy"])
    assert not assess_text_agreement(source, "xy")["eligible"]


def test_preserve_numeric_values_escapes_and_word_boundaries():
    source = dict(status="extracted", contains_math=False, text="Theﬁnalrateis73.3%.",
                  spaced_text="The ﬁnal rate is 73.3%.")
    assert assess_text_agreement(source, r"The final rate is \textbf{73.3}\%.")["eligible"]
    for wrong in (r"The final rate is 73.0\%.", "The final rate is 73.3%.", r"The finalrate is 73.3\%."):
        assert not assess_text_agreement(source, wrong)["eligible"]
    source["text"] = "Theﬁnalrateis73.0%."
    assert not assess_text_agreement(source, r"The final rate is 73.3\%.")["comparable"]


def test_unverified_layout_and_unfinished_or_illegible_readings_stay_out():
    draft = caption()
    for change in (dict(kind="equation"), dict(kind="table"), dict(issues=["truncated"]),
                   dict(decision="unresolved"), dict(finish_reason="length"),
                   dict(program={**draft["program"], "contains_math": True})):
        assert not assess_transcription({**draft, **change})["eligible"]
    draft["readability"]["final"]["strata"]["status"] = "review"
    assert assess_transcription(draft)["reason"] == "unclear_image"
