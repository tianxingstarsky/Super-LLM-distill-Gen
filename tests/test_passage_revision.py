"""An author may include an adjacent consequence in one locally replayable edit."""
import json

import pytest

from lib.contexts.review.domain.guided_review import _matches_passage_receipt
from lib.contexts.workflows.domain.passage_revision import apply_passage


TARGET = "共有4个红面。"
CONSEQUENCE = "其中3个在红红卡上，概率为3/4。"
RETAIN = "第二种玩法的概率是1/2。"
BEFORE = {"role": "assistant", "reasoning_content": "两种玩法的条件不同。",
          "content": "第一种玩法按面计数。" + TARGET + CONSEQUENCE + RETAIN}
HINT = {"passage": TARGET, "preserve": RETAIN}


def test_focused_document_edit_updates_linked_sentences_without_copying_quotes():
    from lib.contexts.workflows.domain.passage_revision import apply_document_edit, prepare_document_edit

    hint = dict(HINT, turn=2, anchor="按面计数", origin="user")
    current = dict(BEFORE, content=BEFORE["content"].replace(TARGET, TARGET + "\n\n"),
                   reasoning_content="两种玩法的条件不同。共有四个。")
    field, draft, messages, tool = prepare_document_edit("改动依据", {"messages": []}, current, hint)
    assert "A2.2 " + TARGET in messages[-2]["content"]

    def apply(**changes):
        patch = {"edits": [{"ref": key, "new_text": value} for key, value in changes.items()], "notes": ""}
        call = {"function": {"name": "revise_document", "arguments": json.dumps(patch)}}
        turn = {"assistant": {"role": "assistant", "tool_calls": [call]}}
        return apply_document_edit(current, hint, turn, tool, field, draft)

    result = apply(**{"A2.2": "共有3个红面。", "A2.3": "其中2个在红红卡上，概率为2/3。", "R2.2": "共有三个。"})
    assert result["answer"] == "第一种玩法按面计数。共有3个红面。\n\n其中2个在红红卡上，概率为2/3。" + RETAIN
    assert result["reasoning"] == "两种玩法的条件不同。共有三个。"
    for ref in ("A1.2", "A2.4", "R2.9"):
        with pytest.raises(ValueError):
            apply(**{"A2.2": "共有3个红面。", ref: "越界。"})
    with pytest.raises(ValueError, match="passage_target_unchanged"):
        apply(**{"R2.2": "共有三个。"})
    assert apply()["issue"] == "author_deferred" and TARGET in current["content"]


@pytest.mark.parametrize("channel, prefix", [("content", "A"), ("reasoning_content", "R")])
def test_numbered_direct_edit_preserves_the_selected_twin_and_replays_its_offsets(channel, prefix):
    from lib.contexts.review.domain.answer_delivery import review_document
    from lib.contexts.review.domain.guided_review import next_hint
    from lib.contexts.review.domain.reading_commands import decision_command
    from lib.contexts.workflows.domain.dialogue import dialogue_digest
    from lib.contexts.workflows.domain.passage_revision import apply_selected_passage

    before = {**BEFORE, channel: TARGET + "\n\n" + TARGET + RETAIN}
    messages = [{"role": "user", "content": "两种玩法？"}, before]
    turns = review_document(messages)
    args = dict(anchor="U1.1", defect=prefix + "1.2", retain=prefix + "1.1",
                replacement="同一张卡可能有两个红面。", reason="第二句重复。")
    command = decision_command("edit_passage", args, turns, [], original=args)
    details = dict(reading_selection=command["selection"], linked_reading_repair=1,
                   leader_request={"content": json.dumps({"candidate": {"turns": turns}})})
    observed = dict(verdict={"keep": False}, task_notes=[args["reason"]], raw_response=command,
                    focus=command["correction"][0], response_details=details)
    payload = {"messages": messages}
    hint = dict(next_hint("sft", payload, observed, {}, numbered=True), passage=TARGET)
    after, change = apply_selected_passage(before, hint, channel, TARGET, args["replacement"])
    assert after == {**before, channel: TARGET + "\n\n" + args["replacement"] + RETAIN}
    assert (change["start"], change["end"]) == (len(TARGET) + 2, 2 * len(TARGET) + 2)
    edit = dict(field=channel, editor="lead", before=dialogue_digest(before), after=dialogue_digest(after),
                change=change)
    attempt = dict(payload=payload, hint=hint, observation=observed, revision={"passage_edit": edit})
    assert _matches_passage_receipt(attempt, before, after)
    change["start"] = 0
    assert not _matches_passage_receipt(attempt, before, after)
    with pytest.raises(ValueError, match="passage_selection_ambiguous"):
        apply_selected_passage({**before, channel: before[channel] + "。"}, hint, channel, TARGET, args["replacement"])
    assert "selected_span" not in next_hint("sft", payload, observed, {})
    assert "selected_span" not in next_hint("sft", payload, dict(observed, raw_response=None), {}, numbered=True)
    args["defect"] = TARGET
    assert "selected_span" not in next_hint("sft", payload, observed, {}, numbered=True)


def test_reading_author_can_quote_verbatim_after_repair_without_copying_source_addresses():
    from lib.contexts.workflows.domain.dialogue import dialogue_digest
    from lib.contexts.workflows.domain.reading_composition import reading_replacement

    passage = "先看 [MASK]。这里的 10% 与另一个 10% 不同。"
    receipt = {"inline_quotes": 1, "source_sha256": dialogue_digest(passage)}
    assert reading_replacement("“<q>[MASK]</q>”和“<q>另一个 10%</q>”", passage, receipt) == (
        "“[MASK]”和“另一个 10%”")
    for fragment in ("<q>10%</q>", "<q>20%</q>", "<q>这里的 <q>10%</q></q>", "<q>看 [MASK]。这里</q>"):
        with pytest.raises(ValueError):
            reading_replacement(fragment, passage, receipt)
    with pytest.raises(ValueError, match="reading_source_changed"):
        reading_replacement("<q>[MASK]</q>", passage + "。", receipt)


def test_quote_receipt_keeps_a_whole_caption_and_decodes_one_xml_layer_only_when_needed():
    from lib.contexts.workflows.domain.dialogue import dialogue_digest
    from lib.contexts.workflows.domain.reading_composition import (
        compose_passages, index_passage, reading_replacement, reading_tool,
    )

    caption = "Table 7: Computation speed (sentences per second). Higher is better."
    source = caption + "\n\nPredict when x > y."
    legacy = dict(inline_quotes=1, source_sha256=dialogue_digest(source), segmenter="pysbd-0.3.4")
    receipt = dict(legacy, quote_version=2)
    _, catalog = index_passage(source, segmenter=legacy["segmenter"])
    text = f"<q>{caption}</q> 条件是 <q>x &gt; y</q>。"
    tool = reading_tool(drafting=False, indexed=True, author_version=7)
    call = {"name": tool["function"]["name"], "arguments": json.dumps({"reasoning": text, "answer": "严格大于。"})}
    excerpts = {}
    body, _, used = compose_passages({"role": "assistant", "tool_calls": [{"function": call}]},
                                    tool, source, catalog, indexed=True, inline_quotes=True,
                                    excerpts=excerpts, quote_version=2)
    assert body["reasoning"] == reading_replacement(text, source, receipt) == caption + " 条件是 x > y。"
    assert used["reasoning"] == [1, 2, 3]
    assert all(source[s["start"]:s["end"]] == s["text"] for s in excerpts.values())
    with pytest.raises(ValueError, match="reading_split_quote"):
        reading_replacement(text, source, legacy)
    for fragment in ("speed (sentences per second). Higher is better.", source, "x &amp;gt; y", "x &lt; y"):
        with pytest.raises(ValueError):
            reading_replacement(f"<q>{fragment}</q>", source, receipt)
    literal = "x &gt; y 不是 x > y"
    assert reading_replacement("<q>x &gt; y</q>", literal,
                               dict(receipt, source_sha256=dialogue_digest(literal))) == "x &gt; y"
    quoted = 'indirectly “see itself”'
    marker = '<q>indirectly "see itself"</q>'
    assert reading_replacement(marker, quoted, dict(receipt, source_sha256=dialogue_digest(quoted))) == quoted
    ambiguous = quoted + " / " + quoted
    with pytest.raises(ValueError, match="reading_ambiguous_anchor"):
        reading_replacement(marker, ambiguous, dict(receipt, source_sha256=dialogue_digest(ambiguous)))


def test_reading_quote_recovers_only_the_original_continuous_lines():
    from lib.contexts.workflows.domain.dialogue import dialogue_digest
    from lib.contexts.workflows.domain.reading_composition import reading_replacement

    sentence = "On CPU, InferSent is about 65% faster than\r\nSBERT."
    marker = "<q>On CPU, InferSent is about 65% faster than SBERT.</q>"

    def read(text, reference=marker, version=4):
        return reading_replacement(reference, text, dict(inline_quotes=1, quote_version=version,
                                                          source_sha256=dialogue_digest(text)))

    assert read("Table 7\n" + sentence) == sentence
    with pytest.raises(ValueError, match="reading_missing_anchor"):
        read(sentence, version=3)
    with pytest.raises(ValueError, match="reading_ambiguous_anchor"):
        read(sentence + "\n" + sentence.replace("\r\n", "\n"))
    with pytest.raises(ValueError, match="reading_split_quote"):
        read(sentence, marker.replace("SBERT.", "SBERT"))
    with pytest.raises(ValueError, match="reading_split_quote"):
        read(sentence.replace("\r\n", "\n\n"), marker.replace("than ", "than  "))
    with pytest.raises(ValueError, match="reading_missing_anchor"):
        read(sentence, marker.replace("65%", "56%"))


def test_reading_partial_pdf_quote_restores_wrapped_words_but_not_missing_evidence():
    from lib.contexts.workflows.domain.dialogue import dialogue_digest
    from lib.contexts.workflows.domain.reading_composition import reading_replacement

    def read(source, text, version=5):
        policy = dict(inline_quotes=1, quote_version=version, segmenter="pysbd-0.3.4",
                      source_sha256=dialogue_digest(source))
        return reading_replacement(f"<q>{text}</q>", source, policy)

    source = "We used a pre-\ntraining cor-\r\npus of 800M\nwords."
    phrase = "pre-training corpus of 800M words"
    assert read(source, phrase) == "pre-\ntraining cor-\r\npus of 800M\nwords"
    assert read(source, "corpus") == "cor-\r\npus"
    assert read(source, "800M words") == "800M\nwords"
    with pytest.raises(ValueError, match="reading_missing_anchor"):
        read(source, phrase, version=4)
    with pytest.raises(ValueError, match="reading_split_quote"):
        read(source, "800M words", version=4)
    with pytest.raises(ValueError, match="reading_missing_anchor"):
        read("We use pre-training.", "pretraining")
    with pytest.raises(ValueError, match="reading_ambiguous_anchor"):
        read("cor-\npus and corp-\nus", "corpus")
    with pytest.raises(ValueError, match="reading_split_quote"):
        read("They used 800M words.\nWe used more.", "800M words. We used")
    with pytest.raises(ValueError, match="reading_split_quote"):
        read("A  12\nB  13", "12 B")


def test_reading_table_refers_back_to_a_complete_number_in_an_already_quoted_row():
    from lib.contexts.workflows.domain.dialogue import dialogue_digest
    from lib.contexts.workflows.domain.reading_composition import ReadingQuoteConflict, reading_replacement

    row = "InferSent | 137 | 1876"
    source = row + "\nSBERT-base | 44 | 1378"
    text = f"<q>{row}</q>，CPU 为 <q>137</q>"
    receipt = dict(inline_quotes=1, source_sha256=dialogue_digest(source), quote_version=3)
    assert reading_replacement(text, source, receipt) == row + "，CPU 为 137"
    for fragment, passage, version in [(text, source, 2), ("<q>137</q>", source, 3),
                                        (text, source + "\nOther | 137 | 3", 3)]:
        with pytest.raises(ReadingQuoteConflict):
            reading_replacement(fragment, passage, dict(receipt, source_sha256=dialogue_digest(passage),
                                                         quote_version=version))


def test_ambiguous_inline_quote_offers_only_verbatim_choices_the_author_can_resubmit():
    from lib.contexts.workflows.domain.dialogue import dialogue_digest
    from lib.contexts.workflows.domain.reading_composition import ReadingQuoteConflict, reading_replacement

    passage = ("We replace the i-th token with (1) the [MASK] token 80% of the time "
               "(2) a random token 10% of the time (3) the unchanged i-th token 10% of the time.")
    marker = "<q>10% of the time</q>"
    receipt = {"inline_quotes": 1, "source_sha256": dialogue_digest(passage)}
    with pytest.raises(ReadingQuoteConflict, match="reading_ambiguous_anchor") as conflict:
        reading_replacement("其中 " + marker + " 保持原样。", passage, receipt)
    assert conflict.value.marker == marker
    random, unchanged = conflict.value.alternatives
    assert "random token 10% of the time" in random
    assert "unchanged i-th token 10% of the time" in unchanged
    for choice in conflict.value.alternatives:
        assert reading_replacement(f"<q>{choice}</q>", passage, receipt) == choice

    repeated = passage + "\n" + passage
    with pytest.raises(ReadingQuoteConflict) as conflict:
        reading_replacement(marker, repeated, dict(receipt, source_sha256=dialogue_digest(repeated)))
    assert not conflict.value.alternatives


def test_reading_phrase_uses_original_typography_and_cannot_move_or_join_evidence():
    from lib.contexts.workflows.domain.dialogue import dialogue_digest
    from lib.contexts.workflows.domain.reading_composition import reading_replacement

    passage = 'See “the same” or the other. Rates rose.'
    policy = {"author_version": 7, "source_sha256": dialogue_digest(passage)}
    assert reading_replacement('[S1|...“the same”]', passage, policy) == '“the same”'
    assert reading_replacement('[S1|"the same"]', passage, policy) == '“the same”'
    assert reading_replacement('[S1|other] otherwise', passage, policy) == 'other otherwise'
    for bad in ("[S1|other", "[S1|the [S2]]", "[S1|original [2]]"):
        with pytest.raises(ValueError, match="reading_invalid_reference"):
            reading_replacement("[S1] " + bad, passage, policy)
    for phrase in ("the", "same...other", "Rates rose", "the Same", "..."):
        with pytest.raises(ValueError, match="reading_phrase_not_unique"):
            reading_replacement(f"[S1|{phrase}]", passage, policy)
    with pytest.raises(ValueError, match="reading_invalid_reference"):
        reading_replacement('[S1|other]', passage, dict(policy, author_version=3))


def test_reading_excerpts_allow_literal_tokens_but_not_nested_source_controls():
    from lib.contexts.workflows.domain.dialogue import dialogue_digest
    from lib.contexts.workflows.domain.reading_composition import reading_replacement

    passage = 'Replace with [MASK] as in [2]. Literal [S1].'
    policy = {"author_version": 7, "literal_brackets": 1, "source_sha256": dialogue_digest(passage)}
    assert reading_replacement('[S1|with [MASK] as in [2]]', passage, policy) == 'with [MASK] as in [2]'
    with pytest.raises(ValueError, match="reading_phrase_not_unique"):
        reading_replacement('[S1|with [CLS]]', passage, policy)
    for malformed in ('[S2|Literal [S1]]', '[S1|with [MASK]', '[S1|with [[MASK]]]'):
        with pytest.raises(ValueError, match="reading_invalid_reference"):
            reading_replacement(malformed, passage, policy)


def test_academic_quotation_preserves_abbreviations_offsets_and_legacy_numbering():
    from lib.contexts.workflows.domain.dialogue import dialogue_digest
    from lib.contexts.workflows.domain.reading_composition import index_passage, reading_replacement

    sentence = "The objective (classification vs. regression) depends on the dataset."
    passage = "  " + sentence + " See Table 6.\r\n\r\n  " + sentence
    previous = {"source_sha256": dialogue_digest(passage)}
    assert reading_replacement("[S2]", passage, previous) == "regression) depends on the dataset."
    _, catalog = index_passage(passage, segmenter="pysbd-0.3.4")
    assert [q["text"] for q in catalog] == [sentence, "See Table 6.", sentence]
    assert all(passage[q["start"]:q["end"]] == q["text"] for q in catalog)
    current = dict(previous, segmenter="pysbd-0.3.4", catalog_sha256=dialogue_digest(catalog))
    assert reading_replacement("[S2]", passage, current) == "See Table 6."
    with pytest.raises(ValueError, match="reading_catalog_changed"):
        reading_replacement("[S1]", passage, dict(current, catalog_sha256="bad"))


def test_linked_reading_correction_is_atomic_and_replays_only_delegated_text():
    from lib.contexts.review.domain.guided_review import next_hint, parse_guided_submission
    from lib.prompts.workflow_goal_review import reading_review_practice_v3
    raw = next(decision for case, decision in reading_review_practice_v3()
               if "北站" in case and decision["action"] == "repair")
    raw["correction"][0]["defect_note"] = ""
    observation = {**parse_guided_submission(raw, goal=True), "raw_response": raw,
                   "response_details": {"linked_reading_repair": 1}}
    before = {"role": "assistant", "reasoning_content": "记录只有晴天。因而任何天气都只用六分钟。",
              "content": "晴天平均六分钟。雨天也保证六分钟。"}
    payload = {"messages": [{"role": "user", "content": "北站只测了晴天，平均耗时六分钟。雨天也一样吗？"}, before]}
    hint = next_hint("sft", payload, observation, {})
    hint["passage"] = observation["focus"]["defect"]
    assert set(hint["related"]) == {"R1.2"}
    patch = {"action": "replace", "reason": "",
             "replacements": {"primary": "雨天耗时未知。", "R1.2": "不能外推到雨天。"}}
    fn = {"name": "revise_reading", "arguments": json.dumps(patch)}
    turn = {"assistant": {"role": "assistant", "tool_calls": [{"function": fn}]}}
    edited = apply_passage(before, hint, "content", turn)
    after = {"role": "assistant", "reasoning_content": "记录只有晴天。不能外推到雨天。",
             "content": "晴天平均六分钟。雨天耗时未知。"}
    attempt = {"hint": hint, "observation": observation, "payload": payload, "revision": edited}
    assert edited["passage_edit"]["field"] == "reasoning_content"
    assert _matches_passage_receipt(attempt, before, after)
    assert not _matches_passage_receipt(attempt, before, {**after, "reasoning_content": before["reasoning_content"]})
    fn["arguments"] = json.dumps({"action": "replace", "reason": "", "primary": "雨天耗时未知。",
                                  "R1_2": "不能外推到雨天。"})
    assert apply_passage(before, hint, "content", turn, flat=True) == edited
    note = "实测样本数量还需核实。"
    fn["arguments"] = json.dumps({**json.loads(fn["arguments"]), "reason": note})
    assert apply_passage(before, hint, "content", turn, flat=True) == edited
    reported = apply_passage(before, hint, "content", turn, flat=True, report_observation=True)
    assert reported.pop("author_observation") == {"source": "author", "status": "unverified", "note": note}
    assert reported == edited
    fn["arguments"] = json.dumps({**patch, "replacements": json.dumps(patch["replacements"])})
    with pytest.raises(ValueError, match="invalid_schema"):
        apply_passage(before, hint, "content", turn, flat=True)
    del patch["replacements"]["R1.2"]
    fn["arguments"] = json.dumps(patch)
    with pytest.raises(ValueError, match="invalid_schema"):
        apply_passage(before, hint, "content", turn)
    raw["correction"][0]["defect_note"] = None
    assert parse_guided_submission(raw, goal=True)["focus"] == observation["focus"]
    raw["correction"][0]["defect_note"] = "替换整篇"
    with pytest.raises(ValueError, match="invalid_goal_decision"):
        parse_guided_submission(raw, goal=True)


def test_reading_author_can_remove_only_the_assigned_answer_block_and_keep_the_derivation():
    kept, heading, explanation = "每小时三单。", "复核细节：", "总量除以小时数。"
    before = {"role": "assistant", "content": kept + "\n\n" + heading + "\n" + explanation,
              "reasoning_content": "六单除以两小时。"}
    hint = {"turn": 1, "passage": heading, "preserve": kept,
            "related": {"A1.3": {"field": "answer", "text": explanation}}}
    correction = {"turn": 1, "defect": heading, "retain": kept, "also_repair": ["A1.3"]}
    observed = {"focus": correction, "raw_response": {"correction": [correction]},
                "response_details": {"linked_reading_repair": 1}}
    patch = {"action": "replace", "primary": "", "reason": "只交付用户要的那一句。"}

    def submit(current, assignment, enable=True, **changes):
        field = next(iter(assignment["related"])).replace(".", "_")
        fn = {"name": "revise_reading", "arguments": json.dumps({**patch, field: "", **changes})}
        turn = {"assistant": {"role": "assistant", "tool_calls": [{"function": fn}]}}
        return apply_passage(current, assignment, "content", turn, flat=True,
                             report_observation=True, allow_answer_omission=enable)

    edited = submit(before, hint)
    assert edited["reasoning"] == before["reasoning_content"] and edited["answer"].strip() == kept
    after = {**before, "content": edited["answer"]}
    attempt = {"hint": hint, "observation": observed, "revision": edited,
               "payload": {"messages": [{"role": "user", "content": "只交付一句话。"}, before]}}
    assert _matches_passage_receipt(attempt, before, after)
    assert not _matches_passage_receipt({**attempt, "revision": {"passage_edit": edited["passage_edit"]}},
                                        before, after)
    for options in ({"enable": False}, {"reason": ""}, {"A1_3": " "}, {"A1_3": "改写另一句。"}):
        with pytest.raises(ValueError):
            submit(before, hint, **options)
    with pytest.raises(ValueError, match="passage_omission_unbound"):
        submit(before, {**hint, "related": {"R1.1": {"field": "reasoning", "text": before["reasoning_content"]}}})
    with pytest.raises(ValueError, match="passage_omission_unbound"):
        submit({**before, "content": kept + heading + "\n还需保留的限制。" + explanation},
               {**hint, "related": {"A1.4": hint["related"]["A1.3"]}})


def test_same_claim_in_both_fields_is_disambiguated_by_authorized_reference():
    from functools import partial
    from lib.contexts.workflows.domain.dialogue import dialogue_digest
    from lib.contexts.workflows.domain.reading_composition import reading_replacement
    current = {**BEFORE, "reasoning_content": "按题意统计。" + TARGET}
    hint = {**HINT, "related": {"R1.2": {"field": "reasoning", "text": TARGET}}}
    source = "三面为红。其他面是白色。"
    render = partial(reading_replacement, passage=source, composition={"source_sha256": dialogue_digest(source)})
    patch = {"action": "replace", "reason": "", "replacements": {"primary": "共有3个红面。", "R1.2": "题中说“[S1]”"}}
    fn = {"name": "revise_reading", "arguments": json.dumps(patch)}
    turn = {"assistant": {"role": "assistant", "tool_calls": [{"function": fn}]}}
    edited = apply_passage(current, hint, "content", turn, render=render)
    assert edited["reasoning"] == "按题意统计。题中说“三面为红。”"
    assert edited["answer"] == current["content"].replace(TARGET, "共有3个红面。")
    # Explicitly selecting R1.2 twice must never give the author permission to edit the answer.
    with pytest.raises(ValueError, match="passage_selection_ambiguous"):
        apply_passage(current, {**hint, "primary_field": "reasoning_content"}, "content", turn, render=render)
    patch["replacements"]["R1.2"] = "[S99]"
    fn["arguments"] = json.dumps(patch)
    with pytest.raises(ValueError, match="reading_unknown_quote"):
        apply_passage(current, hint, "content", turn, render=render)


def test_linked_scope_reports_both_rejected_sentences_without_applying_the_reasoning_change():
    from unittest.mock import Mock

    from lib.contexts.review.domain.guided_review import returned_reading_scope
    from lib.contexts.workflows.application.optimize_native_sft import OptimizeNativeSft

    retained = "不一致，而且方向相反。"
    target = "删一个词最终表现更差，原因正是均匀性增益更小。"
    related = "只看一项会选出相反的方法。"
    cause = "因为均匀性增益更小，最终表现更差。"
    answer = retained + target + related
    reasoning = "先比较两项指标。" + cause
    current = {"role": "assistant", "content": answer, "reasoning_content": reasoning}
    hint = {"turn": 1, "passage": target, "preserve": retained, "origin": "user",
            "anchor": "eventually underperforms unsupervised SimCSE.",
            "related": {"R1.2": {"field": "reasoning", "text": cause},
                        "A1.3": {"field": "answer", "text": related}}}
    patch = {"action": "replace", "primary": retained + "删一个词最终表现更差，文中未断言原因。",
             "R1_2": "原文并列报告两件事，未断言因果。", "A1_3": related, "reason": ""}
    port = Mock()
    port.edit_passage.return_value = {"assistant": {"role": "assistant", "tool_calls": [{"function": {
        "name": "revise_reading", "arguments": json.dumps(patch)}}]}}
    author = {"native_generation": {"author_session": {"messages": []}, "reading_composition": {"version": 2}},
              "qa_contract": {"visible_context": hint["anchor"]}}
    reading = {"linked_author": "按选区修改。", "linked_repair": 1, "linked_format": 2}
    goal = {"preservation": {}, "reading_composition": reading}
    optimizer = OptimizeNativeSft(port, {"production_lead": {"goal": goal}}, "offline")
    assert optimizer._edit_passage("legacy", author, current, hint) == {
        "issue": "passage_revision_unavailable", "reason": "knowledge_reasoning_editor_unchanged_edit"}
    reading["linked_scope_return"] = 1
    revision = optimizer._edit_passage("new", author, current, hint)
    assert set(revision) == {"issue", "reason", "conflicts"}
    assert revision["issue"] == "linked_passage_scope_conflict"
    assert revision["conflicts"] == [{"ref": "A1.2", "code": "duplicate_retain"},
                                     {"ref": "A1.3", "code": "unchanged"}]
    assert all(item["ref"] in revision["reason"] for item in revision["conflicts"])
    assert current == {"role": "assistant", "content": answer, "reasoning_content": reasoning}
    details = {"reading_editor_version": 2, "leader_turns": [{"role": "assistant"}], "linked_reading_repair": 1}
    attempt = {"observation": {"action": "repair", "response_details": details}, "hint": hint, "revision": revision}
    assert returned_reading_scope(attempt)
    assert not returned_reading_scope({**attempt, "hint": {**hint, "related": {}}})


def test_linked_duplicate_requires_a_whole_protected_sentence_at_the_adjoining_edge():
    from lib.contexts.workflows.domain.passage_revision import LinkedPassageScopeConflict, apply_linked_passages

    hint = {**HINT, "turn": 1, "related": {"A1.3": {"field": "answer", "text": CONSEQUENCE}}}
    changes = {"primary": "共有3个红面。", "A1.3": "其中2个在红红卡上，概率为2/3。"}
    with pytest.raises(LinkedPassageScopeConflict) as rejected:
        apply_linked_passages(BEFORE, hint, {**changes, "A1.3": changes["A1.3"] + RETAIN}, linked_scope_return=True)
    assert rejected.value.conflicts == [{"ref": "A1.3", "code": "duplicate_retain"}]
    # A mention away from the join, or an adjacent common substring, is not a duplicated sentence.
    for preserve, change in ((RETAIN, RETAIN + changes["A1.3"]), ("第二种玩法", "再比较第二种玩法")):
        updated, _ = apply_linked_passages(BEFORE, {**hint, "preserve": preserve}, {**changes, "A1.3": change},
                                           linked_scope_return=True)
        assert updated["content"].endswith(change + RETAIN)
    with pytest.raises(ValueError, match="passage_retained_text_changed"):
        apply_linked_passages(BEFORE, {**hint, "preserve": TARGET}, {**changes, "A1.3": CONSEQUENCE},
                              linked_scope_return=True)


def proposed_edit(original):
    patch = {"action": "replace", "reason": "", "expanded_original": original,
             "replacement": "共有3个红面。其中2个在红红卡上，概率为2/3。"}
    return {"assistant": {"role": "assistant", "tool_calls": [{"function": {
        "name": "replace_passage", "arguments": json.dumps(patch)}}]}}


def test_empty_patch_removes_only_selected_duplicate_and_tool_separator():
    selected = "</parameter>\n<parameter=replacement>\n" + RETAIN
    before = {**BEFORE, "reasoning_content": "两种玩法不同。" + RETAIN + "\n" + selected}
    hint = {"passage": selected, "preserve": RETAIN}
    turn = proposed_edit("")
    function = turn["assistant"]["tool_calls"][0]["function"]
    function["arguments"] = json.dumps({**json.loads(function["arguments"]), "replacement": ""})
    revision = apply_passage(before, hint, "reasoning_content", turn, allow_expansion=True)
    assert revision["reasoning"] == "两种玩法不同。" + RETAIN + "\n"
    attempt = {"revision": revision, "hint": hint, "observation": {"focus": {"defect": selected, "retain": RETAIN}}}
    assert _matches_passage_receipt(attempt, before, {**before, "reasoning_content": revision["reasoning"]})
    with pytest.raises(ValueError, match="passage_omission_not_duplicate"):
        apply_passage(BEFORE, {"passage": CONSEQUENCE + RETAIN, "preserve": RETAIN},
                      "content", turn, allow_expansion=True)


def test_adjacent_consequence_is_replayed_against_the_reviewed_target():
    turn = proposed_edit(TARGET + CONSEQUENCE)
    with pytest.raises(ValueError, match="invalid_schema"):
        apply_passage(BEFORE, HINT, "content", turn)
    revision = apply_passage(BEFORE, HINT, "content", turn, allow_expansion=True)
    assert revision["answer"] == "第一种玩法按面计数。共有3个红面。其中2个在红红卡上，概率为2/3。" + RETAIN
    assert revision["reasoning"] == BEFORE["reasoning_content"]
    after = {**BEFORE, "content": revision["answer"]}
    attempt = {"revision": revision, "hint": HINT,
               "observation": {"focus": {"defect": TARGET, "retain": RETAIN}}}
    assert _matches_passage_receipt(attempt, BEFORE, after)
    del revision["passage_edit"]["expanded_from"]
    assert not _matches_passage_receipt(attempt, BEFORE, after)


def test_empty_extra_form_field_cannot_add_edit_instructions():
    turn = proposed_edit(TARGET + CONSEQUENCE)
    function = turn["assistant"]["tool_calls"][0]["function"]
    fields = json.loads(function["arguments"])
    function["arguments"] = json.dumps({**fields, "replacement_note": ""})
    assert apply_passage(BEFORE, HINT, "content", turn, allow_expansion=True)["answer"].endswith(RETAIN)
    function["arguments"] = json.dumps({**fields, "replacement_note": "另改一处"})
    with pytest.raises(ValueError, match="invalid_schema"):
        apply_passage(BEFORE, HINT, "content", turn, allow_expansion=True)


@pytest.mark.parametrize("original", [
    CONSEQUENCE, TARGET + "改写过的相邻句。", TARGET + CONSEQUENCE + RETAIN[:3], BEFORE["content"],
])
def test_expansion_cannot_move_the_selection_or_consume_protected_text(original):
    # The protected sentence also survives in a second channel, masking partial loss.
    current = {**BEFORE, "reasoning_content": RETAIN}
    with pytest.raises(ValueError, match="passage_expansion_unbound|passage_retained_text_changed"):
        apply_passage(current, HINT, "content", proposed_edit(original), allow_expansion=True)
