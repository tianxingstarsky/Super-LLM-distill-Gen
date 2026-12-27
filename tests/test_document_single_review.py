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
