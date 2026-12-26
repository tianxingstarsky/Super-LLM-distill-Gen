"""Gemini JSONL should contain complete, ordered examples with no upload side effects."""
from copy import deepcopy

import pytest

from lib.contexts.datasets.domain.portable_records import for_training, to_portable
from lib.contexts.datasets.domain.vertex import project_vertex


SYSTEM = {"role": "system", "content": " 简明回答。\r\n"}
USER = {"role": "user", "content": "读出甲和乙。"}
ANSWER = {"role": "assistant", "content": " 2、8\n"}


def test_one_multi_turn_example_keeps_whitespace_without_metadata():
    row = for_training(to_portable("multiturn", {"id": "business", "messages": [
        SYSTEM, USER, ANSWER, {"role": "user", "content": "哪个大？"}, {"role": "assistant", "content": "乙。"},
    ]}, record_id="row-1"))
    original = deepcopy(row)
    assert project_vertex(row) == [{"kind": "text", "images": [], "record": {
        "systemInstruction": {"role": "system", "parts": [{"text": SYSTEM["content"]}]},
        "contents": [
            {"role": "user", "parts": [{"text": USER["content"]}]},
            {"role": "model", "parts": [{"text": ANSWER["content"]}]},
            {"role": "user", "parts": [{"text": "哪个大？"}]},
            {"role": "model", "parts": [{"text": "乙。"}]},
        ],
    }}]
    assert row == original


def test_cot_requires_explicit_answer_only_including_prior_turns():
    row = for_training(to_portable("cot", {
        "question": [USER, {**ANSWER, "thinking": "读取甲乙。"}, USER],
        "reasoning": ["先读甲。", "再读乙。"], "answer": ANSWER["content"],
    }, record_id="cot-1"))
    original = deepcopy(row)
    with pytest.raises(ValueError, match="^vertex_reasoning_unsupported$"):
        project_vertex(row)
    assert project_vertex(row, reasoning="answer_only") == [{"kind": "text", "images": [], "record": {
        "contents": [
            {"role": "user", "parts": [{"text": USER["content"]}]},
            {"role": "model", "parts": [{"text": ANSWER["content"]}]},
        ] * 2,
    }}]
    assert row == original
    row["messages"][-1].pop("reasoning_content")
    with pytest.raises(ValueError, match="^vertex_reasoning_unsupported$"):
        project_vertex(row)


def _agent():
    return for_training(to_portable("agent", {
        "tools": [{"name": "read", "description": "读取", "input_schema": {
            "type": "object", "additionalProperties": False, "required": ["keys"],
            "properties": {"keys": {"type": "array", "minItems": 1, "items": {
                "type": "string", "enum": ["甲", "乙"],
            }}},
        }}],
        "messages": [
            USER, {"role": "assistant", "content": "我来查。", "toolCalls": [
                {"id": "a", "name": "read", "input": {"keys": ["甲"]}},
                {"id": "b", "type": "function", "function": {"name": "read", "arguments": '{"keys":["乙"]}'}},
            ]},
            {"role": "tool", "tool_call_id": "b", "content": "8"},
            {"role": "tool", "toolCallId": "a", "toolName": "read", "content": ' {"result":2}\n'},
            ANSWER,
        ],
    }, record_id="agent-1"))


def test_parallel_calls_use_one_response_turn_in_call_order():
    row = _agent()
    original = deepcopy(row)
    result, = project_vertex(row)
    assert result == {"kind": "tools", "images": [], "record": {
        "tools": [{"functionDeclarations": [{"name": "read", "description": "读取", "parameters": {
            "type": "OBJECT", "required": ["keys"], "additionalProperties": False,
            "properties": {"keys": {"type": "ARRAY", "minItems": "1", "items": {
                "type": "STRING", "enum": ["甲", "乙"],
            }}},
        }}]}],
        "contents": [
            {"role": "user", "parts": [{"text": USER["content"]}]},
            {"role": "model", "parts": [
                {"text": "我来查。"},
                {"functionCall": {"name": "read", "args": {"keys": ["甲"]}}},
                {"functionCall": {"name": "read", "args": {"keys": ["乙"]}}},
            ]},
            {"role": "user", "parts": [
                {"functionResponse": {"name": "read", "response": {"output": ' {"result":2}\n'}}},
                {"functionResponse": {"name": "read", "response": {"output": "8"}}},
            ]},
            {"role": "model", "parts": [{"text": ANSWER["content"]}]},
        ],
    }}
    result["record"]["contents"][1]["parts"][1]["functionCall"]["args"]["keys"].clear()
    result["record"]["tools"][0]["functionDeclarations"][0]["parameters"]["properties"].clear()
    assert row == original


def test_multi_step_tool_calls_have_no_empty_text_or_hidden_reasoning():
    row = _agent()
    row["tools"].append({"type": "function", "function": {"name": "refresh"}})
    row["messages"][1:1] = [
        {"role": "assistant", "content": "", "reasoning_content": "先刷新。", "tool_calls": [
            {"id": "c", "function": {"name": "refresh", "arguments": "{}"}},
        ]},
        {"role": "tool", "tool_call_id": "c", "content": "ok"},
    ]
    with pytest.raises(ValueError, match="^vertex_reasoning_unsupported$"):
        project_vertex(row)
    item, = project_vertex(row, reasoning="answer_only")
    assert item["record"]["tools"][0]["functionDeclarations"][1] == {"name": "refresh", "description": ""}
    assert item["record"]["contents"][1:3] == [
        {"role": "model", "parts": [{"functionCall": {"name": "refresh", "args": {}}}]},
        {"role": "user", "parts": [{"functionResponse": {"name": "refresh", "response": {"output": "ok"}}}]},
    ]
    assert len(item["record"]["contents"]) == 6


@pytest.mark.parametrize("change, reason", [
    (lambda r: r.pop("tools"), "undefined_tool"),
    (lambda r: r["messages"][2].update(tool_call_id="x"), "orphan_tool_result"),
    (lambda r: r["messages"].pop(2), "unclosed_tool_call"),
    (lambda r: r["messages"][1]["toolCalls"][0].update(input={}), "missing_tool_arguments"),
    (lambda r: r["messages"][1]["toolCalls"][0].update(input={"keys": ["丙"]}), "tool_arguments_outside_schema"),
    (lambda r: r["messages"][1]["toolCalls"][0].update(extra=True), "unsupported_tool_call_field"),
    (lambda r: r["tools"][0].update(strict=True), "unsupported_tool_field"),
    (lambda r: r["tools"][0]["input_schema"].update(custom=True), "unsupported_tool_schema"),
    (lambda r: r["tools"][0]["input_schema"]["properties"].update({"bad-key": {"type": "string"}}),
     "invalid_parameter_name"),
    (lambda r: r["tools"][0]["input_schema"]["properties"]["keys"].update(items=[]), "invalid_tool_parameters"),
    (lambda r: r["tools"].append({"name": "1bad"}), "invalid_tool_name"),
    (lambda r: r["tools"].extend({"name": f"tool{i}"} for i in range(128)), "too_many_tools"),
])
def test_reject_invalid_tool_examples(change, reason):
    row = _agent()
    change(row)
    with pytest.raises(ValueError, match=f"^vertex_{reason}$"):
        project_vertex(row)


@pytest.mark.parametrize("row, reason", [
    ({"type": "cpt", "text": "正文"}, "unsupported_record_type"),
    ({"type": "preference", "messages": [USER]}, "unsupported_record_type"),
    ({"type": "sft", "messages": [USER, ANSWER], "extra": True}, "unsupported_record_field"),
    ({"type": "sft", "messages": [USER, {**ANSWER, "name": "hidden"}]}, "unsupported_message_field"),
    ({"type": "sft", "messages": [USER, {**ANSWER, "role": "developer"}]}, "unsupported_role"),
    ({"type": "sft", "messages": [USER, SYSTEM, ANSWER]}, "invalid_system_position"),
    ({"type": "sft", "messages": [USER, USER, ANSWER]}, "invalid_message_order"),
    ({"type": "sft", "messages": [USER]}, "final_assistant_answer_required"),
    ({"type": "sft", "messages": [USER, {**ANSWER, "content": "<think>x</think>y"}]}, "ambiguous_thinking_tags"),
    ({"type": "sft", "messages": [{**USER, "content": "<image>"}, ANSWER],
      "images": ["images/" + "a" * 64 + ".png"]}, "images_require_remote_uri"),
])
def test_incompatible_rows_are_explicit(row, reason):
    with pytest.raises(ValueError, match=f"^vertex_{reason}$"):
        project_vertex(row, reasoning="answer_only")


def test_unknown_reasoning_mode_is_not_permission_to_drop_reasoning():
    with pytest.raises(ValueError, match="^vertex_invalid_reasoning_mode$"):
        project_vertex({"type": "sft", "messages": [USER, ANSWER]}, reasoning="discard")
