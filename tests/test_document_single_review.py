"""The ordinary document route pays for one decision and never grades an unseen revision."""
from copy import deepcopy
import json

import pytest

from lib.contexts.review.contracts import guided_publication_valid, guided_release_valid, guided_review_summary
from lib.contexts.review.domain.guided_review import can_edit_document_fragment, next_hint, parse_guided_submission
from lib.contexts.workflows.contracts import training_record
from lib.contexts.workflows.domain.reading_session import adaptive_opening, reviewed_opening
from lib.prompts.answer_delivery import revision_context
from test_author_experience import QUESTIONS, Workshop, create, engine, task_payload
from test_guided_review import grade


@pytest.fixture(scope="session", autouse=True)
def mock_llm_server():
    yield


def test_mark_can_cite_verified_search_results_but_not_other_questions():
    from lib.bootstrap.review_evolution import make_review_source
    from lib.contexts.review.application.reading_investigation import ReadingInvestigation
    from lib.prompts.document_review import document_investigation

    hit = dict(source_id="doc", unit_id="page8", start=60, text="Example: worst-case performance is 45.6%.")
    policy = document_investigation()
    review = ReadingInvestigation(policy, make_review_source("Selected introduction."), None,
                                  lambda key, run: run(), lambda: None)
    review.bind_draft([{"answer": {"A1.1": "45.6%"}, "user": {}, "reasoning": {}}],
                      scope={"document": "doc"}, search_document=lambda _: [hit])

    def invoke(name, **args):
        return json.loads(review._observation_text({"function": {"name": name, "arguments": json.dumps(args)}}))

    mark = dict(ref="A1.1", quote="worst-case performance is 45.6%", note="核实数字归属")
    assert not invoke("mark_evidence", **mark)["citation"]["ok"]
    for _ in range(2):
        invoke("search_source", query="performance", mode="rag")
    citation = invoke("mark_evidence", **mark)["citation"]
    assert citation["unit_id"] == "page8" and citation["start"] == 69
    assert hit["text"][citation["start"] - 60:citation["end"] - 60] == mark["quote"]
    review.document_hits.append({**hit, "unit_id": "page10"})
    assert invoke("mark_evidence", **mark)["citation"]["issue"] == "ambiguous_quote"
    assert not invoke("mark_evidence", **{**mark, "ref": "A2.1"})["ok"]


def test_document_lookups_stay_in_one_review_and_out_of_training(tmp_path):
    def call(name, args, identifier):
        return {"id": identifier, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}

    class Investigator(Workshop):
        model_info = {}  # Optional tools on a local chat endpoint with no advertised catalog.

        def chat(self, messages, **options):
            reply = super().chat(messages, **options)
            return reply if task_payload(messages) else reply + "\n\n核对后再执行。"

        def tool_turn(self, messages, tools, **options):
            menu = {t["function"]["name"]: t["function"]["parameters"] for t in tools}
            assert options["strict"]
            if messages[-1]["role"] == "user":
                self.reviews.append(deepcopy(messages))
                assert {"search_source", "mark_evidence", "submit_guided_review"} <= menu.keys()
                return {"role": "assistant", "content": "", "reasoning_content": "核查原文。",
                        "tool_calls": [
                            call("search_source", {"mode": "keyword", "query": "检查"}, "look"),
                            call("mark_evidence", {"ref": "A1.1", "quote": "", "note": "本次评审旁注"}, "mark")]}
            if "complete_review_fields" in menu:
                assert messages[-1]["tool_call_id"] == "submit"
                assert messages[-3]["tool_call_id"] == "mark"
                schema = menu["complete_review_fields"]
                assert schema["required"] == ["margins"]
                notes = dict.fromkeys(schema["properties"]["margins"]["required"], "")
                return {"role": "assistant", "content": "", "tool_calls": [
                    call("complete_review_fields", {"margins": notes}, "completion")]}
            assert messages[:-3] == self.reviews[-1]
            assert messages[-3]["reasoning_content"] == "核查原文。"
            assert [m["tool_call_id"] for m in messages[-2:]] == ["look", "mark"]
            assert json.loads(messages[-2]["content"])["hits"]
            assert json.loads(messages[-1]["content"])["decision"] is None
            assert "margins" in menu["submit_guided_review"]["required"]
            return {"role": "assistant", "content": "", "tool_calls": [call("submit_guided_review",
                grade(True, checks=[{"premise": "U1.1", "inference": "R1.1", "claim": "A1.1",
                                     "test": "核对了原文条件。"}]), "submit")]}

    writer = Investigator()
    run = create(tmp_path, guided=True, document_tools=True, enabled=False)
    runtime = engine.Workflow(tmp_path / "out", run, tmp_path, generator=writer)
    state = runtime.execute()
    assert state["status"] == "completed", state.get("error")
    rows = engine.read_json(runtime.path / "artifacts/sft.records.json")
    assert len(writer.reviews) == len(rows) == 2
    for row in rows:
        body = training_record("sft", row)
        assert guided_release_valid(row, body, runtime.recipe["review_repair"])
        assert "本次评审旁注" not in str(body)
        details = row["guided_review"]["attempts"][0]["observation"]["response_details"]
        assert len(details["document_tool_history"]) == 6
        assert details["field_completion"]["fields"]["margins"] == details["document_margins"]


@pytest.mark.parametrize("production,lookup,error", [
    (True, True, "model_context_window_exceeded"),
    (True, False, "model_context_window_exceeded"),
    (True, True, "max_output_tokens_exceeds_context_window"),
    (False, True, "model_context_window_exceeded"),
])
def test_only_production_overflow_after_document_lookup_is_isolated(tmp_path, production, lookup, error):
    class Investigator(Workshop):
        def tool_turn(self, messages, tools, **options):
            if messages[-1].get("tool_call_id") == "look":
                raise ValueError(error)
            if self.reviews:
                return super().tool_turn(messages, tools, **options)
            self.reviews.append(deepcopy(messages))
            if not lookup:
                raise ValueError(error)
            return {"role": "assistant", "content": "", "tool_calls": [
                {"id": "look", "type": "function", "function": {"name": "search_source",
                    "arguments": json.dumps({"mode": "keyword", "query": "检查"})}}]}

    writer = Investigator()
    run = create(tmp_path, guided=True, production=production, document_tools=True, enabled=False)
    runtime = engine.Workflow(tmp_path / "out", run, tmp_path, generator=writer)
    state = runtime.execute()
    if not (production and lookup and error == "model_context_window_exceeded"):
        assert state["status"] == "failed" and state["error"] == error
        return

    assert state["status"] == "needs_attention", state.get("error")
    assert len(writer.reviews) == 2
    held, accepted, *_ = engine.read_json(runtime.path / "artifacts/sft.records.json")
    assert held["status"] == "quarantined" and held["semantic_status"] == "not_assessed"
    assert held["reason"] == "guided_review_review_unavailable"
    assert held["messages"] == held["reviewed_first_draft"]["record"]["messages"]
    observation = held["review_observation"]
    assert observation["status"] == "unavailable" and observation["error"] == error
    assert observation["response_details"]["document_tool_history"][-1]["tool_call_id"] == "look"
    assert guided_release_valid(accepted, training_record("sft", accepted), runtime.recipe["review_repair"])
    assert engine.verify_artifacts(runtime.path)["counts"] == {"sft": 1}


@pytest.mark.parametrize("target,conflict", [("sft", False), ("multiturn", False), ("sft", True)])
def test_one_document_review_separates_revised_from_assessed(tmp_path, target, conflict):
    class Writer(Workshop):
        def chat(self, messages, **options):
            assert (task_payload(messages) or {}).get("assessment") != "document_basis"
            count = len(self.drafts)
            answer = super().chat(messages, **options)
            if len(self.drafts) > count and count == 0:
                return "先检查再断电。"
            return answer

        def tool_turn(self, messages, tools, **options):
            assert tools[0]["function"]["name"] == "submit_guided_review"
            fields = list(tools[0]["function"]["parameters"]["properties"])
            assert fields.index("reason") < fields.index("defect") < fields.index("checks") < fields.index("keep")
            result = super().tool_turn(messages, tools, **options)
            task = task_payload(messages)
            assert task["document_review"] == "single"
            if len(self.reviews) == 1:
                defect = task["candidate"]["turns"][0]["answer"]["A1.1"]
                decision = grade(False, anchor=QUESTIONS[0], defect=defect)
                if conflict:
                    decision.update(grade(True, turn=1, anchor=QUESTIONS[0], defect=defect,
                                          task_notes=decision["task_notes"]))
                result["tool_calls"][0]["function"]["arguments"] = json.dumps(decision)
            return result

    multi = target == "multiturn"
    writer = Writer(dialogue=multi)
    run = create(tmp_path, guided=True, dialogue=multi, rounds=2)
    runtime = engine.Workflow(tmp_path / "out", run, tmp_path, generator=writer)
    state = runtime.execute()
    assert state["status"] == "completed", state.get("error")
    rows = engine.read_json(runtime.path / "artifacts" / f"{target}.records.json")
    corrected, accepted = rows
    assert len(writer.reviews) == 2
    config = runtime.recipe["review_repair"]
    corrected_body = training_record(target, corrected)
    assert corrected["semantic_status"] == "revised_unreviewed"
    assert corrected["reviewed_first_draft"]["observation"]["verdict"]["keep"] is conflict
    assert "grade" not in corrected["review_repair"]
    assert guided_publication_valid(corrected, corrected_body, config)
    assert not guided_release_valid(corrected, corrected_body, config)
    assert guided_release_valid(accepted, training_record(target, accepted), config)
    assert guided_review_summary(rows)["revised_unreviewed"] == 1
    assert guided_review_summary(rows)["first_pass"] == 1
    altered = deepcopy(corrected)
    altered["messages"][-1]["content"] += "。"
    assert not guided_publication_valid(altered, training_record(target, altered), config)
    assert not guided_publication_valid(corrected, corrected_body, dict(config, document_review="independent"))
    if not multi:
        messages, audit = adaptive_opening(corrected, [corrected], runtime.recipe)
        assert messages == corrected["messages"] and audit["repair_attempts"] == 1
        original_unit = corrected["reviewed_first_draft"]["record"]
        assert adaptive_opening(original_unit, [corrected], runtime.recipe)[0] == corrected["messages"]
        with pytest.raises(ValueError, match="opening_mismatch"):
            adaptive_opening(dict(original_unit, id="other-unit"), [corrected], runtime.recipe)
        with pytest.raises(ValueError, match="opening_mismatch"):
            adaptive_opening(corrected, [altered], runtime.recipe)
        with pytest.raises(ValueError, match="opening_mismatch"):
            reviewed_opening(corrected, [corrected], config)


def _document_refusal(**quotes):
    raw = grade(False, anchor="如何排序", **quotes)
    return {**parse_guided_submission(raw), "checkpoint": {"document_review": "single"}, "raw_response": raw}


def test_substring_in_the_only_sentence_needs_a_turn_edit():
    message = {"content": "概率是四分之一。", "reasoning_content": "只有两种结果。"}
    assert not can_edit_document_fragment(message, "四分之一")
    message["content"] += "可以复算。"
    assert can_edit_document_fragment(message, "四分之一")
    assert not can_edit_document_fragment(message, "四分之一。可以")


def test_elided_evidence_only_restores_verified_ordered_quotes_for_assigned_sections():
    from lib.contexts.review.domain.document_revision import section_assignments

    blocks = ["实验条件。甲组停电。", "乙组断网，本地设备供电正常，仍可读取。"]
    evidence = dict(teacher_evidence="\n\n".join(blocks), teacher_evidence_blocks=blocks,
                    teacher_evidence_source_ids=["study", "study"], source_line_scope="selected",
                    source_line_ranges=[dict(material_id="page", start_line=i, end_line=i) for i in (2, 5)])
    row = dict(messages=[dict(role="user", content="两组都不能读取吗？"),
                         dict(role="assistant", content="甲组停电。\n\n乙组也停电。", reasoning_content="对照供电条件。")])
    raw = grade(True, turn=1, anchor="甲组停电。……乙组断网...仍可读取。", defect="乙组也停电。",
                retain="保留第一组……不要动。", task_notes=["核实断网和停电的区别。"])
    observed = {**parse_guided_submission(raw), "checkpoint": {"document_review": "single"}, "raw_response": raw,
                "response_details": {"margin_policy": "edits_only", "document_margins": {
                    "A1.1": "", "A1.2": "乙组未停电。"}}}
    original = deepcopy(observed)
    job, = section_assignments("sft", row, observed, evidence)
    assert job["anchor"] == "甲组停电。\n\n" + blocks[1]
    assert job["sections"] == [{"refs": ["A1.2"], "note": "乙组未停电。"}]
    assert job["preserve"] == "" and observed == original
    assert next_hint("sft", row, observed, evidence) is None

    for quote in ("乙组断网……甲组停电。", "甲组停电。……乙组停电。", "甲组停电。……"):
        altered = dict(observed, focus=dict(observed["focus"], anchor=quote))
        assert not section_assignments("sft", row, altered, evidence)
    duplicate = [blocks[0] + "甲组停电。", blocks[1]]
    for source in (dict(evidence, teacher_evidence_source_ids=["study", "other"]),
                   dict(evidence, source_line_ranges=evidence["source_line_ranges"][::-1]),
                   dict(evidence, teacher_evidence_blocks=duplicate, teacher_evidence="\n\n".join(duplicate))):
        assert not section_assignments("sft", row, observed, source)

    joined = dict(observed, focus=dict(observed["focus"], anchor="甲组停电。乙组断网"))
    for newline in ("\n", "\r\n"):
        source = {"teacher_evidence": newline.join(blocks)}
        job, = section_assignments("sft", row, joined, source)
        assert job["anchor"] == "甲组停电。" + newline + "乙组断网"
        assert job["sections"] == [{"refs": ["A1.2"], "note": "乙组未停电。"}]
        assert not section_assignments("sft", row, joined, dict(source, teacher_evidence_blocks=blocks))
        assert not section_assignments("sft", row, joined, {"teacher_evidence": source["teacher_evidence"] * 2})
    assert not section_assignments("sft", row, joined, evidence)
    assert joined["focus"]["anchor"] == "甲组停电。乙组断网"


def test_two_turn_errata_replay_only_the_reviewers_marked_sections():
    from lib.contexts.review.domain.document_revision import section_assignments, verified_document_changes
    from lib.contexts.workflows.domain.passage_revision import apply_document_edit, prepare_document_edit

    row = dict(status="eligible", messages=[
        dict(role="user", content="甲组只关了网络。"),
        dict(role="assistant", content="甲组还在测试。\n\n查不到本地记录。", reasoning_content="核对网络条件。"),
        dict(role="user", content="另有乙组，情况一样吗？"),
        dict(role="assistant", content="需查看乙组。\n\n乙组也关了网络。", reasoning_content="对照两组。")])
    decision = grade(True, turn=2, anchor="另有乙组", defect="乙组也关了网络。", retain="要看乙组条件。",
                     task_notes=["不能假定两组相同。"])
    observed = {**parse_guided_submission(decision), "checkpoint": {"document_review": "single"},
                "response_details": {"margin_policy": "edits_only", "document_margins": {
                    "A1.1": "", "A1.2": "联网不影响本地记录。", "A2.1": "", "A2.2": "乙组条件未知。"}}}
    jobs = section_assignments("multiturn", row, observed, None)
    updated, edits = deepcopy(row), []
    assert [j["turn"] for j in jobs] == [1, 2]
    for job, text in zip(jobs, ["本地记录仍可能可用。", "乙组的联网条件还不确定。"]):
        current = updated["messages"][job["index"]]
        channel, draft, messages, tool = prepare_document_edit("核对", {"messages": []}, current, job)
        if job["turn"] == 1:
            assert "乙组" not in str(messages)
        change = {"edits": [{"ref": f"A{job['turn']}.2", "new_text": text}], "notes": ""}
        wire = {"function": {"name": "revise_document", "arguments": json.dumps(change)}}
        call = {"assistant": {"role": "assistant", "tool_calls": [wire]}}
        actual = apply_document_edit(current, job, call, tool, channel, draft)
        current["content"] = actual["answer"]
        edits.append({"turn": job["turn"], "passage_edit": actual["passage_edit"]})
    assert verified_document_changes(row, updated, observed, edits)
    assert not verified_document_changes(row, updated, observed, edits[1:])
    updated["messages"][0]["content"] += "改变原题"
    assert not verified_document_changes(row, updated, observed, edits)


@pytest.mark.parametrize("target, turn", [("sft", 1), ("multiturn", 1), ("multiturn", 2)])
def test_document_revision_returns_original_quotes_only_to_the_disputed_turn(target, turn):
    defect, retained = '这是"调大 k 反而变差"最常见的机制。', "首篇仍在‘开头’。"
    messages = [{"role": "user", "content": "如何排序？"},
                {"role": "assistant", "content": "先验证。" + defect + retained, "reasoning_content": "检验位置。"}]
    if target == "multiturn":
        messages.extend([{"role": "user", "content": "还有别的原因吗？"}, deepcopy(messages[1])])
    observed = _document_refusal(turn=turn, defect="这是“调大 k 反而变差”最常见的机制。", retain="首篇仍在'开头'。")
    before = deepcopy((messages, observed))
    hint = next_hint(target, {"messages": messages}, observed, {})
    assert hint["index"] == 2 * turn - 1
    assert (hint["reconsider"], hint["preserve"]) == (defect, retained)
    assert ("guidance" in hint) == (hint["index"] == len(messages) - 1)
    instruction = revision_context([hint])
    assert all(json.dumps(text, ensure_ascii=False) in instruction for text in (defect, retained))
    assert (messages, observed) == before


@pytest.mark.parametrize("answer, reasoning", [
    ('"首篇"居中。"首篇"居中。', '"末篇"靠后。'),
    ('"首篇"居中。', '"首篇"居中。"末篇"靠后。'),
    ('"首篇"居中。"末篇"靠后。', '"末篇"靠后。'),
    ('"首篇"仍居中。', '"末篇"靠后。'),
    ('"首篇" 居中。', '"末篇"靠后。'),
    ('"首篇"', '居中。"末篇"靠后。'),
])
def test_document_quote_recovery_requires_unique_contiguous_spans(answer, reasoning):
    observed = _document_refusal(defect="“首篇”居中。", retain="“末篇”靠后。")
    row = {"messages": [{"role": "user", "content": "如何排序？"},
                        {"role": "assistant", "content": answer, "reasoning_content": reasoning}]}
    assert next_hint("sft", row, observed, {}) is None


def test_quote_recovery_cannot_borrow_later_evidence_or_extend_other_review_protocols():
    observed = _document_refusal(defect='按"字数"。')
    row = {"messages": [{"role": "user", "content": "先说结论。"},
                        {"role": "assistant", "content": "按“字数”。"},
                        {"role": "user", "content": "如何排序？"},
                        {"role": "assistant", "content": "按相关度。"}]}
    assert next_hint("multiturn", row, observed, {}) is None
    row["messages"][0]["content"] = "如何排序？"
    assert next_hint("multiturn", row, observed, {})["reconsider"] == "按“字数”。"
    assert next_hint("multiturn", row, dict(observed, checkpoint={}), {}) is None
