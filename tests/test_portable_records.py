"""Native workflow rows stay independent of any one upload schema."""
from copy import deepcopy
import json

import pytest

from lib.contexts.datasets.domain.portable_records import for_training, to_portable
from lib.contexts.datasets.domain.training_control import TRAINING_CONTROL_SCHEMA
from lib.contexts.workflows.domain.dialogue_style_context import (
    ALL_CONTEXT_TYPES, context_system_message, freeze_catalog,
)
from lib.contexts.workflows.domain.public_experience import with_public_experience
from lib.contexts.workflows.domain.review_guidance import prepare_review_guidance
from lib.domain.reasoning_depth import reasoning_depth_control_message


USER = {"role": "user", "content": "  问题\r\n"}
ANSWER = {"role": "assistant", "content": "  答案\n", "reasoning_content": "\n推理\n\n第二段  "}
BUSINESS = {"role": "system", "content": "按合同原文答复。"}
PRINCIPLES = with_public_experience([], "工作原则")[0]


def test_cpt_and_gsm8k_retain_whitespace_and_answer_delimiters():
    text = "  正文\r\n\r\n 保留空格。\n"
    cpt = to_portable("cpt", {"text": text}, record_id="cpt-1")
    assert cpt == {"id": "cpt-1", "source_target": "cpt", "type": "cpt", "text": text}
    assert for_training(cpt) == cpt
    answer = " 2+2=<<2+2=4>>4.\n#### 4\n"
    row = to_portable("gsm8k", {"question": USER["content"], "answer": answer}, record_id="math")
    assert row == {"id": "math", "source_target": "gsm8k", "type": "sft",
                   "messages": [USER, {"role": "assistant", "content": answer}]}


def test_cot_preserves_parts_and_all_prior_turns_without_reannotation():
    prompt = [BUSINESS, USER, ANSWER, USER]
    parts = ["  第一段\n\n第二段  ", "\n<reason-strength>深</reason-strength>\r\n"]
    source = {"question": prompt, "reasoning": parts, "answer": " 答复\n",
              "control_text_node": "cot", "control_text_config": {"schema": "test"}}
    row = to_portable("cot", source, record_id="cot-1")
    assert row["messages"] == [*prompt, {"role": "assistant", "content": " 答复\n",
                                        "reasoning_content": "\n\n".join(parts)}]
    assert row["metadata"] == {"control_text_node": "cot", "control_text_config": {"schema": "test"},
                               "reasoning_part_lengths": list(map(len, parts))}


def test_multiturn_training_view_removes_only_complete_generated_messages_and_reindexes_controls():
    catalog = freeze_catalog({t: {"label": t, "description": t, "content": t} for t in ALL_CONTEXT_TYPES})
    context, _ = context_system_message(
        {"dialogue_style_context_version": 1, "dialogue_style_context_catalog": catalog}, ["iterative"])
    note, _ = prepare_review_guidance(
        {"messages": [USER], "tools": [], "request_options": {}, "stage": "sft",
         "role": "generation", "author": "teacher"}, ANSWER, [{"quote": "答案", "issue": "核对"}])
    controlled = {**ANSWER, "control_text_node": "sft", "control_text_config": {"rules": ["abc"]}}
    source = {
        "messages": [PRINCIPLES, BUSINESS, reasoning_depth_control_message("deep"), USER, context,
                     ANSWER, USER, BUSINESS, note, controlled],
        "training_control": {"schema": TRAINING_CONTROL_SCHEMA, "by_message": {"5": "low", "9": "high"}},
    }
    original = deepcopy(source)
    row = to_portable("multiturn", source, record_id="multi-1")
    saved = deepcopy(row)
    assert row["messages"] == [*source["messages"][:-1], ANSWER]
    assert for_training(row, system_policy="preserve") == row
    train = for_training(row)
    assert train["messages"] == [BUSINESS, USER, ANSWER, USER, BUSINESS, ANSWER]
    assert train["metadata"]["training_control"]["by_message"] == {"2": "low", "5": "high"}
    controls = train["metadata"]["message_controls"]["messages"]
    assert controls == {"5": {"control_text_node": "sft", "control_text_config": {"rules": ["abc"]}}}
    controls["5"]["control_text_config"]["rules"].clear()
    train["messages"][0]["content"] = ""
    assert row == saved
    assert source == original
    assert for_training(saved) == for_training(for_training(saved))


def test_unknown_system_prompts_and_quoted_wrappers_are_literal():
    wrapped = PRINCIPLES["content"]
    systems = [wrapped + "\nBusiness policy", "Quote " + wrapped, wrapped + "\n" + wrapped,
               "<working_principles>custom</working_principles>", "要注意 / Things to consider:\n自定义",
               "<dialogue_style_context>\n</dialogue_style_context>",
               "<dialogue_style_context>\n{}\nnotes\n</dialogue_style_context>",
               reasoning_depth_control_message("deep")["content"].replace("深入", "自定义")]
    messages = [{"role": "system", "content": text} for text in systems]
    messages += [{**PRINCIPLES, "name": "business"}, {**PRINCIPLES, "role": "user"},
                 {**PRINCIPLES, "role": "assistant", "reasoning_content": wrapped}]
    row = to_portable("sft", {"messages": messages}, record_id="literal")
    assert for_training(row)["messages"] == messages
    with pytest.raises(ValueError, match="portable_invalid_system_policy"):
        for_training(row, system_policy="remove_everything")


@pytest.mark.parametrize("metadata", [None, {"training_control": None}, {"message_controls": {"messages": []}}])
def test_imported_bundle_with_invalid_turn_metadata_fails_explicitly(metadata):
    with pytest.raises(ValueError, match="portable_invalid_metadata"):
        for_training({"type": "sft", "messages": [PRINCIPLES, USER, ANSWER], "metadata": metadata})


def test_sft_preserves_image_bindings_and_canonicalizes_reasoning_aliases():
    image = "images/" + "a" * 64 + ".png"
    source = {"messages": [{"role": "user", "content": "<image>\n看图。"},
                           {"role": "assistant", "content": "图。", "thinking": "  原文\n"}], "images": [image]}
    row = to_portable("sft", source, record_id="visual")
    assert row["messages"][-1] == {"role": "assistant", "content": "图。", "reasoning_content": "  原文\n"}
    assert row["images"] == [image]
    row["images"].clear()
    assert source["images"] == [image]
    with pytest.raises(ValueError, match="training_image_placeholder_mismatch"):
        to_portable("sft", {**source, "images": []}, record_id="visual")


def test_agent_keeps_native_tool_protocol_and_arguments_in_a_separate_copy():
    call = {"id": "a", "type": "function", "function": {"name": "add", "arguments": '{ "x": 2 }'}}
    source = {"messages": [USER, {"role": "assistant", "tool_calls": [call], "reasoning": " 先算 "},
                           {"role": "tool", "content": " 4 ", "tool_call_id": "a"}, ANSWER],
              "tools": [{"type": "function", "function": {"name": "add"}}]}
    saved = deepcopy(source)
    row = to_portable("agent", source, record_id="agent")
    assert row["messages"][1] == {"role": "assistant", "content": "", "tool_calls": [call],
                                 "reasoning_content": " 先算 "}
    assert row["messages"][2:] == source["messages"][2:]
    assert row["tools"] == source["tools"]
    row["tools"].clear()
    row["messages"][1]["tool_calls"][0]["function"].clear()
    assert source == saved


@pytest.mark.parametrize("target", ["dpo", "orpo"])
def test_preference_uses_an_explicit_prompt_and_keeps_reasoning_on_both_sides(target):
    source = {"prompt": [PRINCIPLES, BUSINESS, USER, ANSWER, USER],
              "chosen": [ANSWER], "rejected": [{"role": "assistant", "content": "乙", "thinking": "另解"}]}
    row = to_portable(target, source, record_id="pair")
    assert row["type"] == "preference" and row["source_target"] == target
    assert row["messages"] == source["prompt"]
    assert for_training(row)["messages"] == source["prompt"][1:]
    assert row["chosen"] == [ANSWER]
    assert row["rejected"] == [{"role": "assistant", "content": "乙", "reasoning_content": "另解"}]


def test_visual_dpo_allows_images_only_on_the_shared_user_prompt():
    image = "images/" + "a" * 64 + ".png"
    pair = {"prompt": [{**USER, "content": "<image>看图。"}], "images": [image], "chosen": [ANSWER], "rejected": "乙"}
    assert to_portable("dpo", pair, record_id="pair")["images"] == [image]
    for invalid in ({"images": []}, {"chosen": [{**ANSWER, "content": "<image>"}]}, {"rejected": "<image>乙"}):
        with pytest.raises(ValueError, match="training_image_placeholder_mismatch"):
            to_portable("dpo", {**pair, **invalid}, record_id="pair")
    with pytest.raises(ValueError, match="portable_unsupported_record"):
        to_portable("orpo", pair, record_id="pair")


def test_rlaif_uses_explicit_ranks_instead_of_array_order():
    other = {**ANSWER, "content": "另一答案", "reasoning_content": "另一推理"}
    responses = [
        {"preference_rank": 2, "score": 2, "dimensions": {"correctness": 2},
         "feedback": "说明甲", "response": [other]},
        {"preference_rank": 1, "score": 5, "feedback": "说明乙", "response": [ANSWER]},
    ]
    row = to_portable("rlaif", {"prompt": " 问 ", "responses": responses, "criterion": "correctness"},
                      record_id="feedback")
    assert row["chosen"] == [ANSWER] and row["rejected"] == [other]
    assert row["messages"] == [{"role": "user", "content": " 问 "}]
    assert row["metadata"] == {"criterion": "correctness",
                               "responses": [{k: v for k, v in r.items() if k != "response"} for r in responses]}
    assert "说明" not in json.dumps(row["messages"] + row["chosen"] + row["rejected"], ensure_ascii=False)


@pytest.mark.parametrize("responses", [
    [], [{"response": "a"}, {"response": "b"}],
    [{"preference_rank": True, "response": "a"}, {"preference_rank": 2, "response": "b"}],
    [{"preference_rank": 1, "response": "a"}, {"preference_rank": 1, "response": "b"}],
    [{"preference_rank": 1, "response": "a", "score": 2}, {"preference_rank": 2, "response": "b", "score": 5}],
    [{"preference_rank": i, "response": str(i)} for i in (1, 2, 3)],
])
def test_rlaif_never_guesses_a_label(responses):
    with pytest.raises(ValueError, match="rlaif"):
        to_portable("rlaif", {"prompt": "q", "criterion": "correctness", "responses": responses}, record_id="r")


@pytest.mark.parametrize("target,source", [
    ("extra", {"text": "a"}),
    ("agent_negative", {"messages": [USER, ANSWER]}),
    ("agent", {"messages": [USER, {"role": "tool", "content": "a", "tool_call_id": "x"}, ANSWER]}),
    ("sft", {"messages": [USER, ANSWER], "training_target_file": "training-targets.jsonl"}),
    ("sft", {"messages": [USER, ANSWER], "verification": {"raw": "audit"}}),
    ("sft", {"messages": [USER, {**ANSWER, "thinking": "conflicting"}]}),
    ("sft", {"messages": [USER, {**ANSWER, "content": [{"type": "text", "text": "text"}]}]}),
    ("sft", {"messages": [USER]}),
    ("sft", {"messages": [ANSWER]}),
    ("cpt", {"text": " "}),
    ("cot", {"question": "Q", "reasoning": ["a", None], "answer": "A"}),
    ("dpo", {"prompt": "Q", "chosen": "same", "rejected": " same "}),
    ("orpo", {"prompt": [USER], "chosen": [USER, ANSWER], "rejected": "B"}),
])
def test_unsupported_input_fails_with_a_stable_code(target, source):
    with pytest.raises(ValueError, match="^[a-z_]+$"):
        to_portable(target, source, record_id="bad")
