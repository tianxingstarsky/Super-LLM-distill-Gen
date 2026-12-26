"""Read original pixels independently of the author and reuse that observation per run."""
from threading import Lock
from base64 import b64decode

from lib.contexts.models.contracts import ModelJSONError, ModelOutputLimitError, ModelStreamError
from lib.infrastructure.workflow_store import digest
from .image_landmarks import measure_landmarks


_READ_LOCKS = tuple(Lock() for _ in range(64))
_FIELDS = ("observations", "limits")
_SCHEMA = {"type": "object", "properties": {k: {"type": "string"} for k in _FIELDS},
           "required": list(_FIELDS), "additionalProperties": False}


def _chart_table(item):
    """Expose chart units to the model. Raw downward pixel coordinates stay in the geometry checkpoint."""
    if item.get("curve_samples"):
        return {**item, "measurement_note": (
            "同一列的色带中心位置，像素 y 向下增大。先在相应子图辨认线型和网格标签，"
            "线性轴上用到两条邻线的距离占格距的比例估读。色带可能重合，不代表其他细线或精确终值。")}
    axis = item.get("axis_ocr")
    if not axis:
        return item
    rows = []
    for color, values in axis["series_if_linear"].items():
        for point in values:
            line = f"{color}  横轴标签 {point['tick']} → 纵轴估值 {point['value']:g}"
            if overlap := point.get("within_stroke"):
                line += f"  与 {', '.join(overlap)} 参考线在线宽内重叠，严格高低不可辨"
            rows.append(line)
    for color, values in axis["horizontal_if_linear"].items():
        rows.extend(f"{color} 水平参考线 → 纵轴估值 {v:g}" for v in values)
    return {"image": item["image"], "axis_ocr": {
        "scope": "仅假设纵轴线性。横轴按印刷标签配对，不作插值。原图可用于核对标签是否识别正确。",
        "y_tick_labels": [v["label"] for v in axis["y_ticks"]], "readings": rows}}


def independent_image_read(runtime, role, images):
    """The network request has no question, transcription, examples, answer or grades."""
    policy = runtime.recipe["visual_review"]
    active = getattr(runtime._local, "visual_inputs", None)
    if not active or tuple(images) != active[0] or len(images) != len(active[1]):
        raise ValueError("training_image_binding_mismatch")
    curves = policy.get("curve_samples_version") == 1
    ref = digest([policy["read"], policy.get("read_axes"), images, role, _SCHEMA,
                  "grid-v8" if curves else "grid-v7"])
    key = ["visual_readback_v1", ref]
    # Different questions can reach the same chart concurrently.
    with _READ_LOCKS[int(ref[:4], 16) % len(_READ_LOCKS)]:
        cached = runtime.checkpoint_has(["call", key])
        def locate():
            return [{"image": i, **marks} for i, url in enumerate(active[1], 1)
                    if (marks := measure_landmarks(b64decode(url.split(",", 1)[1])))
                    and (curves or not marks.get("curve_samples"))]
        landmarks = runtime.checkpoint(["visual_landmarks_v6" if curves else "visual_landmarks_v5", images], locate)
        instruction = policy["read"]
        if len(landmarks) == len(images) and all(item.get("axis_ocr") for item in landmarks):
            instruction = policy.get("read_axes", instruction)
        landmarks = [_chart_table(item) for item in landmarks]
        try:
            notes = runtime.ask(key, role, "workflow.visual_readback", {"landmarks": landmarks},
                instruction=instruction, model_stage="review", allow_reasoning_fallback=False,
                structured_response_attempts=1, response_schema=_SCHEMA)
        except (ModelJSONError, ModelOutputLimitError, ModelStreamError):
            return None
    if (not isinstance(notes, dict) or set(notes) != set(_FIELDS)
            or not all(isinstance(notes[k], str) for k in _FIELDS) or not notes["observations"].strip()):
        return None
    runtime.event("visual_readback", images=images, cached=cached, read_sha256=ref)
    # Normalized displacements are not readings. Once calibrated by the reader,
    # retain pixel coordinates for remeasurement, never offer a second, unitless
    # set of numbers to the writer or adjudicator as if it were another series.
    coordinates = [{k: v for k, v in item.items() if k != "gaps_up_from_lower_interior_line"}
                   for item in landmarks]
    return {"images": images, "checkpoint_sha256": digest(["call", key]), "landmarks": coordinates, **notes}


def locate_review_quotes(runtime, key, role, payload, raw, details, *, instruction, delivery=False):
    """Let the same reviewer bind paraphrased feedback to exact spans, without regrading."""
    from lib.domain.workflow_quality import canonical
    from ..domain.guided_review import review_quote_options

    if delivery:
        from ..domain.answer_delivery import delivery_quote_options
        choices = delivery_quote_options(payload["candidate"]["turns"], raw)
    else:
        choices = review_quote_options(payload["candidate"]["turns"], raw)
    if not choices:
        return raw, details
    fields = {field: {"type": "string", "enum": [*options, ""]} for field, options in choices.items()}
    schema = {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}
    note = ("上一份修改意见有引文定位不到。请只补对应的原句编号，不重新打分。"
            "defect 选最早需要改的那一句，retain 选要保留的另一句。无法核实就填空。")
    if delivery:
        note = ("退回结论和核查内容已保留。原来的保留引文无效。anchor 请选择对应的用户原句 U 编号，"
                "retain 请选择同轮另一条成立的回答 A 编号，不能选被指出有误的句子。不能确认时填空。")
    exchange = ({"role": "assistant", "content": canonical(raw)},
                {"role": "system", "content": note})
    patch_key = ["visual_review_quotes", key, digest([exchange, schema])]
    patch = runtime.ask(patch_key, role, "workflow.review_score", payload, model_stage="review",
        prompt_stage="review", instruction=instruction, allow_reasoning_fallback=False,
        response_schema=schema, structured_response_attempts=1, review_exchange=exchange)
    receipt = {**details, "original_submission": raw, "visual_review_quotes": {
        "key": patch_key, "feedback": note, "references": patch}}
    if (not isinstance(patch, dict) or set(patch) != set(choices)
            or any(not isinstance(ref, str) or ref not in choices[k] for k, ref in patch.items())):
        return raw, receipt
    resolved = {**raw, **{k: choices[k][ref] for k, ref in patch.items()}}
    if not delivery and resolved["retain"] and (resolved["retain"] in resolved["defect"] or resolved["defect"] in resolved["retain"]):
        return raw, receipt
    return resolved, receipt
