"""Replay local exercise receipts before opening labels or accepting an operator assessment."""
from hashlib import sha256
import json
from pathlib import Path
import random
from types import SimpleNamespace

from filelock import FileLock

from lib.io_utils import atomic_json
from lib.prompts.workflow_tutor_evidence import CALIBRATION_VERSION, ORDERED_STEPS, REVIEW_SESSION, VERSIONS
from ..application.tutor_dialogue import DEFAULT_MAX_CALLS
from ..application.tutor_learning import coach_reviewer
from ..domain.tutor_assessment import first_error, ordered_step_verdict
from ..domain.tutor_calibration import benchmark_scores, correction_scores, paired_review_scores, review_feedback_scores
from .tutor_dialogue_records import RecordedDialogue, _digest, _read, _teacher_case, question_key, replay_teacher_case


def sample_processbench(source, output, *, seed, per_group=1, exclude=()):
    """Prepare disjoint model input and label files from the official four JSON splits."""
    if type(per_group) is not int or per_group < 1:
        raise ValueError("Select at least one item per group")
    items, questions, labels = [], [], {}
    seen_ids, seen_questions, prior_files = set(), set(), []
    for path in exclude:
        raw = Path(path).read_bytes()
        prior_files.append(sha256(raw).hexdigest())
        for line in raw.decode("utf-8-sig").splitlines():
            row = json.loads(line)
            seen_ids.add(row["case_id"])
            seen_questions.add(question_key(row["question"]))
    for i, split in enumerate(("gsm8k", "math", "olympiadbench", "omnimath")):
        raw = (Path(source) / (split + ".json")).read_bytes()
        digest = sha256(raw).hexdigest()
        data = json.loads(raw)
        for correct in (False, True):
            group = sorted((r for r in data if (r["label"] == -1) == correct), key=lambda r: r["id"])
            rng = random.Random(seed + 2 * i + correct)
            # Preserve the original draw. Only replace collisions, never sample by model score.
            selected = rng.sample(group, per_group)
            if prior_files:
                drawn = {r["id"] for r in selected}
                extras = [r for r in group if r["id"] not in drawn]
                rng.shuffle(extras)
                candidates = selected + extras
                selected = []
                for row in candidates:
                    key = question_key(row["problem"])
                    if row["id"] in seen_ids or key in seen_questions:
                        continue
                    seen_questions.add(key)
                    seen_ids.add(row["id"])
                    selected.append(row)
                    if len(selected) == per_group:
                        break
                if len(selected) != per_group:
                    raise ValueError(f"Too few fresh exercises in {split}")
            for row in selected:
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
    selection = dict(seed=seed, items=items)
    if prior_files:
        selection["excluded_inputs_sha256"] = prior_files
    (output / "selection.json").write_text(json.dumps(selection), encoding="utf-8")


def _batch(run, *, indexed):
    manifest = _read(run / "manifest.json")
    if (manifest.get("work_unit") not in VERSIONS or not manifest.get("cases")
            or any(("step_count" in c) != indexed for c in manifest["cases"])):
        raise ValueError("Expected a matching evidence-review batch")
    session = manifest.get("review_session") == REVIEW_SESSION and manifest.get("focused_steps")
    if indexed and (manifest.get("repair_existing") or manifest.get("max_calls") > (DEFAULT_MAX_CALLS if session else 2)
                    or any("reference" in c or "revision" in c for c in manifest["cases"])):
        raise ValueError("Benchmark requires blind review without revisions or references")
    return manifest


def _coaching_plan(sources, rounds, endpoint, prior):
    if not isinstance(rounds, list) or not rounds:
        raise ValueError("Supply one or more rounds of review findings")
    batches = [(Path(path), _batch(Path(path), indexed=True)) for path in sources]
    profiles = {_digest(m["task_profile"]) for _, m in batches}
    if len(profiles) != 1 or any(m["model"] != endpoint.model for _, m in batches):
        raise ValueError("Review coaching requires the same model and task profile")
    profile = profiles.pop()
    if prior and (prior["profile"] != profile or prior["model"] != endpoint.model):
        raise ValueError("Incompatible parent review calibration")
    seen = set(prior["questions"] if prior else ())
    lessons = []
    for group in rounds:
        if not isinstance(group, list) or not group:
            raise ValueError("Each coaching round needs verified cases")
        exercises = []
        for item in group:
            if (not isinstance(item, dict)
                    or item.get("kind") not in ("miss", "false_alarm", "location", "disputed", "review_error")
                    or not isinstance(item.get("evidence"), str) or not item["evidence"].strip()):
                raise ValueError("Explain the disagreement with independent evidence")
            matches = [(path, m, c) for path, m in batches for c in m["cases"] if c["case_id"] == item.get("case_id")]
            if len(matches) != 1:
                raise ValueError("Unknown or ambiguous calibration exercise")
            path, manifest, case = matches[0]
            if "review_memory" in manifest and manifest["review_memory"] != prior:
                raise ValueError("Select the frozen reviewer note from this run as the parent")
            key = question_key(case["question"])
            if key in seen:
                raise ValueError("Duplicate calibration question")
            seen.add(key)
            outcome, receipts = replay_teacher_case(path, manifest, case)
            exercises.append(dict(case_id=case["case_id"], receipts=outcome["receipts"],
                                  question=case["question"], draft=case["teacher_work"],
                                  reviews=[r["response"]["choices"][0]["message"]["content"] for r in receipts],
                                  kind=item["kind"], evidence=item["evidence"]))
        lessons.append(exercises)
    return dict(version=CALIBRATION_VERSION, model=endpoint.model, max_tokens=endpoint.cap,
                profile=profile, parent=prior, rounds=lessons, questions=sorted(seen))


def _distill(directory, plan, endpoint, *, replay):
    port = RecordedDialogue(directory, endpoint, replay_only=replay, effort="high")
    parent = plan["parent"]
    note = coach_reviewer(port, plan["rounds"], prior=parent["note"] if parent else None,
                          feedback=plan.get("feedback"))
    if len(port.previous) > len(port.chain):
        raise ValueError("Unexpected review coaching receipts")
    return dict(version=plan["version"], model=endpoint.model, profile=plan["profile"], note=note,
                questions=plan["questions"], plan_sha256=_digest(plan), receipts=port.chain,
                parent_sha256=_digest(parent) if parent else None)


def read_review_memory(path):
    """Select an explicit, content-addressed proposal. No implicit 'latest' or model writes."""
    path = Path(path)
    memory = _read(path)
    plan = _read(path.parent / "coaching.json")
    if (path.name != _digest(memory) + ".json" or plan.get("version") != CALIBRATION_VERSION
            or memory.get("plan_sha256") != _digest(plan)):
        raise ValueError("Changed reviewer calibration")
    endpoint = SimpleNamespace(model=plan["model"], cap=plan["max_tokens"])
    if _distill(path.parent, plan, endpoint, replay=True) != memory:
        raise ValueError("Changed reviewer evidence")
    return memory


def _paired_coaching_plan(sources, control, form, endpoint, prior):
    """Bind confirmed mistakes to their own speaker. Never teach from scores or disputed claims."""
    if len(sources) != 1 or not control or not prior:
        raise ValueError("Select a paired trial, its control and its frozen parent note")
    trial, = sources
    scores = score_review_feedback(trial, control, form)
    by_case = {}
    for side in ("trial", "control"):
        for item in scores[side]["coaching_candidates"]:
            by_case.setdefault(item["case_id"], {})[side] = item["evidence"]
    if not by_case:
        raise ValueError("No confirmed review errors to learn from")
    groups = [[dict(case_id=key, kind="review_error", evidence=json.dumps(evidence, ensure_ascii=False))
               for key, evidence in by_case.items()]]
    plan = _coaching_plan([trial], groups, endpoint, prior)
    rows = {row["case_id"]: row for row in form["cases"]}
    for exercise in plan["rounds"][0]:
        key = exercise["case_id"]
        transcript = "turns" if form["version"] == "tutor-feedback/2" else "comment"
        exercise["reviews"] = {side: rows[key][side][transcript] for side in by_case[key]}
        exercise["receipts"] = {side: rows[key][side]["receipts"] for side in by_case[key]}
    plan["feedback_sha256"] = scores["form_sha256"]
    plan["questions"] = sorted(set(plan["questions"]) | {question_key(c["question"]) for c in rows.values()})
    return plan


def calibrate_reviewer(sources, rounds, directory, endpoint, *, parent=None, feedback=None,
                       control=None, assessments=None):
    prior = read_review_memory(parent) if parent else None
    if control is not None or assessments is not None:
        if feedback is not None or rounds:
            raise ValueError("Use only the verified pair for this update")
        plan = _paired_coaching_plan(sources, control, assessments, endpoint, prior)
    elif feedback is not None:
        if not prior or prior["model"] != endpoint.model or not feedback.strip() or sources or rounds:
            raise ValueError("Refining a note requires its original model, a parent and feedback only")
        plan = dict(version=CALIBRATION_VERSION, model=endpoint.model, max_tokens=endpoint.cap,
                    profile=prior["profile"], parent=prior, rounds=[], questions=prior["questions"],
                    feedback=feedback.strip())
    else:
        plan = _coaching_plan(sources, rounds, endpoint, prior)
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    with FileLock(directory / "batch.lock", timeout=0):
        frozen = directory / "coaching.json"
        if frozen.exists() and _read(frozen) != plan:
            raise ValueError("Cannot change a frozen reviewer calibration")
        if not frozen.exists():
            atomic_json(frozen, plan)
        memory = _distill(directory, plan, endpoint, replay=False)
        path = directory / (_digest(memory) + ".json")
        if not path.exists():
            atomic_json(path, memory)
        elif _read(path) != memory:
            raise ValueError("Changed reviewer calibration")
        return path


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
        reread = _teacher_case(port, dict(manifest, step_review=ORDERED_STEPS), case, None,
                               manifest["version"], None)
    except ValueError:
        # A missing supplemental receipt cannot be replaced by a prediction.
        return None
    if port.chain == [_digest(r) for r in receipts] and len(reread["reviews"]) == 1:
        return reread["reviews"][0].get("first_error")
    return None


def _predictions(run, manifest, comments=None):
    predictions = []
    for case in manifest["cases"]:
        outcome, receipts = replay_teacher_case(run, manifest, case)
        review = outcome["reviews"][0] if len(outcome["reviews"]) == 1 else {}
        if comments is not None:
            turns = [dict(call=i, role=r["role"], text=r["response"]["choices"][0]["message"].get("content") or "")
                     for i, r in enumerate(receipts, 1) if r["role"] in ("reviewer", "meta_reviewer", "step_reader")]
            entry = dict(receipts=outcome["receipts"], assessment=None)
            if manifest.get("review_session"):
                entry["turns"] = [t for t in turns if t["text"].strip()]
            else:
                entry["comment"] = "\n\n".join(t["text"] for t in turns).strip()
            comments.append(entry)
        prediction = first_error(review, case["step_count"]) if "first_error" in review else None
        if not review and outcome["status"] == "invalid_review":
            prediction = _reread_step_order(run, manifest, case, receipts)
        predictions.append(dict(case_id=case["case_id"], step_count=case["step_count"],
                                original_prediction=review.get("first_error"), prediction=prediction,
                                status=outcome["status"], calls=len(receipts), receipts=outcome["receipts"]))
    return predictions


def _paired_readings(run, control):
    before, trial = _batch(control, indexed=True), _batch(run, indexed=True)
    if ("review_memory" in before or "review_memory" not in trial
            or {k: v for k, v in before.items() if k != "started"} !=
               {k: v for k, v in trial.items() if k not in ("started", "review_memory")}):
        raise ValueError("Compare identical blind runs differing only by the reviewer note")
    return before, trial


def inspect_review_feedback(run, control):
    """Include both the initial critique and any follow-up, without host suffixes or public labels."""
    run, control = Path(run), Path(control)
    before, trial = _paired_readings(run, control)
    left, right = [], []
    _predictions(control, before, left)
    _predictions(run, trial, right)
    cases = [dict(case_id=c["case_id"], question=c["question"], solution=c["teacher_work"], control=x, trial=y)
             for c, x, y in zip(trial["cases"], left, right, strict=True)]
    version = "tutor-feedback/2" if trial.get("review_session") else "tutor-feedback/1"
    return dict(version=version, control_sha256=_digest(before), trial_sha256=_digest(trial), cases=cases)


def score_review_feedback(run, control, form):
    """Reauthenticate sources and reject edits to anything other than the assessment slots."""
    expected = inspect_review_feedback(run, control)
    if not isinstance(form, dict) or not isinstance(form.get("cases"), list):
        raise ValueError("Expected a paired feedback form")
    try:
        for source, row in zip(expected["cases"], form["cases"], strict=True):
            for side in ("control", "trial"):
                source[side]["assessment"] = row[side]["assessment"]
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("Invalid review feedback form") from exc
    if form != expected:
        raise ValueError("Changed paired feedback source or receipts")
    return dict(form_sha256=_digest(form), **review_feedback_scores(form["cases"]))


def score_tutor_benchmark(run, labels, *, control=None):
    run = Path(run)
    if control is None:
        manifest = _batch(run, indexed=True)
    else:
        control = Path(control)
        before, manifest = _paired_readings(run, control)
        control_rows = _predictions(control, before)
    trial_rows = _predictions(run, manifest)
    expected = _read(Path(labels))
    trial = dict(manifest_sha256=_digest(manifest), **benchmark_scores(trial_rows, expected))
    if control is None:
        return trial
    baseline = dict(manifest_sha256=_digest(before), **benchmark_scores(control_rows, expected))
    return paired_review_scores(baseline, trial)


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
