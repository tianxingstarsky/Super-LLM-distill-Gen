"""Trainer-boundary checks for thinking turns, preference orientation and tool IDs."""
import json

import pytest

from lib.contexts.datasets.domain.ark import project_ark
from lib.contexts.datasets.domain.trl import project_trl
from lib.contexts.datasets.infrastructure import platform_files


USER = {"role": "user", "content": "Q"}
REPLY = {"role": "assistant", "content": "A", "reasoning_content": "R"}


def test_ark_trains_each_reply_once_and_keeps_prior_answers_visible():
    final = {**REPLY, "reasoning_content": "R2", "content": "A2"}
    row = {"type": "sft", "messages": [USER, REPLY, USER, final]}
    first, last = project_ark(row)
    assert first["record"]["messages"][-1] == {**REPLY, "loss_weight": 1}
    assert last["record"]["messages"][1] == {"role": "assistant", "content": "A", "loss_weight": 0}
    assert last["record"]["messages"][-1] == {**final, "loss_weight": 1}
    assert last["record"]["thinking"] == {"type": "enabled"}
    direct, = project_ark(row, reasoning="answer_only")
    assert direct["record"]["thinking"] == {"type": "disabled"}
    assert all("reasoning_content" not in m for m in direct["record"]["messages"])
    assert REPLY["reasoning_content"] == "R"


def test_ark_preferences_and_partial_reasoning():
    pair = {"type": "preference", "messages": [USER], "chosen": [REPLY],
            "rejected": [{**REPLY, "content": "B", "reasoning_content": "other"}]}
    item, = project_ark(pair)
    preferred, other = item["record"]["messages"][-1]["choices"]
    assert preferred == {"content": "A", "score": 1, "lm_loss_mask": 1, "reasoning_content": "R"}
    assert other["score"] == other["lm_loss_mask"] == 0 and other["content"] == "B"
    pair["rejected"][0].pop("reasoning_content")
    with pytest.raises(ValueError, match="ark_mixed_preference_reasoning"):
        project_ark(pair)
    direct, = project_ark(pair, reasoning="answer_only")
    assert direct["record"]["thinking"]["type"] == "disabled"


def test_trl_visual_preference_only_drops_thinking_on_explicit_request():
    ref = "images/" + "a" * 64 + ".png"
    pair = {"type": "preference", "images": [ref], "messages": [{**USER, "content": "<image>Q"}],
            "chosen": [REPLY], "rejected": [{**REPLY, "content": "B", "reasoning_content": "other"}]}
    direct, = project_trl(pair, reasoning="answer_only")
    assert direct["record"]["images"] == [ref] and direct["kind"] == "vision_dpo"
    for side in ("chosen", "rejected"):
        assert "thinking" not in direct["record"][side][0]
        assert direct["record"][side][0]["content"] == [{"type": "text", "text": pair[side][0]["content"]}]
    assert project_trl(pair)[0]["record"]["rejected"][0]["thinking"] == "other"
    with pytest.raises(ValueError, match="trl_visual_tools_unsupported"):
        project_trl({**pair, "tools": [{"name": "read"}]})
    with pytest.raises(ValueError, match="platform_image_placeholder_mismatch"):
        project_trl({**pair, "messages": [USER]})


def test_parallel_results_and_reasoning_keep_their_owners():
    row = {"type": "sft", "tools": [{"name": "read"}], "messages": [
        USER, {"role": "assistant", "content": "", "tool_calls": [
            {"id": i, "name": "read", "args": {}} for i in ("a", "b")]},
        {"role": "tool", "tool_call_id": "b", "content": "two"},
        {"role": "tool", "tool_call_id": "a", "content": "one"}, REPLY,
    ]}
    with pytest.raises(ValueError, match="ark_tool_result_order"):
        project_ark(row)
    tool, = project_trl(row)
    messages = tool["record"]["messages"]
    assert tool["kind"] == "tools" and messages[2]["tool_call_id"] == "b"
    assert messages[-1]["thinking"] == "R"
    row["messages"][2:4] = reversed(row["messages"][2:4])
    ark, = project_ark(row)
    assert ark["record"]["messages"][1]["tool_calls"][0]["function"]["arguments"] == "{}"
    assert ark["record"]["messages"][2] == {"role": "tool", "content": "one"}
    row["messages"][1]["reasoning_content"] = "Read both"
    with pytest.raises(ValueError, match="ark_tool_reasoning_unsupported"):
        project_ark(row)


def test_cloud_shards_rotate_only_after_validating_the_whole_source(tmp_path, monkeypatch):
    monkeypatch.setitem(platform_files._CLOUD_LIMIT, "ark", 24)
    item = project_ark({"type": "cpt", "text": "中文"})
    with platform_files.platform_files("ark", tmp_path, None) as writer:
        with pytest.raises(ValueError, match="platform_record_too_large"):
            writer.add(item + project_ark({"type": "cpt", "text": "x" * 30}))
        writer.add(item)
        writer.add(item)
    assert len(writer.files) == 2
    for info in writer.files:
        data = (tmp_path / info["name"]).read_bytes()
        assert len(data) <= 24 and json.loads(data) == {"text": "中文"}
