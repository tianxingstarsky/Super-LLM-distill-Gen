"""A document erratum grants an edit only on the cited draft, evidence and turn."""
from copy import deepcopy
from hashlib import sha256
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from lib.contexts.review.application.review_guided_answer import ReviewGuidedAnswer
from lib.contexts.review.domain.candidate_content import candidate_digest
from lib.contexts.review.domain.document_revision import guided_publication_valid, section_assignments
from lib.contexts.review.domain.guided_review import document_correction_requested, parse_guided_submission
from lib.contexts.review.infrastructure.automatic_adapter import CheckpointedReviewAdapter
from lib.contexts.workflows.domain.document_preview import preview_document
from lib.contexts.workflows.domain.passage_revision import prepare_document_edit
from test_guided_review import grade, mock_llm_server as mock_llm_server


def _row(*pairs):
    messages = []
    for question, answer in pairs:
        messages.extend([dict(role="user", content=question),
                         dict(role="assistant", content=answer, reasoning_content="核对条件。")])
    return dict(status="eligible", id="draft", source_id="book", messages=messages,
                qa_contract={"learning_goal": "knowledge_application"})


def _review(turn, anchor, defect, section):
    raw = grade(True, turn=turn, anchor=anchor, defect=defect, checks=[], task_notes=[])
    return {**parse_guided_submission(raw), "status": "observed", "raw_response": raw,
            "checkpoint": {"document_review": "single", "response_sha256": candidate_digest(raw)},
            "response_details": {"margin_policy": "edits_only", "document_margins": {section: "核实前提。"}}}


def test_empty_extra_notes_dispatch_a_confirmed_section_edit_without_altering_the_verdict():
    row = _row(("我在外地，没能回家，想补办生日。", "可以补办。\n\n家人已经安排好了。"))
    observed = _review(1, "我在外地……想补办生日。", "家人已经安排好了。", "A1.2")
    observed["checkpoint"]["candidate_sha256"] = candidate_digest({"messages": row["messages"]})
    initial = deepcopy(observed)
    port = Mock()
    port.payload.side_effect = lambda _, r: {"messages": r["messages"]}
    port.review_once.return_value = observed
    port.evidence.return_value = None
    port.record_review_memory.return_value = port.record_advisory_observation.return_value = {}
    port.supports_document_edit.return_value = True
    config = dict(document_review="single", paired_answers=True, guided_rounds=1, document_preview_version=1)
    recipe = {"guided_review": {"author": "核实", "evidence_check": {"document_repair": True}}}

    def revise(original, evidence, signal, memory):
        hint = signal["passage_hint"]
        assert hint["anchor"] == row["messages"][0]["content"]
        assert hint["sections"] == [{"refs": ["A1.2"], "note": "核实前提。"}]
        current = original["messages"][-1]
        channel, draft, *_ = prepare_document_edit("修正", {"messages": []}, current, hint, preview=True)
        patch = dict(reasoning_ref="", notes="", edits=[dict(ref="A1.2", new_text="家人有安排吗？")])
        edit, _ = preview_document(current, hint, patch, channel, draft)
        proof = edit["passage_edit"]["preview"]
        proof.update(channel=channel, confirmation="已改为询问。", steps=[
            dict(tool_call_id="a", tool="revise_document", status="preview", preview_sha256=proof["view_sha256"]),
            dict(tool_call_id="b", tool="confirm_document", status="confirmed", preview_sha256=proof["view_sha256"])])
        updated = deepcopy(original)
        updated["messages"][-1]["content"] = edit["answer"]
        return {"record": updated, "passage_edit": edit["passage_edit"]}

    port.optimize_native_sft.side_effect = revise
    result, = ReviewGuidedAnswer(port, recipe, config).execute("sft", row)
    assert observed == initial == result["reviewed_first_draft"]["observation"]
    assert result["semantic_status"] == "revised_unreviewed"
    assert guided_publication_valid(result, port.payload("sft", result), config)
    result["messages"][-1]["content"] += "改动其他文字。"
    assert not guided_publication_valid(result, port.payload("sft", result), config)


def test_only_explicit_edits_with_a_verified_focus_can_replace_extra_notes():
    row = _row(("要先断电吗？", "先断电。\n\n不用断电。"))
    for ref in ("A2.1", "A1.1", "A1.9"):
        observed = _review(1, "先断电", "不用断电。", ref)
        assert not section_assignments("sft", row, observed, None)
    observed = _review(1, "先断电", "不用断电。", "A1.2")
    observed["response_details"].pop("margin_policy")
    assert not document_correction_requested(observed)
    observed["response_details"].update(margin_policy="edits_only", document_margins={"A1.2": "   "})
    assert not document_correction_requested(observed)


@pytest.mark.parametrize("answer,quote", [
    ("我的判断是**不成立**。", "我的判断是不成立。"),
    ("**对照。** 结论不成立。", "对照。结论不成立。"),
])
def test_bold_markup_returns_one_contiguous_original_span(answer, quote):
    row = _row(("为什么？", answer))
    ref = "A1.1" if "对照" not in answer else "A1.1-A1.2"
    observed = _review(1, "为什么", quote, ref)
    job, = section_assignments("sft", row, observed, None)
    assert job["passage"] == answer
    for bad in (answer + "\n\n" + answer, answer.replace("不成立", "成立"), answer.replace("**", "", 1)):
        assert not section_assignments("sft", _row(("为什么？", bad)), observed, None)


def test_earlier_verified_hit_recovers_an_elided_quote_for_later_author_only():
    row = _row(("还有例子吗？", "先查原文。"), ("第二个呢？", "没有其他例子。"), ("后续问题。", "待核。"))
    observed = _review(2, "甲组。乙组。", "没有其他例子。", "A2.1")
    hit = {"text": "甲组。\n乙组。", "turns": [1]}
    job, = section_assignments("multiturn", row, observed, None, passages=[hit])
    assert job["anchor"] == hit["text"] and job["evidence_turn"] == 1
    assert hit["text"] in job["guidance"][0] and "后续问题" not in str(job)
    for passages in ([dict(hit, turns=[3])], [hit, dict(hit, text="甲组。\r\n乙组。")],
                     [dict(hit, text="甲组。乙组。甲组。乙组。")]):
        assert not section_assignments("multiturn", row, observed, None, passages=passages)


def test_numbered_user_summaries_require_each_original_value_on_its_own_visible_turn():
    row = _row(("甲组共三人，外地两人。", "记下了。"), ("乙组共三人，外地一人。", "外地四人。"),
               ("丙组外地五人。", "再算一次。"))
    anchor = "U1.1 甲组：外地两人；U2.1 乙组：外地一人"
    observed = _review(2, anchor, "外地四人。", "A2.1")
    job, = section_assignments("multiturn", row, observed, None)
    assert list(job["user_evidence"].values()) == [m["content"] for m in row["messages"][:4:2]]
    for bad in (anchor.replace("两人", "一人"), anchor.replace("U1.1", "U2.1"),
                anchor + "；U3.1 丙组：外地五人", "甲组……外地一人。", "丙组……五人。"):
        assert not section_assignments("multiturn", row, _review(2, bad, "外地四人。", "A2.1"), None)


def test_explicit_answer_ref_and_adjacent_same_unit_evidence_must_both_verify():
    passage, block = "甲组。\n乙组。\n", "丙组。\n"
    row = _row(("有哪几组？", "只列两组。包括「甲」「乙」。"))
    row["source_context"] = dict(source_id="book", id="chapter", text=passage + block)
    hit = dict(unit_id="chapter", source_id="book", start=0, end=len(passage), text=passage)
    row["native_generation"] = {"answer_retrieval": [hit]}
    ev = dict(source_id="book", teacher_evidence=block, teacher_evidence_blocks=[block],
              teacher_evidence_source_ids=["book"], source_line_scope="selected",
              source_line_ranges=[dict(material_id="chapter", start_line=3, end_line=3)])
    passages = [dict(text=passage, turns=[1])]

    def jobs(defect="A1.2「包括甲乙」漏了丙组。", anchor="甲组。……乙组。……丙组。"):
        observation = _review(1, anchor, defect, "A1.1-A1.2")
        return section_assignments("sft", row, observation, ev, passages=passages)

    job, = jobs()
    assert job["passage"] == "包括「甲」「乙」。" and job["anchor"] == (passage + block).strip()
    assert not jobs("A1.1「包括甲乙」有误。") and not jobs("A1.2「包括甲丙」有误。")
    assert not jobs(anchor="甲组。……丁组。")
    hit["unit_id"] = "other"
    assert not jobs()
    hit["unit_id"] = "chapter"
    ev["teacher_evidence_source_ids"] = ["other"]
    assert not jobs()


def test_reviewer_lookup_is_rechecked_in_frozen_text_once_and_shown_only_as_source(tmp_path):
    anchor = "原文写的是乙组。"
    text = "上下文。\n" + anchor
    original = ("第一章。\n" + text).encode()
    identity = sha256(original).hexdigest()
    path = tmp_path / "inputs" / "0000.txt"
    path.parent.mkdir()
    path.write_bytes(original)
    location = dict(file="study.txt", record="document", chunk=1)
    row = _row(("是哪一组？", "是甲组。"), ("后续隐私。", "再核对。"))
    row.update(source_id=identity, source_context=dict(source_id=identity, kind="document", source_location=location),
               turn_reviews=[dict(provided_source_context={"scope": "selected_lines"}) for _ in range(2)])
    evidence = dict(teacher_evidence="第一章。", source_kind="document", source_id=identity)
    digest = sha256(evidence["teacher_evidence"].encode()).hexdigest()
    observed = _review(1, anchor, "是甲组。", "A1.1")
    hit = dict(source_id=identity, source_location=dict(location, chunk=2), unit_id="unit", start=0,
               end=len(text), text=text, text_sha256=sha256(text.encode()).hexdigest())
    search = dict(id="search", function=dict(name="search_source", arguments=json.dumps({"mode": "rag"})))
    data = dict(mode="rag", ok=True, source_sha256=digest, document_hits=[hit])
    result = dict(role="tool", tool_call_id="search", content=json.dumps(data))
    observed["response_details"].update(
        source_access=dict(scope="focus", location=location, document=identity, source_sha256=digest),
        document_tool_history=[dict(role="assistant", tool_calls=[search]), result])
    config = dict(document_review="single", paired_answers=True, guided_rounds=1, document_preview_version=1)
    recipe = dict(guided_review={"author": "核实", "evidence_check": {"document_repair": True}},
                  sources=[dict(file=path.name, sha256=identity)])
    port = CheckpointedReviewAdapter(SimpleNamespace(recipe=recipe, path=tmp_path))
    port.evidence = Mock(return_value=evidence)
    port.payload = lambda _, r: {"messages": r["messages"]}
    port.record_review_memory = port.record_advisory_observation = Mock(return_value={})
    port.review_once = Mock(return_value=observed)
    port.supports_document_edit = Mock(return_value=True)
    port.optimize_native_dialogue = Mock(return_value={"issue": "author_deferred"})
    verify = port.verified_review_passage
    port.verified_review_passage = Mock(side_effect=verify)
    held, = ReviewGuidedAnswer(port, recipe, config).execute("multiturn", row)
    assert held["status"] == "quarantined" and held["guided_review"]["stop"] == "author_deferred"
    port.verified_review_passage.assert_called_once()
    _, job, _ = port.optimize_native_dialogue.call_args.args
    proof = job["review_lookup"]
    assert original.decode()[proof["input_start"]:proof["input_end"]] == anchor
    _, _, messages, _ = prepare_document_edit("修正", {"messages": []}, row["messages"][1], job)
    assert anchor in str(messages) and "后续隐私" not in str(messages) and "上下文。" not in str(messages)

    wrong = dict(observed, focus=dict(observed["focus"], anchor="原文写的是甲组。"))
    assert not verify(row, wrong, evidence)
    assert not verify(row, observed, dict(evidence, teacher_evidence="错误的范围"))
    row["turn_reviews"][0]["provided_source_context"]["scope"] = "learner_excerpt_only"
    assert not verify(row, observed, evidence)
    row["turn_reviews"][0]["provided_source_context"]["scope"] = "selected_lines"
    result["tool_call_id"] = "unknown"
    assert not verify(row, observed, evidence)
    result["tool_call_id"] = "search"
    for bad in (dict(hit, source_id="other"), dict(hit, text_sha256="other"),
                dict(hit, source_location=dict(location, record=2))):
        result["content"] = json.dumps(dict(data, document_hits=[bad]))
        assert not verify(row, observed, evidence)
    result["content"] = json.dumps(data)
    path.write_bytes(original + b"changed")
    assert not verify(row, observed, evidence)


def test_listed_user_sentences_are_bound_individually_without_joining_turns():
    row = _row(("先说情况。已经三次了。", "记录在案。"), ("每次都在例会。", "会议变多了。"),
               ("下一次在周一。", "明白。"))

    def jobs(anchor):
        observed = _review(2, anchor, "会议变多了。", "A2.1")
        return section_assignments("multiturn", row, observed, None)

    job, = jobs("每次都在例会。／已经三次了。")
    assert job["user_evidence"] == {"U2.1": "每次都在例会。", "U1.2": "已经三次了。"}
    for bad in ("每次都在例会。／下一次在周一。", "例会。／已经三次了。", "每次都在例会。／已经四次了。"):
        assert not jobs(bad)
    row["messages"][0]["content"] += "每次都在例会。"
    assert not jobs("每次都在例会。／已经三次了。")


def test_closed_source_citation_can_have_an_explicit_explanation_outside_the_quote():
    row = _row(("判断归属。", "这是第二篇。"))
    text = "原文：「第一章。中段。末句。」"
    anchor = "原文：「第一章。……末句。」"

    def jobs(quote):
        observed = _review(1, quote, "这是第二篇。", "A1.1")
        return section_assignments("sft", row, observed, {"teacher_evidence": text})

    job, = jobs(anchor + "（source_evidence 中这句来自第一篇）")
    assert job["anchor"] == text
    assert not jobs(anchor + "（另一处也有这句）")
    assert not jobs(anchor.replace("第一章", "第二章") + "（source_evidence 中另有解释）")
    assert not jobs(anchor + "（source_evidence 中另有解释）以及另一段。")


def test_script_anchor_recovers_only_one_reversible_line_in_authorized_evidence():
    pytest.importorskip("opencc")
    original = "九四：履虎尾愬愬，終吉。"
    anchor = "九四：履虎尾愬愬，终吉。"
    row = _row(("这爻怎么读？", "题目。\n\n爻辞就四个字加两个字。"))
    observed = _review(1, anchor, "爻辞就四个字加两个字", "A1.2")
    blocks = ["六三。\n", original + "\n《象》曰：「愬愬終吉」、志行也。"]
    evidence = dict(teacher_evidence="\n\n".join(blocks), teacher_evidence_blocks=blocks)
    initial = deepcopy((row, observed, evidence))
    job, = section_assignments("sft", row, observed, evidence)
    assert job["origin"] == "evidence" and job["anchor"] == original
    assert job["sections"] == [{"refs": ["A1.2"], "note": "核实前提。"}]
    assert (row, observed, evidence) == initial
    assert not section_assignments("sft", row, observed, dict(evidence, teacher_evidence_blocks=blocks[:1]))
    ambiguous = _row((original, row["messages"][-1]["content"]))
    assert not section_assignments("sft", ambiguous, observed, evidence)
    assert not section_assignments("sft", ambiguous, observed, None)
    for bad in (original + "\n" + original, "前缀" + original, original.replace("四", "五"),
                original.replace("，", "、")):
        assert not section_assignments("sft", row, observed, {"teacher_evidence": bad})
    for quote, source in (("髮。", "发。"), ("发。", "髮。\n發。")):
        other = _review(1, quote, observed["focus"]["defect"], "A1.2")
        assert not section_assignments("sft", row, other, {"teacher_evidence": source})


def test_script_anchor_stays_literal_without_opencc(monkeypatch):
    import sys
    monkeypatch.setitem(sys.modules, "opencc", None)
    row = _row(("怎么读？", "应为凶。"))
    observed = _review(1, "终吉。", "应为凶。", "A1.1")
    assert not section_assignments("sft", row, observed, {"teacher_evidence": "終吉。"})
    job, = section_assignments("sft", row, observed, {"teacher_evidence": "终吉。"})
    assert job["anchor"] == "终吉。"


def _lookup_fixture(tmp_path, text, anchor, *, keyword=None):
    identity = sha256(text.encode()).hexdigest()
    path = tmp_path / "inputs" / "input.txt"
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(text.encode())
    location = dict(file="original.txt", record="document", chunk=1)
    row = _row(("有几个字？", "原文共三個字。\n\n引文：**「甲：第一。内容，结尾。」**"))
    row.update(source_id=identity, source_context=dict(source_id=identity, kind="document", source_location=location),
               provided_source_context={"scope": "selected_lines"})
    evidence = dict(teacher_evidence="引言。", source_kind="document", source_id=identity)
    digest = sha256(evidence["teacher_evidence"].encode()).hexdigest()
    observed = _review(1, anchor, "原文共三个字。", "A1.1")
    mode = "keyword" if keyword else "rag"
    search = dict(id="lookup", function=dict(name="search_source",
                  arguments=json.dumps({"mode": mode, "query": keyword or "原文"})))
    result = dict(mode=mode, ok=True, source_sha256=digest)
    if not keyword:
        result["document_hits"] = [dict(source_id=identity, source_location=location, unit_id="chapter",
                                        start=0, end=len(text), text=text, text_sha256=identity)]
    observed["response_details"].update(
        source_access=dict(scope="focus", location=location, document=identity, source_sha256=digest),
        document_tool_history=[dict(role="assistant", tool_calls=[search]),
                               dict(role="tool", tool_call_id="lookup", content=json.dumps(result))])
    recipe = dict(guided_review={"author": "核实", "evidence_check": {"document_repair": True}},
                  sources=[dict(file=path.name, sha256=identity)])
    port = CheckpointedReviewAdapter(SimpleNamespace(recipe=recipe, path=tmp_path))
    return port, recipe, row, observed, evidence


def test_review_lookup_recovers_unique_sentence_break_and_quote_separator_only(tmp_path):
    anchor = "第二句。作者曰：「原文」，另注。"
    text = "第二句。\n作者曰：「原文」、另注。"
    port, _, row, observed, evidence = _lookup_fixture(tmp_path, text, anchor)
    assert port.verified_review_passage(row, observed, evidence)["text"] == text
    for bad in (text.replace("第二句", "第三句"), text.replace("\n", "\n\n"), text + text):
        port, _, row, observed, evidence = _lookup_fixture(tmp_path, bad, anchor)
        assert not port.verified_review_passage(row, observed, evidence)


def test_review_keyword_returns_only_the_unique_frozen_line_and_original_draft_script(tmp_path):
    pytest.importorskip("opencc")
    line = "《甲》第一。内容。结尾。"
    anchor = "引文：**「甲：第一。内容，结尾。」**"
    port, recipe, row, observed, evidence = _lookup_fixture(tmp_path, line, anchor, keyword="内容")
    initial = deepcopy(observed)
    config = dict(document_review="single", paired_answers=True, guided_rounds=1, document_preview_version=1)
    port.evidence = Mock(return_value=evidence)
    port.payload = lambda _, r: {"messages": r["messages"]}
    port.record_review_memory = port.record_advisory_observation = Mock(return_value={})
    port.review_once = Mock(return_value=observed)
    port.supports_document_edit = Mock(return_value=True)
    port.optimize_native_sft = Mock(return_value={"issue": "author_deferred"})
    held, = ReviewGuidedAnswer(port, recipe, config).execute("sft", row)
    assert held["status"] == "quarantined" and observed == initial
    hint = port.optimize_native_sft.call_args.args[2]["passage_hint"]
    assert hint["passage"] == "原文共三個字。" and hint["anchor"] == line
    assert hint["review_lookup"]["scope"] == "frozen_document_line" and line in str(hint["guidance"])
    for bad in (line.replace("甲", "乙"), line + "\n" + line, "另外：" + line):
        port, _, row, obs, ev = _lookup_fixture(tmp_path, bad, anchor, keyword="内容")
        assert not port.verified_review_passage(row, obs, ev)
    port, _, row, obs, ev = _lookup_fixture(tmp_path, line, anchor, keyword="无关词")
    assert not port.verified_review_passage(row, obs, ev)
