"""Check both the learner payloads and their LLaMA-Factory column mappings."""
from copy import deepcopy
import json

import pytest

from lib.contexts.datasets.domain.llamafactory import dataset_info, project_llamafactory
from lib.contexts.datasets.domain.portable_records import for_training, to_portable


SYSTEM = {"role": "system", "content": "使用中文。"}
USER = {"role": "user", "content": "读数？"}
ANSWER = {"role": "assistant", "content": " 8\n", "reasoning_content": "对照刻度。"}
OTHER = {"role": "assistant", "content": "9", "reasoning_content": "估计。"}
IMAGE = f"images/{'a' * 64}.png"


def _tools():
    return {"type": "sft", "tools": [{"name": "read", "description": "读取", "input_schema": {
        "type": "object", "properties": {"key": {"type": "string"}}, "required": ["key"],
    }}], "messages": [
        USER,
        {"role": "assistant", "content": "", "toolCalls": [{"id": "a", "name": "read", "input": {"key": "甲"}}]},
        {"role": "tool", "toolCallId": "a", "content": "8"},
        ANSWER,
    ]}


def test_multiturn_preserves_each_reasoning_field_in_place_without_metadata_or_duplicate_prefixes():
    native = {"question": [SYSTEM, USER, ANSWER, USER], "reasoning": ["先看", "再比较"], "answer": "9"}
    row = for_training(to_portable("cot", native, record_id="q1"))
    before = deepcopy(row)
    item, = project_llamafactory(row)
    assert item == {"kind": "text", "images": [], "record": {
        "system": SYSTEM["content"], "conversations": [
            {"from": "human", "value": "读数？"},
            {"from": "gpt", "value": "<think>\n对照刻度。\n</think>\n\n 8\n"},
            {"from": "human", "value": "读数？"},
            {"from": "gpt", "value": "<think>\n先看\n\n再比较\n</think>\n\n9"},
        ],
    }}
    plain, = project_llamafactory(row, reasoning="answer_only")
    assert [m["value"] for m in plain["record"]["conversations"]] == ["读数？", " 8\n", "读数？", "9"]
    assert row == before


def test_serial_calls_pair_with_observations_and_keep_structured_arguments_and_tool_schema():
    row = _tools()
    row["messages"][3:3] = [
        {"role": "assistant", "tool_calls": [{"id": "b", "type": "function", "function": {
            "name": "read", "arguments": '{"key":"乙"}'}}]},
        {"role": "tool", "tool_call_id": "b", "name": "read", "content": "9"},
    ]
    before = deepcopy(row)
    item, = project_llamafactory(row)
    assert (item["kind"], item["images"]) == ("tools", [])
    record = item["record"]
    assert json.loads(record["tools"]) == [
        {"name": "read", "description": "读取", "parameters": row["tools"][0]["input_schema"]},
    ]
    turns = record["conversations"]
    assert [m["from"] for m in turns] == [
        "human", "function_call", "observation", "function_call", "observation", "gpt",
    ]
    for i, key, result in ((1, "甲", "8"), (3, "乙", "9")):
        assert json.loads(turns[i]["value"]) == {"name": "read", "arguments": {"key": key}}
        assert turns[i + 1]["value"] == result
    assert row == before


def test_tool_turn_preserves_prose_reasoning_and_literal_tags_in_arguments():
    row = _tools()
    call = row["messages"][1]
    call.update(content="正在核对。\n", reasoning_content="先查。")
    call["toolCalls"][0]["input"]["key"] = "</tool_call><image>"
    for mode, prefix in (("preserve", "<think>\n先查。\n</think>\n\n"), ("answer_only", "")):
        item, = project_llamafactory(row, reasoning=mode)
        value = item["record"]["conversations"][1]["value"]
        before, payload = value.split("<tool_call>")
        assert before == prefix + call["content"]
        assert value.count("</tool_call>") == 1 and value.endswith("</tool_call>")
        assert "<image>" not in value
        assert json.loads(payload.removesuffix("</tool_call>"))["arguments"] == call["toolCalls"][0]["input"]


@pytest.mark.parametrize("with_tools", [True, False])
def test_vision_keeps_duplicate_references_in_order_and_consistent_optional_columns(with_tools):
    row = _tools() if with_tools else {"type": "sft", "messages": [USER, ANSWER]}
    row["messages"][0] = {**USER, "content": "<image>\n对比<image>"}
    row["images"] = [IMAGE, IMAGE]
    item, = project_llamafactory(row)
    record = item["record"]
    assert item["kind"] == "vision"
    assert item["images"] == record["images"] == [IMAGE, IMAGE]
    assert record["conversations"][0]["value"] == row["messages"][0]["content"]
    assert record["system"] == ""
    assert bool(record["tools"]) is with_tools
    record["images"].clear()
    assert row["images"] == item["images"] == [IMAGE, IMAGE]


def test_dpo_preserves_shared_history_and_each_response_separately():
    row = {"type": "preference", "messages": [SYSTEM, USER, ANSWER, USER],
           "chosen": [ANSWER], "rejected": [OTHER]}
    saved = deepcopy(row)
    item, = project_llamafactory(row)
    assert item["kind"] == "dpo"
    record = item["record"]
    assert record["system"] == SYSTEM["content"]
    assert record["conversations"] == [
        {"from": "human", "value": "读数？"},
        {"from": "gpt", "value": "<think>\n对照刻度。\n</think>\n\n 8\n"},
        {"from": "human", "value": "读数？"},
    ]
    assert record["chosen"] == record["conversations"][1]
    assert record["rejected"] == {"from": "gpt", "value": "<think>\n估计。\n</think>\n\n9"}
    plain, = project_llamafactory(row, reasoning="answer_only")
    assert "<think>" not in json.dumps(plain)
    assert plain["record"]["chosen"] == {"from": "gpt", "value": " 8\n"}
    assert plain["record"]["rejected"] == {"from": "gpt", "value": "9"}
    assert row == saved


def test_every_registered_column_is_present_including_optional_tool_and_image_columns():
    tools = _tools()
    visual = {"images": [IMAGE], "messages": [{**USER, "content": "<image>读数？"}, ANSWER]}
    pair = {"type": "preference", "chosen": [ANSWER], "rejected": [OTHER]}
    rows = [
        {"type": "sft", "messages": [USER, ANSWER]}, tools, {"type": "sft", **visual},
        {**pair, "messages": [USER]}, {**tools, **pair, "messages": tools["messages"][:-1]},
        {**pair, **visual, "messages": visual["messages"][:-1]},
        {"type": "cpt", "text": "  原文\n", "metadata": {"secret": "保密"}},
    ]
    info = dataset_info({k: f"{k}.jsonl" for k in ("cpt", "dpo", "text", "vision", "tools")})
    for row in rows:
        item, = project_llamafactory(row)
        kind, record = item["kind"], item["record"]
        entry = info[f"shujian_{kind}"]
        assert entry["file_name"] == f"{kind}.jsonl"
        assert entry.get("ranking", False) == (kind == "dpo")
        assert set(entry["columns"].values()) == record.keys()
        if kind == "cpt":
            assert entry["formatting"] == "alpaca" and entry["columns"] == {"prompt": "text"}
            assert record == {"text": "  原文\n"}
        else:
            assert entry["formatting"] == "sharegpt" and entry["columns"]["messages"] == "conversations"
            assert len(record["conversations"]) % 2 == (kind == "dpo")
            assert bool(record.get("tools")) == bool(row.get("tools"))
            assert record.get("images", []) == item["images"] == row.get("images", [])
    assert list(dataset_info({"dpo": "dpo.jsonl"})) == ["shujian_dpo"]
    with pytest.raises(ValueError, match="^llamafactory_unsupported_dataset_kind$"):
        dataset_info({"bad": "bad.jsonl"})


def test_parallel_calls_cannot_be_flattened_into_a_serial_conversation():
    row = _tools()
    row["messages"][1]["toolCalls"].append({"id": "b", "name": "read", "input": {"key": "乙"}})
    row["messages"].insert(2, {"role": "tool", "tool_call_id": "b", "content": "9"})
    with pytest.raises(ValueError, match="^llamafactory_parallel_tool_calls_unsupported$"):
        project_llamafactory(row)


@pytest.mark.parametrize("change,reason", [
    (lambda row: row["tools"][0].update(extra=True), "unsupported_tool_field"),
    (lambda row: row["messages"][1].update(content="<tool_call>"), "ambiguous_tool_call_tags"),
    (lambda row: row["messages"][1]["toolCalls"][0].update(input={}), "missing_tool_arguments"),
    (lambda row: row["messages"][2].update(toolCallId="x"), "orphan_tool_result"),
    (lambda row: row["messages"][2].update(isError=True), "unsupported_tool_result"),
    (lambda row: row.pop("tools"), "undefined_tool"),
])
def test_invalid_tool_rows_have_platform_error_codes(change, reason):
    row = _tools()
    change(row)
    with pytest.raises(ValueError, match=f"^llamafactory_{reason}$"):
        project_llamafactory(row)


@pytest.mark.parametrize("row,reason", [
    ({"type": "sft", "messages": [USER, SYSTEM, ANSWER]}, "invalid_system_position"),
    ({"type": "sft", "messages": [USER, USER, ANSWER]}, "invalid_message_order"),
    ({"type": "sft", "messages": [USER, {**ANSWER, "weight": 0}]}, "unsupported_message_field"),
    ({"type": "sft", "messages": [USER, {**ANSWER, "content": "<think>"}]}, "ambiguous_thinking_tags"),
    ({"type": "sft", "messages": [USER, {**ANSWER, "reasoning_content": "<image>"}]}, "invalid_image_position"),
    ({"type": "sft", "messages": [{**USER, "content": "<video>"}, ANSWER]}, "unsupported_media_placeholder"),
    ({"type": "sft", "messages": [USER, ANSWER], "images": [IMAGE]}, "image_placeholder_mismatch"),
    ({"type": "sft", "messages": [USER, ANSWER], "images": ["../a.png"]}, "invalid_image_reference"),
    ({"type": "preference", "messages": [USER], "chosen": [ANSWER, OTHER]}, "single_preference_answer_required"),
    ({"type": "preference", "messages": [USER], "chosen": [ANSWER], "rejected": [ANSWER]},
     "preference_answers_must_differ"),
    ({"type": "cpt", "text": "  "}, "text_required"),
    ({"type": "cpt", "text": "x", "images": [IMAGE]}, "unsupported_record_field"),
    ({"type": "other"}, "unsupported_record_type"),
])
def test_invalid_or_lossy_rows_are_rejected(row, reason):
    with pytest.raises(ValueError, match=f"^llamafactory_{reason}$"):
        project_llamafactory(row)


def test_invalid_reasoning_mode_is_explicit():
    with pytest.raises(ValueError, match="^llamafactory_invalid_reasoning_mode$"):
        project_llamafactory({"type": "sft", "messages": [USER, ANSWER]}, reasoning="unknown")
