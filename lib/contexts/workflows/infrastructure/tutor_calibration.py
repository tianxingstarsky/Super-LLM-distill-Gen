"""Replay local exercise receipts before opening labels or accepting an operator assessment."""
from hashlib import sha256
import json
from pathlib import Path
import random
from types import SimpleNamespace

from lib.prompts.workflow_tutor_evidence import STEP_REVIEW_VERSION, VERSIONS
from ..domain.tutor_assessment import first_error, ordered_step_verdict
from ..domain.tutor_calibration import benchmark_scores, correction_scores
from .tutor_dialogue_records import RecordedDialogue, _digest, _read, _teacher_case, replay_teacher_case


def sample_processbench(source, output, *, seed, per_group=1):
    """Prepare disjoint model input and label files from the official four JSON splits."""
    if type(per_group) is not int or per_group < 1:
        raise ValueError("Select at least one item per group")
    items, questions, labels = [], [], {}
    for i, split in enumerate(("gsm8k", "math", "olympiadbench", "omnimath")):
        raw = (Path(source) / (split + ".json")).read_bytes()
        digest = sha256(raw).hexdigest()
        data = json.loads(raw)
        for correct in (False, True):
            group = sorted((r for r in data if (r["label"] == -1) == correct), key=lambda r: r["id"])
            for row in random.Random(seed + 2 * i + correct).sample(group, per_group):
                key = row["id"]
                if key in labels:
                    raise ValueError("Duplicate ProcessBench ID")
                labels[key] = row["label"]
                questions.append(dict(case_id=key, question=row["problem"], steps=row["steps"]))
                items.append(dict(id=key, source=split, sha256=digest))
    random.Random(seed).shuffle(questions)
    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    with (output / "blind.jsonl").open("x", encoding="utf-8") as stream:
        for row in questions:
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")
    (output / "labels.json").write_text(json.dumps(labels, sort_keys=True), encoding="utf-8")
    (output / "selection.json").write_text(json.dumps(dict(seed=seed, items=items)), encoding="utf-8")


def _batch(run, *, indexed):
    manifest = _read(run / "manifest.json")
    if (manifest.get("work_unit") not in VERSIONS or not manifest.get("cases")
            or any(("step_count" in c) != indexed for c in manifest["cases"])):
        raise ValueError("Expected a matching evidence-review batch")
    if indexed and (manifest.get("repair_existing") or manifest.get("max_calls") > 2
                    or any("reference" in c or "revision" in c for c in manifest["cases"])):
        raise ValueError("Benchmark requires blind review without revisions or references")
    return manifest


def _reread_step_order(run, manifest, case, receipts):
    """Run the full decision logic on a verified legacy response. Never send requests or replace a verdict."""
    if manifest.get("step_review") != "first-error/2" or len(receipts) != 1 or receipts[0]["role"] != "reviewer":
        return None
    content = receipts[0]["response"]["choices"][0]["message"]["content"]
    if not content or content == ordered_step_verdict(content):
        return None
    endpoint = SimpleNamespace(model=manifest["model"], cap=manifest["max_tokens"])
    port = RecordedDialogue(run / case["case_id"], endpoint, replay_only=True, task=manifest["task_profile"],
                            effort=manifest["reasoning_effort"])
    try:
        reread = _teacher_case(port, dict(manifest, step_review=STEP_REVIEW_VERSION), case, None,
                               manifest["version"], None)
    except ValueError:
        # A missing supplemental receipt cannot be replaced by a prediction.
        return None
    if port.chain == [_digest(r) for r in receipts] and len(reread["reviews"]) == 1:
        return reread["reviews"][0].get("first_error")
    return None


def score_tutor_benchmark(run, labels):
    run = Path(run)
    manifest = _batch(run, indexed=True)
    predictions = []
    for case in manifest["cases"]:
        outcome, receipts = replay_teacher_case(run, manifest, case)
        review = outcome["reviews"][0] if len(outcome["reviews"]) == 1 else {}
        prediction = first_error(review, case["step_count"]) if "first_error" in review else None
        if not review and outcome["status"] == "invalid_review":
            prediction = _reread_step_order(run, manifest, case, receipts)
        predictions.append(dict(case_id=case["case_id"], step_count=case["step_count"],
                                original_prediction=review.get("first_error"), prediction=prediction,
                                status=outcome["status"], calls=len(receipts), receipts=outcome["receipts"]))
    return dict(manifest_sha256=_digest(manifest), **benchmark_scores(predictions, _read(Path(labels))))


def inspect_tutor_revisions(run):
    run = Path(run)
    manifest = _batch(run, indexed=False)
    cases = []
    for case in manifest["cases"]:
        outcome, receipts = replay_teacher_case(run, manifest, case)
        # A malformed or missing verdict must not make the preceding author's work disappear.
        delivered = {0: case["teacher_work"]} if "teacher_work" in case else {}
        for call, receipt in enumerate(receipts, 1):
            if receipt["role"] != "teacher":
                continue
            choice = receipt["response"]["choices"][0]
            message = choice["message"]
            if (choice["finish_reason"] == "stop" and not message.get("tool_calls")
                    and (message.get("content") or "").strip()):
                delivered[call] = message["content"]
        drafts = [dict(draft_call=call, answer=answer, answer_sha256=sha256(answer.encode()).hexdigest(),
                       outcome="", evidence="") for call, answer in delivered.items()]
        complete = bool(drafts and drafts[-1]["answer"] == outcome["teacher_work"]
                        and outcome["status"] not in ("incomplete_output", "missing_draft"))
        cases.append(dict(case_id=case["case_id"], question=case["question"], receipts=outcome["receipts"],
                          complete=complete, drafts=drafts))
    return dict(version="tutor-revisions/1", manifest_sha256=_digest(manifest), cases=cases)


def score_tutor_revisions(run, form):
    expected = inspect_tutor_revisions(run)
    if not isinstance(form, dict) or not isinstance(form.get("cases"), list):
        raise ValueError("Expected an inspection form")
    try:
        stripped = dict(form, cases=[dict(c, drafts=[dict(r, outcome="", evidence="") for r in c["drafts"]])
                                     for c in form["cases"]])
    except (TypeError, KeyError, ValueError) as exc:
        raise ValueError("Invalid inspection form") from exc
    if _digest(stripped) != _digest(expected):
        raise ValueError("The frozen batch, receipts or draft changed after inspection")
    return dict(assessment_sha256=_digest(form), **correction_scores(form["cases"]))
