"""Bind a batch investigation to replayed local records, never to an editable score sheet."""
import json
from hashlib import sha256
from pathlib import Path
import re

from filelock import FileLock

from lib.io_utils import atomic_json
from lib.prompts.workflow_tutor_supervision import VERSION
from ..application.tutor_supervision import SuperviseTutorBatch, investigation_queue
from ..domain.tutor_assessment import reference_observation, statement_checks
from .tutor_calibration import _paired_readings
from .tutor_dialogue_records import RecordedDialogue, _digest, _read, question_key, replay_teacher_case


def _summary(outcome, receipts):
    decisions = [dict(decision=r["decision"], step=r.get("first_error")) for r in outcome["reviews"]]
    return dict(status=outcome["status"], decisions=decisions, calls=len(receipts),
                checks=len(outcome["observations"]),
                seconds=round(sum(r["elapsed_seconds"] for r in receipts), 2))


def _record(side, outcome, receipts, *, same_draft=False):
    lines = [f"=== {side} | {outcome['status']} ==="]
    if not same_draft:
        lines += ["Draft", outcome["teacher_work"]]
    else:
        lines.append("Same draft as control")
    for review in outcome["reviews"]:
        if "assessment_audit" in review:
            lines.append("Recorded host checks: " + json.dumps(review["assessment_audit"], ensure_ascii=False))
    for i, receipt in enumerate(receipts, 1):
        message = receipt["response"]["choices"][0]["message"]
        if receipt["role"] != "teacher" and message.get("content"):
            lines += [f"{side} #{i} {receipt['role']}", message["content"]]
        for obs in outcome["observations"]:
            if obs.get("call") == i and "expression" in obs:
                lines.append(f"{side} #{i} calculate {obs['expression']} -> {obs.get('value', obs.get('error'))}")
    return lines


def _references(path):
    answers = {}
    with Path(path).open(encoding="utf-8-sig") as stream:
        for line in stream:
            item = json.loads(line)
            key, question, value = item["case_id"], item["question"], item["reference"]
            if (not isinstance(key, str) or not isinstance(question, str)
                    or type(value) not in (str, int) or not str(value).strip() or key in answers):
                raise ValueError("Supply one explicit reference per case ID")
            answers[key] = (question, str(value))
    return answers


def _export_index(path):
    fingerprints = {}
    with Path(path).open(encoding="utf-8-sig") as stream:
        for line in stream:
            row = json.loads(line)
            key = row["key"]
            hashes = (row["question_sha256"], row["source"]["answer_sha256"])
            if (not isinstance(key, str) or key in fingerprints
                    or not all(isinstance(x, str) and re.fullmatch("[0-9a-f]{64}", x) for x in hashes)):
                raise ValueError("Expected a unique export key and question and answer digests")
            fingerprints[key] = hashes
    if not fingerprints:
        raise ValueError("Empty export index")
    return fingerprints


class TutorReviewArchive:
    """Index one case at a time. Reopen full receipts only for selected cases."""

    def __init__(self, run, control=None, *, collection=False, references=None, export_index=None):
        if control and (collection or references or export_index):
            raise ValueError("Blind comparisons cannot use a collection or external answers")
        self.rows, self.records = [], []
        answers = _references(references) if references else None
        self.exports = _export_index(export_index) if export_index else None
        if control:
            before, trial = _paired_readings(run, control)
            self._index({"control": (control, before), "run": (run, trial)}, None)
        else:
            files = sorted(run.glob("*/manifest.json")) if collection else [run / "manifest.json"]
            for path in files:
                self._index({"run": (path.parent, _read(path))}, answers)
        if not self.rows:
            raise ValueError("No completed tutor batches")

    def _index(self, sources, answers):
        cases = sources["run"][1]["cases"]
        if not cases or any(c.get("image") for c in cases):
            raise ValueError("Select a completed text batch")
        if (answers is not None or self.exports) and any("step_count" in case for case in cases):
            raise ValueError("Do not attach reference answers to blind step reviews")
        manifests = {side: _digest(manifest) for side, (_, manifest) in sources.items()}
        for index, case in enumerate(cases):
            runs, pointers = {}, {}
            for side, (path, manifest) in sources.items():
                outcome, receipts = replay_teacher_case(path, manifest, case)
                runs[side] = _summary(outcome, receipts)
                pointers[side] = (path, manifests[side], _digest(outcome["receipts"]))
            row = dict(number=len(self.rows) + 1, case_id=case["case_id"], sample_key=question_key(case["question"]),
                       seconds=round(sum(s["seconds"] for s in runs.values()), 2), runs=runs)
            observation = {}
            if answers is not None:
                question, value = answers.get(case["case_id"], (None, None))
                if question != case["question"]:
                    raise ValueError("Missing or mismatched reference question for " + case["case_id"])
                observation = dict(reference=value, **reference_observation(question, outcome["teacher_work"], value))
                row["match"] = observation["status"]
                alerts = statement_checks(question, outcome["teacher_work"])
                if alerts:
                    observation["arithmetic_alerts"] = alerts
                    row["alerts"] = len(alerts)
            if self.exports:
                fingerprint = self.exports.get(case["case_id"])
                current = tuple(sha256(s.encode()).hexdigest() for s in (case["question"], outcome["teacher_work"]))
                row["export"] = "absent" if fingerprint is None else "exact" if current == fingerprint else "different"
                observation["export"] = row["export"]
            if "control" in sources:
                row["disagreement"] = any(runs["control"][k] != runs["run"][k] for k in ("status", "decisions"))
            self.rows.append(row)
            self.records.append((pointers, index, observation))

    def inventory(self):
        for row, (pointers, index, observation) in zip(self.rows, self.records, strict=True):
            bindings = {side: dict(manifest_sha256=digest, receipts_sha256=chain)
                        for side, (_, digest, chain) in pointers.items()}
            yield dict(row, index=index, sources=bindings, comparison=observation)

    def _sources(self, number):
        pointers, index, _ = self.records[number - 1]
        for side, (path, digest, chain) in pointers.items():
            manifest = _read(path / "manifest.json")
            if _digest(manifest) != digest:
                raise RuntimeError("Batch manifest changed during investigation")
            case = manifest["cases"][index]
            yield side, path, manifest, case, chain

    def question(self, number):
        _, _, _, case, _ = next(self._sources(number))
        return case["question"]

    def read(self, number):
        observation = self.records[number - 1][2]
        lines, previous = [], None
        for side, path, manifest, case, chain in self._sources(number):
            if not lines:
                lines.extend([f"Case {number}", case["question"]])
                if observation:
                    lines.append("Host observations: " + json.dumps(observation, ensure_ascii=False))
            try:
                outcome, receipts = replay_teacher_case(path, manifest, case)
            except ValueError as exc:
                raise RuntimeError("Could not reauthenticate the requested case") from exc
            if chain != _digest(outcome["receipts"]):
                raise RuntimeError("Batch receipts changed after indexing")
            lines.extend(_record(side, outcome, receipts, same_draft=previous == outcome["teacher_work"]))
            previous = outcome["teacher_work"]
        return "\n\n".join(lines)


def _usage(directory, chain):
    seconds, tokens = 0.0, {"prompt_tokens": 0, "completion_tokens": 0}
    files = sorted(directory.glob("[0-9]*-*.json"), key=lambda p: int(p.stem.split("-")[0]))
    for path, expected in zip(files, chain, strict=True):
        receipt = _read(path)
        if _digest(receipt) != expected:
            raise ValueError("Changed investigation receipt")
        seconds += receipt["elapsed_seconds"]
        values = receipt["response"].get("usage") or {}
        for key in tokens:
            value = values.get(key)
            tokens[key] = tokens[key] + value if type(value) is int and tokens[key] is not None else None
    return dict(calls=len(chain), request_seconds=round(seconds, 3), **tokens)


def supervise_tutor_archive(run, directory, endpoint, *, control=None, collection=False,
                            references=None, export_index=None, max_calls=6, focus=None):
    if type(max_calls) is not int or max_calls < 2:
        raise ValueError("Allow at least one evidence request and a report")
    run, directory = Path(run), Path(directory)
    control = Path(control) if control is not None else None
    if any(source and directory.resolve().is_relative_to(source.resolve()) for source in (run, control)):
        raise ValueError("Keep the investigation outside the original batches")
    archive = TutorReviewArchive(run, control, collection=collection, references=references, export_index=export_index)
    session = SuperviseTutorBatch(archive.rows, archive.read, archive.question)
    inventory = list(archive.inventory())
    plan = dict(version=VERSION, model=endpoint.model, max_tokens=endpoint.cap, max_calls=max_calls,
                records_sha256=_digest(inventory), index=session.index, focus=focus)
    directory.mkdir(parents=True, exist_ok=True)
    with FileLock(directory / "batch.lock", timeout=0):
        frozen, path = directory / "manifest.json", directory / "outcome.json"
        if frozen.exists():
            previous = _read(frozen)
            session.keep_history = "keep_history" in previous
            if session.keep_history:
                plan["keep_history"] = True
            if previous != plan:
                raise ValueError("Use a new directory for a different investigation")
        elif any(p.name != "batch.lock" for p in directory.iterdir()):
            raise ValueError("Select an unused investigation directory")
        else:
            plan["keep_history"] = True
            atomic_json(frozen, plan)
        index_path = directory / "inventory.json"
        if not index_path.exists():
            atomic_json(index_path, inventory)
        elif _digest(_read(index_path)) != plan["records_sha256"]:
            raise ValueError("Changed investigation inventory")
        port = RecordedDialogue(directory, endpoint, replay_only=path.exists())
        report = session.run(port, max_calls, focus)
        if len(port.previous) > len(port.chain):
            raise ValueError("Unexpected investigation receipts")
        report.update(manifest_sha256=_digest(plan), receipts=port.chain)
        if path.exists():
            if _read(path) != report:
                raise ValueError("Changed investigation report")
        else:
            atomic_json(path, report)
        summary = dict(report_sha256=_digest(report), usage=_usage(directory, port.chain),
                       pending=list(investigation_queue(archive.rows, report)))
        queue = directory / "triage.json"
        if queue.exists():
            if _read(queue) != summary:
                raise ValueError("Changed investigation queue")
        else:
            atomic_json(queue, summary)
        return path
