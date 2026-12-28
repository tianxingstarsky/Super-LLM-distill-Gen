"""A repair is a proposal until the same author confirms the actual two-channel result."""
from copy import deepcopy
import json

from lib.contexts.workflows.application.preview_document_edit import preview_document_edit
from lib.contexts.workflows.domain.document_preview import preview_valid


ORIGINAL = {"role": "assistant", "content": "共两组。甲组全通过。乙组待测。",
            "reasoning_content": "分开看。甲组全合格。"}
HINT = {"turn": 1, "passage": "甲组全通过。", "preserve": "乙组待测。",
        "sections": [{"refs": ["A1.2"], "note": "核对甲组失败数"}]}
SESSION = {"messages": [{"role": "user", "content": "甲组有一项失败。乙组还没测。"}]}
POLICY = {"max_calls": 5, "instruction": "核对原始证据和两处落点。"}


def proposal(answer, reasoning="甲组有一项失败。"):
    return "revise_document", {"edits": [{"ref": "A1.2", "new_text": answer},
                                         {"ref": "R1.2", "new_text": reasoning}],
                               "reasoning_ref": "R1.2", "notes": "只处理甲组。"}


CONFIRM = "confirm_document", {"notes": "两处都保留甲组的一项失败，乙组未变。"}


class Teacher:
    def __init__(self, *actions):
        self.actions = iter(actions)
        self.requests = []

    def recall_document_reasoning(self, fragments, queries):
        assert set(fragments) == {"R1.1", "R1.2"}
        assert queries == ["甲组全通过。", "核对甲组失败数"]
        return ["R1.2", "R1.1"]

    def edit_document(self, key, session, messages, tools, *, opening):
        assert opening and session == SESSION and messages[0] == SESSION["messages"][0]
        self.requests.append((messages, [t["function"]["name"] for t in tools]))
        name, patch = next(self.actions)
        return {"assistant": {"role": "assistant", "reasoning_content": "本次核对记录。",
            "content": "", "tool_calls": [{"id": f"step-{len(self.requests)}", "type": "function",
                "function": {"name": name, "arguments": json.dumps(patch)}}]}}


def test_reject_then_preview_revise_and_confirm_in_one_conversation():
    before = deepcopy(ORIGINAL)
    teacher = Teacher(proposal("甲组全通过。"), proposal("甲组有失败。"), proposal("甲组一项失败。"), CONFIRM)
    result = preview_document_edit(teacher, "example", SESSION, before, HINT, "核对",
                                   dict(POLICY, recall_reasoning=True))
    assert before == ORIGINAL and len(SESSION["messages"]) == 1
    assert len(teacher.requests) == 4
    for i, (messages, tools) in enumerate(teacher.requests[1:], 1):
        assert messages[:-2] == teacher.requests[i - 1][0]
        assert messages[-2]["reasoning_content"] == "本次核对记录。"
        assert messages[-1]["role"] == "tool" and messages[-1]["tool_call_id"] == f"step-{i}"
        feedback = json.loads(messages[-1]["content"])
        if i == 1:
            assert feedback["comparison"][0]["unchanged"] and "confirm_document" not in tools
        else:
            assert feedback["reasoning_changed"] and feedback["answer_changed"]
            assert feedback["related_reasoning"] == {"R1.2": "甲组有一项失败。", "R1.1": "分开看。"}
            assert "乙组待测。" in feedback["in_context"]["answer"][0]
            assert "confirm_document" in tools
    updated = dict(before, content="共两组。甲组一项失败。乙组待测。", reasoning_content="分开看。甲组有一项失败。")
    assert preview_valid(before, updated, HINT, result["passage_edit"])
    assert not preview_valid(before, {**updated, "content": ORIGINAL["content"]}, HINT, result["passage_edit"])
    assert not preview_valid(before, {**updated, "reasoning_content": ORIGINAL["reasoning_content"]},
                             HINT, result["passage_edit"])


def test_invalid_resubmission_cannot_confirm_an_earlier_preview_or_publish_on_exhaustion():
    teacher = Teacher(proposal("甲组一项失败。"), proposal("甲组全通过。"), CONFIRM)
    result = preview_document_edit(teacher, "example", SESSION, ORIGINAL, HINT, "核对", dict(POLICY, max_calls=3))
    assert "confirm_document" not in teacher.requests[-1][1]
    assert result["issue"] == "passage_revision_unavailable" and "passage_edit" not in result
    teacher = Teacher(proposal("甲组一项失败。"))
    result = preview_document_edit(teacher, "example", SESSION, ORIGINAL, HINT, "核对", dict(POLICY, max_calls=1))
    assert result["reason"] == "document_preview_unconfirmed"


def test_malformed_confirmation_can_retry_only_against_the_same_preview():
    invalid = ("confirm_document", {**CONFIRM[1], "reasoning_ref": "R1.2"})
    teacher = Teacher(proposal("甲组一项失败。"), invalid, CONFIRM)
    result = preview_document_edit(teacher, "example", SESSION, ORIGINAL, HINT, "核对", POLICY)
    messages, tools = teacher.requests[-1]
    assert "confirm_document" in tools
    assert json.loads(messages[-1]["content"])["written"] is False
    updated = dict(ORIGINAL, content=result["answer"], reasoning_content=result["reasoning"])
    edit = result["passage_edit"]
    assert preview_valid(ORIGINAL, updated, HINT, edit)
    edit["preview"]["steps"][1]["preview_sha256"] = "different"
    assert not preview_valid(ORIGINAL, updated, HINT, edit)


def test_last_edit_can_be_confirmed_or_deferred_without_a_new_draft():
    proposals = [proposal(f"甲组有一项失败，修订{i}。") for i in range(5)]
    for decision in (CONFIRM, ("defer_document", {"notes": "仍缺依据。"}), proposals[0]):
        teacher = Teacher(*proposals, decision)
        result = preview_document_edit(teacher, "test", SESSION, ORIGINAL, HINT, "核对", dict(POLICY, version=1))
        messages, tools = teacher.requests[-1]
        assert len(teacher.requests) == 6 and tools == ["confirm_document", "defer_document"]
        assert messages[-1]["tool_call_id"] == "step-5" and "修订4" in messages[-1]["content"]
        if decision == CONFIRM:
            updated = {"content": result["answer"], "reasoning_content": result["reasoning"]}
            assert preview_valid(ORIGINAL, updated, HINT, result["passage_edit"])
            result["passage_edit"]["preview"]["steps"][-1].pop("decision_only")
            assert not preview_valid(ORIGINAL, updated, HINT, result["passage_edit"])
        else:
            assert "answer" not in result
            assert result["reason"] == ("document_preview_deferred" if decision[0] == "defer_document"
                                        else "document_preview_invalid_decision")


def test_resuming_previous_changes_preserves_wire_text_and_cache_key():
    earlier = [{"turn": 1, "changes": [{"field": "answer", "old_text": "全合格", "new_text": "有失败"}]}]
    requests = []
    for state in (earlier, json.loads(json.dumps(earlier, sort_keys=True))):
        teacher = Teacher(proposal("甲组有一项失败。"), CONFIRM)
        preview_document_edit(teacher, "test", SESSION, ORIGINAL, HINT, "核对", POLICY, earlier=state)
        requests.append(teacher.requests)
    assert requests[0] == requests[1]
    assert requests[1][0][0][-1]["content"].endswith(json.dumps(earlier, ensure_ascii=False))


def test_parallel_edits_share_one_preview_but_require_separate_tool_replies():
    class ParallelTeacher(Teacher):
        def edit_document(self, *args, **kwargs):
            turn = super().edit_document(*args, **kwargs)
            if len(self.requests) == 1:
                calls = turn["assistant"]["tool_calls"]
                patch = json.loads(calls[0]["function"]["arguments"])
                for i, edit in enumerate(patch["edits"]):
                    call = deepcopy(calls[0])
                    call["id"] = f"part-{i}"
                    call["function"]["arguments"] = json.dumps(dict(patch, edits=[edit]))
                    calls[i:i+1] = [call]
            return turn

    teacher = ParallelTeacher(proposal("甲组一项失败。"), CONFIRM)
    result = preview_document_edit(teacher, "example", SESSION, ORIGINAL, HINT, "核对", POLICY)
    feedback = teacher.requests[-1][0][-2:]
    assert [m["tool_call_id"] for m in feedback] == ["part-0", "part-1"]
    view = json.loads(feedback[-1]["content"])
    assert view["answer_changed"] and view["reasoning_changed"]
    assert len(result["passage_edit"]["changes"]) == 2
