import json
from unittest.mock import Mock

import pytest

from lib.contexts.workflows.application.tutor_geometry_review import geometry_review, local_repair

from lib.contexts.workflows.domain.tutor_geometry_evidence import corrected_relation, geometry_findings


DRAWING = """<svg xmlns="http://www.w3.org/2000/svg">
<desc>下底 AB 各段（AM、MB）</desc>
<g id="given">
  <polygon points="50,50 250,50 250,200"/>
  <text x="42" y="40">A</text><text x="258" y="40">B</text><text x="258" y="214">C</text>
</g><g id="aux">
  <polygon points="50,50 150,50 150,125"/>
  <text x="150" y="40">M</text><text x="140" y="135">N</text>
  <circle cx="350" cy="50" r="3"/><text x="350" y="40">P</text>
</g></svg>"""


def test_conflicts_in_svg_and_proof_keep_the_original_field_and_literal_quote():
    svg = DRAWING.replace("AM、MB", "AM、MB、BC、BP")
    proof = r"由图得 $\triangle ANM\sim\triangle ABC$。点 P = (3,0)，在 AB 的反向延长线上。"
    correspondence, direction, membership = geometry_findings(svg, proof)
    assert correspondence["kind"] == "triangle_correspondence"
    assert "36.87°、53.13°、90.00°" in correspondence["evidence"]
    assert direction["kind"] == "extension_direction"
    assert "t=1.5000" in direction["evidence"]
    assert corrected_relation(direction["quote"], "P 在 AB 的延长线上") == direction["quote"].replace("反向", "")
    assert membership["kind"] == "base_membership"
    assert "C 为 150.00" in membership["evidence"] and "P 为 100.00" in membership["evidence"]
    for entry in (correspondence, direction):
        assert entry["field"] == "answer" and entry["quote"] in proof
    assert membership["field"] == "svg" and membership["quote"] in svg
    assert not geometry_findings(DRAWING, "△AMN ∽ △ABC。P 在 BA 的反向延长线上。P 在 AB 的延长线上。")


def test_congruence_needs_equal_size_and_unique_vertex_order():
    assert not geometry_findings(DRAWING, "△ANM ≌ △ABC")
    conflict, = geometry_findings(DRAWING, r"\triangle CAB\cong\triangle ABC")
    assert conflict["kind"] == "triangle_correspondence"
    assert not geometry_findings(DRAWING.replace("250,200", "250,250").replace("214", "264"),
                                 "△CAB ≌ △ABC")


@pytest.mark.parametrize(("old", "new"), [
    ('<g id="aux">', '<g transform="translate(1 2)">'),
    ('<g id="given">', '<g style="transform:scale(2)">'),
    ('>M</text>', '>X</text>'),
    ('</svg>', '<text x="10" y="10">M</text></svg>'),
    ('</svg>', '<circle cx="160" cy="55" r="2"/></svg>'),
    ('150,125', '150,125 20'),
    ('150,125', '150,145'),  # no geometric basis to infer a permutation
])
def test_unsupported_or_ambiguous_drawings_do_not_trigger_a_claim(old, new):
    assert not geometry_findings(DRAWING.replace(old, new), "△ANM ∽ △ABC")


def test_geometry_patch_keeps_original_conversation_and_only_amends_a_bound_relation():
    initial = [{"role": "user", "content": "先构图"}, {"role": "assistant", "content": DRAWING},
               {"role": "user", "content": "给出证明"}]
    draft = "根据角的关系，△ANM ∽ △ABC。由此得出比例。"
    correct = draft.replace("ANM", "AMN")
    review = geometry_review(DRAWING, {"A": correct, "B": draft})
    assert set(review) == {"B"}
    port = Mock()
    for findings, work in [([dict(field="svg")], draft), (review["B"], draft * 2)]:
        assert not local_repair(port, 3, initial, work, "", findings)[1]["attempted"]
    port.submit.assert_not_called()

    def submit(edits):
        call = {"id": "patch", "type": "function", "function": {"name": "patch_geometry_answer",
                "arguments": json.dumps(dict(edits=edits))}}
        port.submit.return_value = {"finish_reason": "tool_calls", "message": {
            "role": "assistant", "tool_calls": [call]}}
        return local_repair(port, 3, initial, draft, "请核对顶点对应关系", review["B"])

    change = dict(id="g1", new_text="△AMN ∽ △ABC")
    revised, receipt = submit([change])
    assert revised == correct and receipt["patch"]["semantic_status"] == "not_assessed"
    index, role, messages, tools = port.submit.call_args.args
    assert (index, role, len(tools)) == (3, "teacher", 1)
    assert messages[:-2] == initial and messages[-2] == {"role": "assistant", "content": draft}
    assert messages[-1]["name"] == "workflow" and review["B"][0]["quote"] in messages[-1]["content"]
    assert submit([dict(id="g2", new_text="结论")])[0] is None
    assert submit([dict(id="g1", new_text=correct)])[0] is None
    assert submit([dict(id="g1", new_text="△AMN")])[0] == correct
    assert submit([dict(id="g1", new_text="△AMP")])[0] is None
