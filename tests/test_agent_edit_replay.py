"""OpenCode text reconstruction never implies a tool run or functional pass."""
from copy import deepcopy
import json

import pytest

from lib.contexts.workflows.domain.agent_edit_replay import replay_agent_edits
from lib.contexts.workflows.api import distill_verified_edits


@pytest.fixture(scope="session", autouse=True)
def mock_llm_server():
    yield  # Pure transcript tests have no model port.


def read(text, *, path="src/item.py", offset=1):
    lines = text.split("\n")
    numbered = "\n".join(f"{n}: {line}" for n, line in enumerate(lines[offset - 1:], offset))
    return ("read", {"filePath": path, "offset": offset},
            f"<path>{path}</path>\n<type>file</type>\n<content>\n{numbered}\n\n"
            f"(End of file - total {len(lines)} lines)\n</content>")


def edit(old, new, *, path="src/item.py", receipt="Edit applied successfully."):
    return "edit", {"filePath": path, "oldString": old, "newString": new}, receipt


def transcript(*events):
    messages = [{"role": "user", "content": "Fix the item label."}]
    for number, (name, args, receipt) in enumerate(events):
        identifier = f"event-{number}"
        messages.extend([
            {"role": "assistant", "tool_calls": [{"id": identifier, "function": {
                "name": name, "arguments": json.dumps(args)}}]},
            {"role": "tool", "tool_call_id": identifier, "content": receipt},
        ])
    messages.append({"role": "assistant", "content": "Check the updated label."})
    return {"messages": messages}


def test_revised_insert_becomes_one_clean_edit_without_replaying_failed_tests():
    source = transcript(
        read("title\nname"), edit("name", "name\nlabel = 'draft'"),
        read("title\nname\nlabel = 'draft'", offset=3),
        edit("'draft'", "'ready'"), read("title\nname\nlabel = 'ready'"),
        ("bash", {"command": "pytest"}, "1 failed"),
    )
    original = deepcopy(source)
    report = replay_agent_edits(source)
    assert source == original
    assert report["status"] == "matched" and report["original_edit_count"] == 2
    patch, = report["compact_edits"]
    assert patch == {"filePath": "src/item.py", "oldString": "name", "newString": "name\nlabel = 'ready'"}
    file, = report["files"]
    assert file["first_read"]["observation"] == 2 and file["last_read"]["observation"] == 10
    assert file["edits"][1]["revises"] == ["event-1"]
    assert report["lessons"][0]["edit_ids"] == ["event-1", "event-3"]
    assert report["outside_scope"][0]["tool_call_id"] == "event-5"
    assert report["tool_execution"] == "recorded_not_replayed"
    assert report["semantic_status"] == "not_assessed"


def test_independent_regions_remain_separate_and_unrelated_code_is_not_copied():
    report = replay_agent_edits(transcript(
        read("one\nunrelated\ntwo"), edit("two", "second"), edit("one", "first"),
        read("first\nunrelated\nsecond")))
    assert [(p["oldString"], p["newString"]) for p in report["compact_edits"]] == [
        ("one", "first"), ("two", "second")]
    assert report["lessons"][0]["kind"] == "multiple_regions"


def test_only_verified_snapshot_action_is_taught_and_prior_failure_is_a_precaution():
    source = transcript(read("name"), edit("name", "draft"), edit("draft", "label"),
                        read("label"), ("bash", {"command": "unrelated"}, "not available"))
    original = deepcopy(source)
    proposal = distill_verified_edits(source)
    assert proposal["sample"] is None
    lesson = {"binding": proposal["binding"], "scope": "isolated_file_edits", "verdict": "verified",
              "task": "Use the field for the visible label.", "prevention": "A draft is not the visible label.",
              "answer": "The snapshot now uses the label field.",
              "checks": [{"case": "displayed field", "observed": "label", "expected": "label"}]}
    row = distill_verified_edits(source, lesson=lesson)
    assert source == original and row["status"] == "verified_edit_example"
    _, _, move, seen, answer = row["sample"]["messages"]
    assert move["reasoning_content"] == lesson["prevention"]
    call, = move["tool_calls"]
    assert call["function"]["name"] == "edit_snapshot"
    assert json.loads(call["function"]["arguments"])["oldString"] == "name"
    assert call["id"] == seen["tool_call_id"] and json.loads(seen["content"])["replacement"] == "label"
    assert answer["content"] == lesson["answer"] and "unrelated" not in json.dumps(row["sample"])
    source["messages"][0]["content"] = "Another task"
    assert distill_verified_edits(source, lesson=lesson)["reason"] == "agent_edit_evidence_mismatch"
    lesson["checks"][0]["observed"] = "draft"
    assert distill_verified_edits(original, lesson=lesson)["sample"] is None


@pytest.mark.parametrize(("events", "reason"), [
    ([read("one"), edit("one", "two", receipt="Error"), read("two")], "edit_receipt_not_confirmed"),
    ([read("aaa"), edit("aa", "ok"), read("oka")], "missing_or_ambiguous_target"),
    ([read("one"), edit("one", "two")], "missing_full_readback"),
    ([read("head\none"), edit("one", "two"), read("head\ntwo", offset=2)], "missing_full_readback"),
    ([read("head\none"), edit("one", "two"), read("drift\ntwo")], "readback_mismatch"),
    ([read("one"), edit("one", "two"), read("two", path="other")], "missing_full_readback"),
])
def test_unsupported_or_conflicting_evidence_withholds_the_whole_patch_set(events, reason):
    report = replay_agent_edits(transcript(
        read("a", path="valid"), edit("a", "b", path="valid"), read("b", path="valid"), *events))
    assert report["status"] == ("mismatch" if reason == "readback_mismatch" else "unverified")
    assert report["reason"] == reason
    assert report["compact_edits"] == [] and report["lessons"] == []
