"""Exercise a single author assignment and its rollback across both reviewed fields."""
import json
from types import SimpleNamespace

import pytest

from lib.bootstrap import review_evolution
from lib.contexts.review.application.review_candidate import ReviewCandidate
from lib.contexts.review.contracts import guided_release_valid
from lib.contexts.workflows.domain.dialogue import dialogue_digest
from lib.contexts.workflows.infrastructure.production_lead import freeze_run_options
from test_generation_node_use_cases import ANSWER
from test_guided_review import mock_llm_server, setup_guided
from test_reading_restore import edited_reading


@pytest.fixture(autouse=True)
def repeated_claim(monkeypatch):
    # Put the same bad inference into the author's answer before the draft is archived.
    monkeypatch.setattr("test_reading_restore.ANSWER", ANSWER + "否则一定会烧毁设备。")


@pytest.mark.parametrize("undo", [False, True])
def test_editor_delegates_both_copies_and_can_undo_the_whole_assignment(edited_reading, monkeypatch, undo):
    port, first, _, author = edited_reading
    config = port.recipe["review_repair"]
    config.update(admission_version=1, reading_admission_version=1, score_threshold=1.0)
    port.recipe["guided_review"]["admission"] = {"version": 1}
    freeze_run_options(port.recipe, objective="解释操作顺序", reading_composition=True)
    reason = "题面只说操作顺序，不能推出违规必然烧毁设备。"
    plan = [("record_reading_basis", dict(judgment="先断电，再检查线路，完成维护后记录结果。")),
            ("delegate_revision", dict(anchor="U1.2", defect="R1.3", also_repair=["A1.2"],
                                       retain="R1.2" if undo else '["R1.2", "A1.1"]', reason=reason))]
    if undo:
        plan.extend([("rollback", dict(restore=["previous"], reason="撤回整组修改。")),
                     ("hold", dict(reason=reason))])
    else:
        plan.append(("admit", dict(grade="S", reason="推导和答复均已限定在操作要求。",
                                   checks=[dict(premise="U1.2", inference="R1.3", claim="A1.2", test=reason)])))

    def reply(name, arguments):
        return {"assistant": {"role": "assistant", "content": "", "tool_calls": [
            {"id": name, "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}]}}

    def decide(key, role, messages, tools, **kwargs):
        offered = {t["function"]["name"]: t["function"] for t in tools}
        name, arguments = plan.pop(0)
        assert name in offered
        if name == "delegate_revision":
            assert name in offered["edit_passage"]["description"]
            assert "also_repair" in offered[name]["description"]
        return reply(name, arguments)

    monkeypatch.setattr(review_evolution, "review_evolution_tool_transport",
                        lambda _: SimpleNamespace(prepared_tool_turn=decide))
    reasoning = "原文未说明违规后的具体后果。"
    answer = "材料没有说明设备一定会损坏。"
    assignments = []

    def revise(key, session, messages, tool):
        assert tool["function"]["name"] == "revise_reading"
        if not undo:
            assert json.dumps("A1.1") in messages[-1]["content"] and ANSWER in messages[-1]["content"]
        assignments.append(key)
        return reply("revise_reading", dict(action="replace", primary=reasoning, A1_2=answer, reason=""))

    author.edit_passage = revise
    final, = ReviewCandidate(port, port.recipe).execute({"target": "sft", "record": first})
    assert not plan and len(assignments) == 1
    original = first["messages"][-1]
    assert final["reviewed_first_draft"]["record"]["messages"][-1] == original
    revised = final["guided_review"]["attempts"][1]["payload"]["messages"][-1]
    assert revised["reasoning_content"] == original["reasoning_content"].removesuffix("否则一定会烧毁设备。") + reasoning
    assert revised["content"] == ANSWER + answer
    if undo:
        assert final["messages"] == first["messages"] and final["status"] == "quarantined"
        return
    payload = port.payload("sft", final)
    assert guided_release_valid(final, payload, config)
    first_hint = final["guided_review"]["attempts"][0]["hint"]
    assert first_hint["protected"]["A1.1"] == ANSWER.strip()
    final["guided_review"]["attempts"][0]["revision"]["passage_edit"]["replacements"]["A1.2"] = "越权改稿。"
    final["review_repair"]["guided_sha256"] = dialogue_digest(final["guided_review"])
    assert not guided_release_valid(final, payload, config)
