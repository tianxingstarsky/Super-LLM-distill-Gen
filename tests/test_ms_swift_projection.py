"""Check native ms-swift examples, including tool ordering and preference history."""
from copy import deepcopy
import json

import pytest

from lib.contexts.datasets.domain.ms_swift import project_ms_swift
from lib.contexts.datasets.domain.portable_records import for_training, to_portable


SYSTEM = {"role": "system", "content": "简洁回答"}
USER = {"role": "user", "content": "读数是什么？"}
ANSWER = {"role": "assistant", "content": "2 和 8。"}
OTHER = {"role": "assistant", "content": "没有读数。", "reasoning_content": "未找到。"}
IMAGE = "images/" + "a" * 64 + ".png"


def test_cot_keeps_every_turn_in_one_row_without_metadata():
    source = {"question": [SYSTEM, USER, {**ANSWER, "thinking": "读图。"}, {"role": "user", "content": "和呢？"}],
              "reasoning": ["先读。", "再相加。"], "answer": " 10。\n"}
    row = for_training(to_portable("cot", source, record_id="cot"))
    original = deepcopy(row)
    result, = project_ms_swift(row)
    assert result == {"kind": "text", "images": [], "record": {"messages": [
        SYSTEM, USER, {"role": "assistant", "content": "<think>\n读图。\n</think>\n\n2 和 8。"},
        source["question"][-1], {"role": "assistant", "content": "<think>\n先读。\n\n再相加。\n</think>\n\n 10。\n"},
    ]}}
    plain, = project_ms_swift(row, reasoning="answer_only")
    assert plain["record"]["messages"] == [
        SYSTEM, USER, ANSWER, source["question"][-1], {"role": "assistant", "content": source["answer"]},
    ]
    assert row == original


def test_cpt_uses_one_assistant_and_keeps_whitespace():
    row = {"type": "cpt", "metadata": {"id": 2}, "text": "  文档首行\r\n\n末行。\n"}
    assert project_ms_swift(row) == [{"kind": "cpt", "images": [], "record": {
        "messages": [{"role": "assistant", "content": row["text"]}],
    }}]


def test_vision_keeps_order_and_repeated_files_in_later_turns():
    images = [IMAGE, "images/" + "b" * 64 + ".webp", IMAGE]
    turns = [SYSTEM, {"role": "user", "content": "<image>\n图一<image>"}, ANSWER,
             {"role": "user", "content": "再看 <image>"}, ANSWER]
    result, = project_ms_swift({"type": "sft", "messages": turns, "images": images})
    assert result == {"kind": "vision", "images": images, "record": {"messages": turns, "images": images}}
    result["record"]["images"].clear()
    assert result["images"] == images == [IMAGE, "images/" + "b" * 64 + ".webp", IMAGE]


def _agent():
    return {"type": "sft", "tools": [{"name": "read", "description": "读取", "input_schema": {
        "type": "object", "properties": {"key": {"type": "string"}}, "required": ["key"],
    }}], "messages": [
        USER, {"role": "assistant", "content": "", "reasoning_content": "先读取。", "toolCalls": [
            {"id": "a", "name": "read", "input": {"key": "甲"}},
            {"id": "b", "type": "function", "function": {"name": "read", "arguments": '{"key":"乙"}'}},
        ]},
        {"role": "tool", "tool_call_id": "b", "name": "read", "content": " 乙为8。\n"},
        {"role": "tool", "toolCallId": "a", "content": '{ "甲": 2 }'},
        {**ANSWER, "reasoning_content": "比较。"},
    ]}


@pytest.mark.parametrize("vision", [True, False])
def test_agent_reorders_parallel_results_and_preserves_json_and_pre_call_reasoning(vision):
    row = _agent()
    if vision:
        row.update(images=[IMAGE])
        row["messages"][0] = {"role": "user", "content": "<image>读取"}
    original = deepcopy(row)
    item, = project_ms_swift(row)
    assert item["kind"] == ("vision" if vision else "tools")
    assert item["images"] == item["record"].get("images", []) == row.get("images", [])
    assert json.loads(item["record"]["tools"]) == [{"type": "function", "function": {
        "name": "read", "description": "读取", "parameters": row["tools"][0]["input_schema"],
    }}]
    turns = item["record"]["messages"]
    assert [m["role"] for m in turns] == [
        "user", "assistant", "tool_call", "tool_call", "tool_response", "tool_response", "assistant",
    ]
    assert turns[1]["content"] == "<think>\n先读取。\n</think>\n\n"
    assert [json.loads(m["content"]) for m in turns[2:4]] == [
        {"name": "read", "arguments": {"key": "甲"}}, {"name": "read", "arguments": {"key": "乙"}},
    ]
    assert turns[4] == {"role": "tool_response", "name": "read", "content": '{ "甲": 2 }'}
    assert json.loads(turns[5]["content"]) == " 乙为8。\n"
    assert turns[-1]["content"] == "<think>\n比较。\n</think>\n\n2 和 8。"
    plain, = project_ms_swift(row, reasoning="answer_only")
    assert plain["record"]["messages"] == [turns[0], *turns[2:6], ANSWER]
    assert row == original


@pytest.mark.parametrize("raw,expected", [("NaN", '"NaN"'), ('{"x":1e500}', '{"x":1e500}')])
def test_agent_keeps_call_preambles_and_distinguishes_free_text_from_json(raw, expected):
    row = _agent()
    row["messages"][1]["content"] = "我来读取。"
    row["messages"][2]["content"] = raw
    result, = project_ms_swift(row, reasoning="answer_only")
    turns = result["record"]["messages"]
    assert turns[1] == {"role": "assistant", "content": "我来读取。"}
    assert turns[5]["content"] == expected


def test_preference_keeps_context_and_both_thinking_traces_with_uniform_rejected_list():
    context = [SYSTEM, USER, {**ANSWER, "reasoning_content": "读图。"}, USER]
    pair = {"prompt": context, "chosen": [{**ANSWER, "reasoning_content": "确认。"}], "rejected": [OTHER]}
    row = for_training(to_portable("dpo", pair, record_id="pair"))
    result, = project_ms_swift(row)
    assert result == {"kind": "dpo", "images": [], "record": {
        "messages": [SYSTEM, USER, {"role": "assistant", "content": "<think>\n读图。\n</think>\n\n2 和 8。"},
                     USER, {"role": "assistant", "content": "<think>\n确认。\n</think>\n\n2 和 8。"}],
        "rejected_response": [{"role": "assistant", "content": "<think>\n未找到。\n</think>\n\n没有读数。"}],
    }}
    plain, = project_ms_swift(row, reasoning="answer_only")
    assert plain["record"] == {"messages": [SYSTEM, USER, ANSWER, USER, ANSWER],
                               "rejected_response": [{"role": "assistant", "content": OTHER["content"]}]}


def test_preference_replays_the_entire_last_tool_round_and_shares_image_dependencies():
    row = _agent()
    row.update(type="preference", images=[IMAGE], chosen=[row["messages"].pop()], rejected=[OTHER])
    row["messages"][:1] = [SYSTEM, USER, ANSWER, {"role": "user", "content": "<image>确认？"}]
    original = deepcopy(row)
    result, = project_ms_swift(row)
    record = result["record"]
    assert result["kind"] == "dpo" and result["images"] == record["images"] == [IMAGE]
    assert json.loads(record["tools"])[0]["function"]["name"] == "read"
    assert record["rejected_response"][:-1] == record["messages"][4:-1]
    assert record["rejected_response"][-1]["content"].endswith(OTHER["content"])
    assert [m["role"] for m in record["rejected_response"]] == [
        "assistant", "tool_call", "tool_call", "tool_response", "tool_response", "assistant",
    ]
    assert row == original


@pytest.mark.parametrize("change,reason", [
    (lambda row: row.pop("tools"), "undefined_tool"),
    (lambda row: row["tools"][0].update(extra=True), "unsupported_tool_field"),
    (lambda row: row["messages"][1]["toolCalls"][0].update(extra=True), "unsupported_tool_call_field"),
    (lambda row: row["messages"][1]["toolCalls"][0].update(input={}), "missing_tool_arguments"),
    (lambda row: row["messages"][1]["toolCalls"][0].update(id="b"), "duplicate_tool_call_id"),
    (lambda row: row["messages"][1]["toolCalls"][0].update(input={"key": "<image>"}), "invalid_image_position"),
    (lambda row: row["messages"][2].pop("tool_call_id"), "tool_call_id_required"),
    (lambda row: row["messages"][2].update(tool_call_id="x"), "orphan_tool_result"),
    (lambda row: row["messages"][2].update(isError=True), "unsupported_tool_result"),
    (lambda row: row["messages"][2].update(content=""), "empty_tool_result"),
    (lambda row: row["messages"].pop(2), "unclosed_tool_call"),
])
def test_invalid_tool_data_cannot_disappear_in_projection(change, reason):
    row = _agent()
    change(row)
    with pytest.raises(ValueError, match=f"^swift_{reason}$"):
        project_ms_swift(row)


@pytest.mark.parametrize("row,reason", [
    ({"type": "rl"}, "unsupported_record_type"),
    ({"type": "cpt", "text": " "}, "text_required"),
    ({"type": "cpt", "text": "x", "images": [IMAGE]}, "unsupported_record_field"),
    ({"type": "sft", "messages": [USER, ANSWER], "images": ["../a.png"]}, "invalid_image_reference"),
    ({"type": "sft", "messages": [USER, ANSWER], "images": [IMAGE]}, "image_placeholder_mismatch"),
    ({"type": "sft", "messages": [USER, SYSTEM, ANSWER]}, "invalid_system_position"),
    ({"type": "sft", "messages": [USER, USER, ANSWER]}, "invalid_message_order"),
    ({"type": "sft", "messages": [USER, {**ANSWER, "weight": 0}]}, "unsupported_message_field"),
    ({"type": "sft", "messages": [USER, {**ANSWER, "content": "<think>旧</think>答"}]}, "ambiguous_thinking_tags"),
    ({"type": "sft", "messages": [USER, {**ANSWER, "reasoning_content": "<image>"}]}, "invalid_image_position"),
    ({"type": "sft", "messages": [{**USER, "content": "<video>读数"}, ANSWER]}, "unsupported_media"),
    ({"type": "preference", "messages": [USER], "chosen": [ANSWER, ANSWER]}, "single_preference_answer_required"),
    ({"type": "preference", "messages": [USER], "chosen": [ANSWER], "rejected": [ANSWER]},
     "preference_answers_must_differ"),
])
def test_invalid_records_have_stable_codes(row, reason):
    with pytest.raises(ValueError, match=f"^swift_{reason}$"):
        project_ms_swift(row)


def test_unknown_reasoning_mode_never_discards_thoughts():
    with pytest.raises(ValueError, match="^swift_invalid_reasoning_mode$"):
        project_ms_swift(_agent(), reasoning="skip")
