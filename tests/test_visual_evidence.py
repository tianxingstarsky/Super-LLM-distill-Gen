"""Offline checks at the boundary between image observation and answer review."""
import base64
import json
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import Mock

from PIL import Image, ImageDraw
import pytest

from lib.contexts.review.infrastructure.advisory_review import review_once
from lib.contexts.review.infrastructure.visual_evidence import independent_image_read
from lib.contexts.workflows.infrastructure.visual_requests import visual_scope
from lib.infrastructure import training_workflow as engine
from tests.test_visual_sources import prepare, workflow


@pytest.fixture(scope="session", autouse=True)
def mock_llm_server():
    """Neither transcription nor review needs an HTTP server."""
    yield


@pytest.fixture
def chart(tmp_path):
    path = tmp_path / "chart.png"
    canvas = Image.new("RGB", (256, 160), "white")
    draw = ImageDraw.Draw(canvas)
    for y in (10, 50, 110, 150):
        draw.line((8, y, 248, y), fill="gray")
    for x, y in ((40, 125), (128, 80), (216, 35)):
        draw.ellipse((x - 6, y - 6, x + 6, y + 6), fill="#3060c0")
    canvas.save(path)
    run = workflow(tmp_path, [path], targets=["multiturn"], backend="vision", model="writer",
                   package_review={"enabled": False}, review_repair={"mode": "auto", "max_rounds": 0})
    unit, = prepare(run)
    reader = SimpleNamespace(model="writer", usage={}, chat=Mock())
    runtime = engine.Workflow(tmp_path / "output", run.path.name, tmp_path, generator=reader)
    runtime.stage = "review"
    return runtime, unit, path


def test_readback_is_blind_and_shared_between_questions(chart):
    runtime, unit, path = chart
    notes = {"observations": "Three blue dots.", "limits": "No axis labels."}
    grade = {"keep": True, "grounded": True, "reasoning_valid": True, "correctness": 5,
             "scores": dict.fromkeys(("correctness", "reasoning", "grounding", "instruction", "safety"), 5),
             "reason": "The answer agrees with the image."}
    runtime.generator.chat.side_effect = [json.dumps(notes), json.dumps(grade), json.dumps(grade)]
    images = unit["images"]
    cases = (("How many dots?", "Three."), ("Which color?", "Blue."))
    reads = []
    for question, answer in cases:
        row = {"images": images, "qa_contract": {"visual_images": images}, "messages": [
            {"role": "user", "content": "<image>\n" + question}, {"role": "assistant", "content": answer}]}
        with visual_scope(runtime, images):
            review = review_once(runtime, "multiturn", row, {"teacher_evidence": unit["text"]}, "")
        assert review["status"] == "observed"
        reads.append(review["independent_image_read"])
    assert reads[0] == reads[1]
    assert reads[0]["images"] == images and notes.items() <= reads[0].items()
    assert [e["cached"] for e in runtime.state["events"] if e["kind"] == "visual_readback"] == [False, True]
    read, first, second = [call.args[0] for call in runtime.generator.chat.call_args_list]
    system, user = read
    assert system == {"role": "system", "content": runtime.recipe["visual_review"]["read"]}
    media, text = user["content"]
    assert base64.b64decode(media["image_url"]["url"].split(",")[1]) == path.read_bytes()
    assert unit["text"] not in text["text"]
    for (question, answer), messages in zip(cases, (first, second)):
        assert question not in text["text"] and answer not in text["text"]
        assert runtime.recipe["visual_review"]["verify"] in messages[0]["content"]
        image, task = messages[-1]["content"]
        assert image == media and question in task["text"] and answer in task["text"]
        payload = json.loads(task["text"])
        assert payload["source_evidence"] == {"source_kind": "original_images"}
        assert payload["independent_image_read"] == reads[0]


def test_readback_binds_numeric_landmarks_to_the_active_image(chart):
    runtime, unit, _ = chart
    images = unit["images"]
    runtime.generator.chat.return_value = json.dumps({"observations": "Rising dots.", "limits": ""})
    with visual_scope(runtime, images):
        result = independent_image_read(runtime, "generation", images)
        with pytest.raises(ValueError, match="training_image_binding_mismatch"):
            independent_image_read(runtime, "generation", ["other.png"])
    with pytest.raises(ValueError, match="training_image_binding_mismatch"):
        independent_image_read(runtime, "generation", images)
    marks, = result["landmarks"]
    assert marks["image"] == 1 and marks["size"] == [256, 160]
    assert marks["horizontal_y"] == [10, 50, 110, 150]
    assert marks["centers_xy_by_rgb"]["#3060c0"] == [[40, 125], [128, 80], [216, 35]]
    assert "gaps_up_from_lower_interior_line" not in marks
    initial = runtime.generator.chat.call_args.args[0][-1]["content"][-1]["text"]
    assert json.loads(initial[initial.index("{"):]) == {"landmarks": [
        {**marks, "gaps_up_from_lower_interior_line": {"#3060c0": [-0.25, 0.5, 1.25]}}]}


def test_image_delivery_tracks_individual_claims_and_cross_turn_errors():
    from lib.contexts.review.domain.answer_delivery import (
        delivery_feedback, index_delivery_checks, inspect_delivery, review_document, visual_recheck_refs,
    )
    draft = {"messages": [{"role": "user", "content": "<image>\n读数？"},
        {"role": "assistant", "content": "蓝色。约三秒。"},
        {"role": "user", "content": "能赶上吗？"}, {"role": "assistant", "content": "三秒能赶上。"}]}
    check = dict(turn=1, ok=True, quote="A1.1", basis="蓝色点", test="核对图例",
                 depends_on=0, finding="supported")
    wrong = dict(check, quote="A1.2", ok=False, basis="纵轴约四秒", finding="wrong_reading")
    propagated = dict(wrong, turn=2, quote="A2.1", depends_on=1, finding="inherited_error")
    raw = dict(checks=[propagated, check, wrong], anchor="读数", retain="A1.1", guidance="复核单位")
    turns = review_document(draft["messages"])
    wire = dict(raw, checks=[{k: v for k, v in c.items() if k != "turn"} for c in raw["checks"]])
    assert index_delivery_checks(wire, turns) == raw
    for bad in (dict(check, turn=2), {"quote": "A1.99"}, {"quote": "A1.1,A2.1"}):
        with pytest.raises(ValueError, match="invalid_delivery_check"):
            index_delivery_checks({"checks": [bad]}, turns)
    result = inspect_delivery(raw, draft, visual=True, retain_by_id=True)
    assert not result["passed"] and delivery_feedback(result, draft, retain_by_id=True)["focus"]["turn"] == 1
    corrected = [*draft["messages"]]
    corrected[1] = dict(corrected[1], content="蓝色。约四秒。")
    assert visual_recheck_refs([{"delivery": result, "payload": draft}], corrected) == ["A2.1"]
    for checks in ([wrong], [wrong, dict(propagated, depends_on=2)], [dict(wrong, ok=True), propagated],
                   [check, dict(wrong, quote="A1.1"), propagated]):
        with pytest.raises(ValueError):
            inspect_delivery(dict(raw, checks=checks), draft, visual=True)


def test_auto_director_links_image_sft_to_real_dpo(tmp_path):
    from tests.test_document_vision import image
    run = workflow(tmp_path, [image(tmp_path, "scene.png")], targets=["sft", "dpo"],
                   backend="vision", model="writer", node_generation={"sft": {"enabled": True, "answer_mode": "native_joint"}},
                   review_repair={"mode": "auto", "guided_rounds": 2}, preference_design={"reviewed_only": True})
    assert run.recipe["qa_director"]["enabled"]
    assert run.recipe["visual_preference_version"] == run.recipe["preference_source_review_version"] == 1
    assert run.recipe["revision_preference"]["version"] == 2
    assert "repair_check" in run.recipe["revision_preference"]["instruction"]
    assert run.recipe["visual_review"]["delivery"]
    assert run.recipe["visual_review"]["joint_delivery_version"] == 2
    assert run.recipe["visual_review"]["qwen4_joint_sampling"] == {"repetition_penalty": 1.05, "penalty_last_n": 512}


def test_blind_revision_shows_both_derivations_when_first_review_stopped_before_delivery():
    from lib.contexts.review.domain.revision_pairs import comparison_focus

    prompt = {"role": "user", "content": "哪些配置用时小于 0.30 秒？"}
    first = {"role": "assistant", "content": "两个达标。MQA 和 GQA。",
             "reasoning_content": "There are four rows. Most of them exceed that threshold."}
    second = {"role": "assistant", "content": "两个达标。MQA 0.24 秒，GQA 0.28 秒。",
              "reasoning_content": "There are four rows. Two of them exceed that threshold."}
    attempts = [
        {"payload": {"messages": [prompt, first]}, "observation": {"reason": "首评意见不对外展示"}},
        {"payload": {"messages": [prompt, second]}, "delivery": {"raw_response": {
            "checks": [{"turn": 1, "quote": "A1.1", "ok": True}]}}},
    ]
    row = {"chosen": [second], "rejected": [first], "preference_negative_source": {
        "version": 3, "turn": 1, "attempt": 0, "revision": {"guided_review": {"attempts": attempts}}}}
    focus = comparison_focus(row, {"chosen": "B", "rejected": "A"})
    assert focus == {
        "A": {"reasoning": ["Most of them exceed that threshold."], "answer": ["MQA 和 GQA。"]},
        "B": {"reasoning": ["Two of them exceed that threshold."], "answer": ["MQA 0.24 秒，GQA 0.28 秒。"]},
    }
    assert comparison_focus(row, {"chosen": "A", "rejected": "B"}) == {"A": focus["B"], "B": focus["A"]}


def test_repair_evidence_keeps_exact_lines_and_surfaces_shared_claims():
    from lib.contexts.review.domain.revision_pairs import bind_repair_quotes, common_claims

    source = "低档 0.5 秒。\n中档 0.8 秒。\n高档 2.5 秒。"
    pair = {"chosen": [{"content": source}], "rejected": [{"content": "旧稿：中档 0.8 秒。\n高档 2.7 秒。"}]}
    assert common_claims(pair) == ["中档 0.8 秒。"]
    proof = {"status": "resolved", "fix_quote": "低档 0.5 秒。... 高档 2.5 秒。"}
    assert bind_repair_quotes(pair, proof)["fix_quote"] == source
    for quote in ("高档 2.5 秒。...低档 0.5 秒。", "低档 0.5 秒。... 高档 2.7 秒。", "低档 0...5 秒。"):
        assert bind_repair_quotes(pair, dict(proof, fix_quote=quote))["fix_quote"] not in source


@pytest.mark.parametrize("repeat", [True, False])
def test_visual_approval_and_repair_request_are_reconciled_in_the_same_conversation(repeat):
    from lib.contexts.review.application.review_dialogue import review_in_context

    payload = {"assessment": "guided_review", "independent_image_read": {"observations": "Two points"}}
    first = {"verdict": {"keep": True}, "task_notes": ["Correct the second point."]}
    final = first if repeat else {"verdict": {"keep": False}, "task_notes": first["task_notes"]}
    initial_turn = {"role": "assistant", "content": json.dumps(first)}
    submit = Mock(side_effect=[(first, {}, initial_turn), (final, {}, {})])
    assessment, _, details = review_in_context(["read"], payload, None, submit, lambda raw: raw)
    assert submit.call_count == 2 and assessment == final
    prior, question = submit.call_args.args[1]
    assert prior == initial_turn and question["role"] == "system"
    receipt = details["review_dialogue"]
    assert receipt["first_response"] == first
    assert receipt["outcome"] == ("unresolved" if repeat else "withdrawn")


def test_visual_quote_recovery_only_binds_disputed_turn_without_changing_verdict():
    from lib.contexts.review.domain.answer_delivery import review_document
    from lib.contexts.review.infrastructure.visual_evidence import locate_review_quotes

    turns = review_document([{"role": "user", "content": "读数？"},
        {"role": "assistant", "content": "0.6 秒。"},
        {"role": "user", "content": "变化呢？"},
        {"role": "assistant", "content": "起点 0.55 秒。终点 0.81 秒。"}])
    raw = {"keep": False, "turn": 2, "defect": "0.55 → 0.81", "retain": "终点 0.81 秒。",
           "anchor": "变化呢？", "task_notes": ["重算增量。"]}
    runtime = Mock()
    payload = {"candidate": {"turns": turns}}
    for ref in ("A1.1", "A2.2", "", "A2.1"):
        runtime.ask.return_value = {"defect": ref}
        aligned, details = locate_review_quotes(runtime, ["review"], "judge", payload, raw, {}, instruction="read")
        assert details["original_submission"] == raw
        schema = runtime.ask.call_args.kwargs["response_schema"]
        assert schema["required"] == ["defect"]
        assert "A1.1" not in schema["properties"]["defect"]["enum"]
        assert aligned == ({**raw, "defect": "起点 0.55 秒。"} if ref == "A2.1" else raw)


def test_visual_approval_cannot_treat_a_range_as_a_verified_sentence():
    from lib.contexts.review.domain.guided_review import visual_approval_conflict

    turn = dict(turn=1, user={"U1.1": "读数？"}, reasoning={"R1.1": "刻度", "R1.2": "单位"},
                answer={"A1.1": "一秒。"})
    payload = {"assessment": "guided_review", "independent_image_read": {"images": ["chart.png"]},
               "candidate": {"turns": [turn]}}
    check = dict(turn=1, premise="U1.1", inference="R1.1-R1.2", claim="A1.1")
    assessment = {"verdict": {"keep": True}, "checks": [check]}
    assert visual_approval_conflict(payload, assessment)
    check["inference"] = "R1.1"
    assert not visual_approval_conflict(payload, assessment)


def test_thick_dashed_reference_uses_stroke_center_not_edge():
    from lib.contexts.review.infrastructure.image_landmarks import measure_landmarks

    image = Image.new("RGB", (512, 320), "white")
    draw = ImageDraw.Draw(image)
    for y in (20, 100, 220, 300):
        draw.line((10, y, 500, y), fill="gray")
    for x in range(10, 480, 16):
        draw.rectangle((x, 48, x + 9, 53), fill="#db5454")
    for x, y in ((50, 260), (260, 200), (460, 50)):
        draw.rectangle((x - 6, y - 6, x + 6, y + 6), fill="#3060c0")
    png = BytesIO()
    image.save(png, "PNG")
    marks = measure_landmarks(png.getvalue())
    assert marks["horizontal_y_by_rgb"]["#db5454"] == [50.5]
    assert marks["reference_y_bands"]["#db5454"] == [[48, 53]]
    assert marks["centers_xy_by_rgb"]["#3060c0"][-1] == [460, 50]


def test_tick_calibration_excludes_legend_and_declines_inconsistent_scales():
    from lib.contexts.review.infrastructure.chart_ticks import align_axes
    from lib.contexts.review.infrastructure.visual_evidence import _chart_table

    chart = {"size": [500, 320], "horizontal_y": [20, 100, 180, 260],
             "centers_xy_by_rgb": {"blue": [[80, 220], [130, 80], [250, 140], [410, 60]]},
             "horizontal_y_by_rgb": {"red": [60.5]}, "reference_y_bands": {"red": [[58, 63]]}}
    ticks = [("1", 55, 180), ("2", 56, 100), ("2", 80, 279), ("4", 250, 280), ("8", 410, 278)]
    result = align_axes(ticks, chart)
    assert [(s["tick"], s["value"]) for s in result["series_if_linear"]["blue"]] == [
        ("2", 0.5), ("4", 1.5), ("8", 2.5)]
    assert result["horizontal_if_linear"]["red"] == [2.49375]
    assert result["series_if_linear"]["blue"][-1]["within_stroke"] == ["red"]
    view = _chart_table({"image": 1, "axis_ocr": result, **chart})["axis_ocr"]
    assert "横轴标签 4 → 纵轴估值 1.5" in view["readings"][1]
    assert "在线宽内重叠" in view["readings"][2]
    assert "centers_xy_by_rgb" not in view and "260" not in str(view)
    assert align_axes(ticks[1:], chart) is None
    assert align_axes(ticks + [("9", 55, 20)], chart) is None


def test_visual_delivery_can_rebind_a_conflicting_retention_without_regrading():
    from lib.contexts.review.infrastructure.review_evolution_request import request_answer_delivery
    runtime = Mock()
    runtime.client.return_value = SimpleNamespace(strata_json_schema=True)
    payload = {"assessment": "answer_delivery", "independent_image_read": {"images": ["chart.png"]},
               "candidate": {"messages": [{"role": "user", "content": "哪条更高？"},
                                            {"role": "assistant", "content": "蓝线。明显高于红线。"}]}}
    wrong = {"turn": 1, "ok": False, "quote": "A1.2", "basis": "重叠", "test": "比较色带",
             "depends_on": 0, "finding": "wrong_reading"}
    raw = {"checks": [wrong], "anchor": "明显高于红线。", "retain": "A1.2", "guidance": "核对线宽。"}
    runtime.ask.side_effect = [raw, {"anchor": "U1.1", "retain": "A1.1"}]
    result, final, receipt = request_answer_delivery(runtime, ["check"], "judge", payload,
        {"version": "answer-delivery/3", "system": "检查交付", "visual": True})
    assert not result["passed"] and final == {**raw, "anchor": "哪条更高？", "retain": "A1.1"}
    assert receipt["original_submission"] == raw and runtime.ask.call_count == 2
    offered = runtime.ask.call_args.kwargs["response_schema"]["properties"]
    assert set(offered) == {"anchor", "retain"} and "A1.2" not in offered["retain"]["enum"]
