"""Bailian training rows must stand alone, including their images and tools."""
from copy import deepcopy
import json

import pytest

from lib.contexts.datasets.domain.bailian import project_bailian


SYSTEM = {"role": "system", "content": "简洁回答"}
USER = {"role": "user", "content": "先看哪一张？"}
ANSWER = {"role": "assistant", "content": "第一张。"}
IMAGES = [f"images/{letter * 64}.png" for letter in "abc"]


def test_text_preserves_each_trace_once_and_leaves_history_and_input_intact():
    row = {"type": "sft", "id": "s1", "source_target": "sft", "metadata": {"audit": True}, "messages": [
        SYSTEM, USER, {**ANSWER, "reasoning_content": "先看顺序。"},
        {"role": "user", "content": "然后？"},
        {"role": "assistant", "content": "第二张。", "reasoning_content": "再看顺序。\n继续。"},
    ]}
    original = deepcopy(row)
    first, last = project_bailian(row)
    assert first == {"kind": "text", "images": [], "record": {"messages": [
        SYSTEM, USER, {"role": "assistant", "content": "<think>\n先看顺序。\n</think>\n\n第一张。"},
    ]}}
    assert last["record"]["messages"] == [
        SYSTEM, USER, ANSWER, row["messages"][3],
        {"role": "assistant", "content": "<think>\n再看顺序。\n继续。\n</think>\n\n第二张。"},
    ]
    plain, = project_bailian(row, reasoning="answer_only")
    assert plain["record"]["messages"] == [
        SYSTEM, USER, ANSWER, row["messages"][3], {"role": "assistant", "content": "第二张。"},
    ]
    assert row == original


def test_later_images_only_appear_in_prefixes_that_reference_them():
    row = {"type": "sft", "images": IMAGES, "messages": [
        SYSTEM, USER, {**ANSWER, "reasoning_content": "先确认。"},
        {"role": "user", "content": "<image>\n对照<image>，如何？"},
        {"role": "assistant", "content": "颜色不同。", "reasoning_content": "看颜色。"},
        {"role": "user", "content": "再看<image>"}, {"role": "assistant", "content": "一样。"},
    ]}
    original = deepcopy(row)
    first, second, last = project_bailian(row)
    assert (first["kind"], first["images"]) == ("text", [])
    assert (second["kind"], second["images"]) == ("vision", IMAGES[:2])
    assert (last["kind"], last["images"]) == ("vision", IMAGES)
    assert second["record"]["messages"][-1]["content"] == [{"text": "<think>\n看颜色。\n</think>\n\n颜色不同。"}]
    assert last["record"]["messages"] == [
        {"role": "system", "content": [{"text": SYSTEM["content"]}]},
        {"role": "user", "content": [{"text": USER["content"]}]},
        {"role": "assistant", "content": [{"text": ANSWER["content"]}]},
        {"role": "user", "content": [{"image": "a" * 64 + ".png"}, {"text": "\n对照"},
                                     {"image": "b" * 64 + ".png"}, {"text": "，如何？"}]},
        {"role": "assistant", "content": [{"text": "颜色不同。"}]},
        {"role": "user", "content": [{"text": "再看"}, {"image": "c" * 64 + ".png"}]},
        {"role": "assistant", "content": [{"text": "一样。"}]},
    ]
    assert row == original


def test_preference_uses_objects_and_only_final_assistants_have_thinking_tags():
    context = [SYSTEM, USER, ANSWER, {"role": "user", "content": "哪张更亮？"}]
    row = {"type": "preference", "messages": context, "tools": [],
           "chosen": [{**ANSWER, "reasoning_content": "先比较。"}],
           "rejected": [{"role": "assistant", "content": "第二张。"}]}
    assert project_bailian(row) == [{"kind": "dpo", "images": [], "record": {
        "messages": context, "chosen": {"role": "assistant", "content": "<think>\n先比较。\n</think>\n\n第一张。"},
        "rejected": row["rejected"][0],
    }}]
    row["messages"] = [SYSTEM, USER, {**ANSWER, "reasoning_content": "历史推理"}, context[-1]]
    with pytest.raises(ValueError, match="bailian_dpo_context_reasoning_unsupported"):
        project_bailian(row)
    plain, = project_bailian(row, reasoning="answer_only")
    assert plain["record"] == {"messages": context, "chosen": ANSWER, "rejected": row["rejected"][0]}


def test_cpt_preserves_whitespace_without_training_metadata():
    row = {"type": "cpt", "text": "  首行\n末行\n", "metadata": {"note": "source"}}
    assert project_bailian(row) == [{"kind": "cpt", "record": {"text": row["text"]}, "images": []}]


def _tool_row():
    return {"type": "sft", "tools": [{"name": "read", "description": "读取", "input_schema": {
        "type": "object", "properties": {"key": {"type": "string"}}, "required": ["key"],
    }}], "messages": [
        USER, {"role": "assistant", "content": "", "toolCalls": [
            {"id": "a", "name": "read", "input": {"key": "甲"}},
            {"id": "b", "type": "function", "function": {"name": "read", "arguments": '{"key":"乙"}'}},
        ]},
        {"role": "tool", "tool_call_id": "b", "name": "read", "content": "8"},
        {"role": "tool", "toolCallId": "a", "content": "2"},
        {**ANSWER, "reasoning_content": "比较。"},
    ]}


@pytest.mark.parametrize("with_image", [True, False])
def test_tool_results_match_by_id_with_array_content_and_json_arguments(with_image):
    row = _tool_row()
    if with_image:
        row["images"] = IMAGES[:1]
        row["messages"][0] = {"role": "user", "content": "<image>读取"}
    original = deepcopy(row)
    result, = project_bailian(row)
    assert result["kind"] == ("vision" if with_image else "tools")
    assert result["record"]["tools"][0]["function"]["parameters"] == row["tools"][0]["input_schema"]
    messages = result["record"]["messages"]
    assert all(isinstance(message["content"], list) for message in messages)
    calls = messages[1]["tool_calls"]
    assert [(call["id"], call["type"], json.loads(call["function"]["arguments"])) for call in calls] == [
        ("a", "function", {"key": "甲"}), ("b", "function", {"key": "乙"}),
    ]
    assert messages[2:4] == [{"role": "tool", "tool_call_id": "b", "content": [{"text": "8"}]},
                             {"role": "tool", "tool_call_id": "a", "content": [{"text": "2"}]}]
    assert messages[-1]["content"] == [{"text": "<think>\n比较。\n</think>\n\n第一张。"}]
    assert row == original


def test_repeated_images_keep_a_reference_for_every_placeholder():
    row = {"type": "sft", "images": IMAGES[:1] * 2, "messages": [
        {"role": "user", "content": "<image><image>"}, ANSWER,
    ]}
    item, = project_bailian(row)
    assert item["images"] == row["images"]
    assert item["record"]["messages"][0]["content"] == [{"image": "a" * 64 + ".png"}] * 2


@pytest.mark.parametrize("change,reason", [
    (lambda row: row["messages"][1]["toolCalls"][0].pop("id"), "tool_call_id_required"),
    (lambda row: row["messages"][2].pop("tool_call_id"), "tool_call_id_required"),
    (lambda row: row["messages"][1]["toolCalls"][0].update(id="b"), "duplicate_tool_call_id"),
    (lambda row: row["messages"][2].update(tool_call_id="z"), "orphan_tool_result"),
    (lambda row: row["messages"][2].update(is_error=True), "unsupported_tool_result"),
    (lambda row: row["messages"].pop(2), "unclosed_tool_call"),
    (lambda row: row.pop("tools"), "undefined_tool"),
    (lambda row: row["messages"][1]["toolCalls"][0].update(type="custom"), "invalid_tool_call"),
    (lambda row: row["messages"][1]["toolCalls"][0].update(input="{"), "invalid_tool_arguments"),
    (lambda row: row["messages"][1]["toolCalls"][0].update(input={}), "missing_tool_arguments"),
    (lambda row: row["messages"][1]["toolCalls"][0].update(extra="value"), "unsupported_tool_call_field"),
    (lambda row: row["tools"][0].update(extra="value"), "unsupported_tool_field"),
])
def test_tool_projection_rejects_unsupported_or_unpaired_data(change, reason):
    row = _tool_row()
    change(row)
    with pytest.raises(ValueError, match=f"^bailian_{reason}$"):
        project_bailian(row)


def test_tool_trace_cannot_be_split_before_its_results():
    row = _tool_row()
    row["messages"][1]["reasoning_content"] = "先查。"
    with pytest.raises(ValueError, match="bailian_tool_reasoning_unsupported"):
        project_bailian(row)
    plain, = project_bailian(row, reasoning="answer_only")
    assert len(plain["record"]["messages"]) == 5
    assert "<think>" not in json.dumps(plain)


@pytest.mark.parametrize("row,reason", [
    ({"type": "sft", "messages": [SYSTEM, SYSTEM, USER, ANSWER]}, "invalid_system_position"),
    ({"type": "sft", "messages": [USER, SYSTEM, ANSWER]}, "invalid_system_position"),
    ({"type": "sft", "messages": [USER, USER, ANSWER]}, "invalid_message_order"),
    ({"type": "sft", "messages": [USER, {**ANSWER, "weight": 0}]}, "unsupported_message_field"),
    ({"type": "sft", "messages": [USER, {**ANSWER, "content": "<think>x</think>y"}]}, "ambiguous_thinking_tags"),
    ({"type": "sft", "messages": [USER, ANSWER], "images": IMAGES}, "image_placeholder_mismatch"),
    ({"type": "sft", "messages": [{**USER, "content": "<image>"}, ANSWER]}, "image_placeholder_mismatch"),
    ({"type": "sft", "messages": [USER, ANSWER], "images": ["../a.png"]}, "invalid_image_reference"),
    ({"type": "preference", "messages": [USER], "chosen": [ANSWER, ANSWER]}, "single_preference_answer_required"),
    ({"type": "preference", "messages": [USER], "chosen": [ANSWER], "rejected": [ANSWER]},
     "preference_answers_must_differ"),
    ({"type": "preference", "images": IMAGES}, "dpo_images_unsupported"),
    ({"type": "preference", "tools": [{"name": "read"}]}, "dpo_tools_unsupported"),
    ({"type": "cpt", "text": "   "}, "text_required"),
    ({"type": "cpt", "text": "x", "images": IMAGES}, "unsupported_record_field"),
    ({"type": "rl"}, "unsupported_record_type"),
])
def test_invalid_or_lossy_rows_have_explicit_error_codes(row, reason):
    with pytest.raises(ValueError, match=f"^bailian_{reason}$"):
        project_bailian(row)


def test_unknown_reasoning_mode_is_not_treated_as_answer_only():
    with pytest.raises(ValueError, match="bailian_invalid_reasoning_mode"):
        project_bailian({"type": "sft", "messages": [USER, ANSWER]}, reasoning="discard")
