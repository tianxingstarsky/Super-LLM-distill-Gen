"""Freeze the input and replay exactly matching local turns before sending any new ones."""
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
import time

from filelock import FileLock

from lib.io_utils import atomic_json
from lib.prompts.workflow_tutor_dialogue import (
    ANSWER_VERSION, CUMULATIVE_COMPARISON_VERSION, DISPLAY_COMPARISON_VERSION,
    ELECTION_REVIEWER, ELECTION_VERSION, HANDOFF_COMPARISON_VERSION, HISTORY_COMPARISON_VERSION, INITIAL_ELECTION_REVIEWER,
    INDEXED_COMPARISON_VERSION, INITIAL_COMPARISON_VERSION, INITIAL_ELECTION_VERSION,
    INLINE_COMPARISON_VERSION, TEACHER_COMPARISON_VERSION, TRANSITION_COMPARISON_VERSION,
    TEACHER_ELECTION_VERSION, VERSION as FULL_VERSION,
)
from lib.prompts.workflow_tutor_review import INITIAL_MODEL_REVIEW_VERSION, MODEL_REVIEW_VERSION
from ..application.teacher_election import RunTeacherElection, validate_teacher_election
from ..application.tutor_dialogue import DEFAULT_MAX_CALLS, RunTutorDialogue, validate_answer_count
from .guided_llama import GuidedAdmissionTimeout


def _read(path):
    return json.loads(path.read_bytes())


def _digest(value):
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def _now():
    return datetime.now(timezone.utc).isoformat()


def _prepare(input_path, prefix):
    cases, seen = [], set()
    history = _read(prefix)["messages"] if prefix else []
    if history and history[0]["role"] == "system":
        history = history[1:]
    if history and (history[-1]["role"] != "assistant" or not history[-1].get("content")
                    or history[-1].get("tool_calls")):
        raise ValueError("Lessons must end with a completed answer")
    if any(m["role"] not in ("user", "assistant", "tool") for m in history):
        raise ValueError("Unexpected lesson role")
    lessons = [{k: v for k, v in m.items() if k in ("role", "content", "tool_calls", "tool_call_id")}
               for m in history]
    for line in Path(input_path).read_text(encoding="utf-8-sig").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        key = row["case_id"]
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", key) or key.lower() in seen:
            raise ValueError("Expected unique portable case IDs")
        seen.add(key.lower())
        case = {"case_id": key, "question": row["question"]}
        for field in ("teacher_work", "student_answer"):
            if field in row:
                case[field] = row[field]
        if any(not isinstance(v, str) or not v.strip() for v in case.values()):
            raise ValueError(f"Empty or invalid input for {key}")
        if "student_answer" in case and "teacher_work" not in case:
            raise ValueError(f"Existing student delivery needs a worked solution for {key}")
        if any(case["question"] in (m.get("content") or "") for m in lessons):
            raise ValueError(f"Question {key} also appears in teaching history")
        cases.append(case)
    if not cases:
        raise ValueError("Empty dialogue batch")
    return cases, lessons


class RecordedDialogue:
    def __init__(self, directory, endpoint):
        self.directory, self.endpoint = directory, endpoint
        self.chain = []
        self.previous = sorted(directory.glob("[0-9]*-*.json"), key=lambda p: int(p.stem.split("-")[0]))
        if any(not path.name.startswith(f"{i:02}-") for i, path in enumerate(self.previous, 1)):
            raise ValueError("Missing or duplicate dialogue receipt")
        outcome = directory / "outcome.json"
        if outcome.exists():
            saved = _read(outcome)
            if (saved["calls"] != len(self.previous)
                    or saved["receipts"] != [_digest(_read(p)) for p in self.previous]):
                raise ValueError("Missing or changed receipt in a completed dialogue")

    def submit(self, index, role, messages, tools):
        path = self.directory / f"{index:02}-{role}.json"
        body = dict(model=self.endpoint.model, messages=messages, max_tokens=self.endpoint.cap,
                    stream=False, chat_template_kwargs=(
                        {"enable_thinking": False} if role == "student" else {"reasoning_effort": "high"}))
        if tools:
            body.update(tools=tools, tool_choice="auto")
        send = True
        if index <= len(self.previous):
            if path != self.previous[index - 1]:
                raise ValueError("Dialogue role changed during resume")
            receipt = _read(path)
            send = receipt.get("status") == "awaiting_capacity" and index == len(self.previous)
            if (receipt.get("role") != role
                    or receipt.get("request") != body or receipt.get("parents") != self.chain
                    or not send and (receipt.get("status") != "complete"
                                     or receipt.get("response_digest") != _digest(receipt.get("response")))):
                raise ValueError(f"Unconfirmed or changed receipt: {path.name}")
        if send:
            receipt = dict(status="submitted", role=role, request=body, parents=list(self.chain), started=_now())
            atomic_json(path, receipt)
            start = time.monotonic()
            try:
                response = self.endpoint.request(body)
                receipt.update(status="complete", response=response, response_digest=_digest(response))
            except GuidedAdmissionTimeout:
                receipt.update(status="awaiting_capacity")
                raise
            except Exception as exc:
                receipt.update(status="unconfirmed", error_type=type(exc).__name__)
                raise
            finally:
                receipt["elapsed_seconds"] = round(time.monotonic() - start, 3)
                atomic_json(path, receipt)
        self.chain.append(_digest(receipt))
        response = receipt["response"]
        if response.get("model") != self.endpoint.model or len(response.get("choices", [])) != 1:
            raise ValueError("Unconfirmed model or ambiguous response")
        return response["choices"][0]


def _record_checks(port, notebook):
    """Reuse a confirmed calculation only within its original question and protocol."""
    def check(code):
        key = _digest(code)
        path = port.directory / f"notebook-{key}.json"
        if path.exists():
            try:
                receipt = _read(path)
                entry = receipt["observation"]
                intact = entry["code"] == code and _digest(entry) == receipt["digest"]
            except (KeyError, TypeError, ValueError) as exc:
                raise RuntimeError("Invalid notebook receipt") from exc
            if not intact:
                raise RuntimeError("Notebook result changed during replay")
        else:
            # A subsequent request has already consumed this observation.
            # Never recompute it or report a replay fault as a model tool error.
            if len(port.chain) < len(port.previous) or (port.directory / "outcome.json").exists():
                raise RuntimeError("Missing notebook receipt during replay")
            entry = {"code": code}
            try:
                entry["value"] = notebook(code)
            except ValueError as error:
                entry["error"] = str(error)
            atomic_json(path, dict(observation=entry, digest=_digest(entry)))
        if "error" in entry:
            raise ValueError(entry["error"])
        return entry["value"]
    return check


def run_tutor_batch(endpoint, input_path, output, prefix, max_calls=None, *, review_mode=None, answers=None,
                    teacher_drafts=None, notebook=None):
    cases, lessons = _prepare(input_path, prefix)
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    with FileLock(output / "batch.lock", timeout=0):
        frozen = output / "manifest.json"
        resuming = frozen.exists()
        previous = _read(frozen) if resuming else {}
        protocol = previous.get("version") if resuming else MODEL_REVIEW_VERSION
        model_review = protocol in (INITIAL_MODEL_REVIEW_VERSION, MODEL_REVIEW_VERSION)
        if max_calls is None:
            max_calls = previous["max_calls"] if resuming else DEFAULT_MAX_CALLS
        if review_mode is None:
            review_mode = previous.get("review_mode", "full" if previous.get("version") == FULL_VERSION else "answer")
        if review_mode not in ("answer", "full"):
            raise ValueError("Unknown review mode")
        answer_only = review_mode == "answer"
        if teacher_drafts is None and answers is None:
            teacher_drafts = previous.get("teacher_drafts")
        if teacher_drafts is not None and (answers is not None or not answer_only):
            raise ValueError("Use teacher drafts without student answers or full review mode")
        comparison_version = None
        if not model_review and teacher_drafts == 1 and previous.get("version") != TEACHER_ELECTION_VERSION:
            comparison_version = previous.get("version", TEACHER_COMPARISON_VERSION)
            if comparison_version not in (INITIAL_COMPARISON_VERSION, CUMULATIVE_COMPARISON_VERSION,
                                           DISPLAY_COMPARISON_VERSION, INLINE_COMPARISON_VERSION,
                                           HISTORY_COMPARISON_VERSION, INDEXED_COMPARISON_VERSION,
                                           TRANSITION_COMPARISON_VERSION, HANDOFF_COMPARISON_VERSION,
                                           TEACHER_COMPARISON_VERSION):
                raise ValueError("Unknown single-teacher comparison protocol")
        if notebook is not None and not (comparison_version or model_review and teacher_drafts == 1):
            raise ValueError("A calculation notebook requires a single-teacher protocol")
        if answers is None:
            answers = previous.get("answers", 1)
        manifest = dict(version=ANSWER_VERSION if answer_only else FULL_VERSION, cases=cases, lessons=lessons,
                        model=endpoint.model, max_calls=max_calls, max_tokens=endpoint.cap, endpoint=endpoint.root)
        election_reviewer = ELECTION_REVIEWER
        if teacher_drafts is not None:
            manifest.update(version=comparison_version or TEACHER_ELECTION_VERSION,
                            teacher_drafts=teacher_drafts)
            if notebook is not None:
                manifest["notebook"] = "monty/1.7.0"
        elif answers != 1:
            manifest["answers"] = answers
            if answer_only:
                manifest["version"] = ELECTION_VERSION
                if previous.get("version") == INITIAL_ELECTION_VERSION:
                    manifest["version"] = INITIAL_ELECTION_VERSION
                    election_reviewer = INITIAL_ELECTION_REVIEWER
        if model_review:
            manifest.update(version=protocol, review_mode=review_mode)
        if resuming:
            started = previous.pop("started")
            if previous != manifest:
                raise ValueError("Cannot change a frozen dialogue batch")
        if teacher_drafts is not None:
            validate_teacher_election(teacher_drafts, max_calls, cases, model_review=model_review)
        else:
            for case in cases:
                validate_answer_count(answers, answer_only, max_calls, teacher_work=case.get("teacher_work", ""),
                                      student_answer=case.get("student_answer", ""))
        if not resuming:
            started = _now()
            atomic_json(frozen, {**manifest, "started": started})
        statuses = {}
        summary = output / "summary.json"
        if summary.exists() and any(not (output / c["case_id"] / "outcome.json").exists() for c in cases):
            raise ValueError("Missing outcome in a completed batch")
        for case in cases:
            key = case["case_id"]
            port = RecordedDialogue(output / key, endpoint)
            if teacher_drafts is not None:
                check = _record_checks(port, notebook) if notebook is not None else None
                election = RunTeacherElection(port, drafts=teacher_drafts, max_calls=max_calls,
                                              comparison_version=comparison_version, notebook=check,
                                              review_version=protocol if model_review else None)
                outcome = election.run(case["question"], lessons=lessons, teacher_work=case.get("teacher_work", ""))
            else:
                dialogue = RunTutorDialogue(port, max_calls=max_calls, answer_only=answer_only, answers=answers,
                                            election_reviewer=election_reviewer,
                                            review_version=protocol if model_review else None)
                outcome = dialogue.run(case["question"], lessons=lessons, teacher_work=case.get("teacher_work", ""),
                                       student_answer=case.get("student_answer", ""))
            outcome["receipts"] = port.chain
            target = port.directory / "outcome.json"
            if target.exists():
                if _read(target) != outcome:
                    raise ValueError(f"Outcome changed during replay: {key}")
            else:
                atomic_json(target, outcome)
            statuses[key] = outcome["status"]
            print(key, outcome["status"], outcome["calls"], flush=True)
        if summary.exists():
            if _read(summary)["statuses"] != statuses:
                raise ValueError("Batch status changed during replay")
        else:
            elapsed = (datetime.now(timezone.utc) - datetime.fromisoformat(started)).total_seconds()
            atomic_json(summary, dict(statuses=statuses, wall_seconds=round(elapsed, 3)))
        return statuses
