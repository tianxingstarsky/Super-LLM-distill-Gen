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
