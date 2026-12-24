"""Freeze the input and replay exactly matching local turns before sending any new ones."""
from base64 import b64decode
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
import time
from types import SimpleNamespace
import unicodedata

from filelock import FileLock

from lib.io_utils import atomic_json
from lib.prompts.workflow_tutor_dialogue import (
    ANSWER_VERSION, CUMULATIVE_COMPARISON_VERSION, DISPLAY_COMPARISON_VERSION,
    ELECTION_REVIEWER, ELECTION_VERSION, HANDOFF_COMPARISON_VERSION, HISTORY_COMPARISON_VERSION, INITIAL_ELECTION_REVIEWER,
    INDEXED_COMPARISON_VERSION, INITIAL_COMPARISON_VERSION, INITIAL_ELECTION_VERSION,
    INLINE_COMPARISON_VERSION, TEACHER_COMPARISON_VERSION, TRANSITION_COMPARISON_VERSION,
    TEACHER_ELECTION_VERSION, VERSION as FULL_VERSION,
)
from lib.prompts.workflow_tutor_review import LESSON_VERSION, MODEL_REVIEW_PROTOCOLS, MODEL_REVIEW_VERSION
from lib.prompts.workflow_tutor_task import GEOMETRY_CONTINUATION, TASK_LESSON_VERSION, TASK_VERSION
from lib.prompts.workflow_tutor_unit import INITIAL_UNIT_VERSION, UNIT_VERSION
from lib.prompts.workflow_tutor_production import (
    DELIVERY_VERSIONS, PILOT as LEAD_PILOT, VERSION as PRODUCTION_LEAD_VERSION,
)
from lib.prompts.workflow_tutor_evidence import (
    CALIBRATION_VERSION, FOCUSED_STEPS, REVIEW_SESSION, REVIEW_DIALOGUE,
    STEP_REVIEW_VERSION, STEP_VERSIONS, VERSION as EVIDENCE_VERSION, VERSIONS as EVIDENCE_VERSIONS,
)
from lib.prompts.workflow_tutor_environment import INITIAL_VERSION, WRAPPED_VERSION, VERSION as ENVIRONMENT_VERSION
from ..application.teacher_election import RunTeacherElection, validate_teacher_election
from ..application.tutor_production import check_training_delivery, complete_assignment, initial_progress
from ..application.tutor_dialogue import DEFAULT_MAX_CALLS, RunTutorDialogue, validate_answer_count
from ..domain.tutor_material import attach_exercise, unpack
from .guided_llama import GuidedAdmissionTimeout
from .tutor_images import freeze_image, local_file
from .tutor_task_profile import bind_environment, is_geometry_sketch, validate_profile


def _read(path):
    return json.loads(path.read_bytes())


def _digest(value):
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def question_key(question):
    normalized = unicodedata.normalize("NFKC", question).casefold()
    return _digest("".join(normalized.split()))


def _now():
    return datetime.now(timezone.utc).isoformat()


def _revision(input_path, row, case, revise_from, parent, parent_digest, original, task):
    """Authenticate the previous draft and its optional rendered preview before scheduling any turns."""
    key = case["case_id"]
    sketch = is_geometry_sketch(parent["task_profile"])
    followup = row.get("geometry_followup")
    feedback = row.get("feedback", "" if sketch or followup else None)
    if (not original or case["question"] != original["question"] or case.get("image") != original.get("image")
            or "teacher_work" in case or not isinstance(feedback, str)
            or not (sketch or followup or feedback.strip())):
        raise ValueError(f"Use the original exercise and supply separate inspection feedback: {key}")
    outcome, receipts = replay_teacher_case(Path(revise_from), parent, original)
    draft = outcome["teacher_work"]
    if not draft.strip():
        raise ValueError(f"No completed parent draft: {key}")
    revision = dict(parent=parent_digest, receipts=outcome["receipts"], draft=draft, feedback=feedback)
    prior = original.get("revision", {})
    if followup == "recheck":
        if (task["id"] != "olympiad-vision" or task["version"] != "geometry-illustrated-1.1"
                or prior.get("stage") != "illustrated" or prior.get("protocol") != GEOMETRY_CONTINUATION
                or "feedback" in row or "render_report" in row or "recheck" in prior):
            raise ValueError("Recheck an original illustrated solution with its authenticated drawing")
        return dict(prior, recheck=revision)
    if followup:
        if (followup not in ("draw", "text") or task["id"] != "olympiad-vision" or sketch
                or (followup == "draw") != is_geometry_sketch(task)
                or (followup == "text" and task["version"] not in ("geometry-proof-1.0", "geometry-chat-1.0"))
                or "feedback" in row or "render_report" in row or prior.get("protocol")
                or bool(prior.get("geometry_sketch")) != (followup == "text")):
            raise ValueError(f"Expected the opposite geometry variant of the original solution: {key}")
        if (outcome["status"] != "review_passed" or "teacher_work" in original
                or not any(r["role"] == "teacher" for r in receipts)):
            raise ValueError(f"Expected a reviewed original solution by this teacher: {key}")
        turns = []
        if followup == "text":
            turns.append(["illustrated", prior["draft"]])
            revision["preview"] = prior["preview"]
        turns.append([followup, draft])
        revision.update(protocol=GEOMETRY_CONTINUATION, turns=turns, stage=followup)
        return revision
    if sketch:
        if outcome["status"] != "review_passed" or "render_report" not in row:
            raise ValueError(f"An approved geometry sketch and its rendered layers are required: {key}")
        revision["geometry_sketch"] = True
    if "render_report" in row:
        root = Path(input_path).parent
        file = local_file(root, row["render_report"])
        inspection = _read(file)
        preview = freeze_image(root, file.with_name("render.png").relative_to(root.resolve()).as_posix())
        if sketch and "fragment" in inspection.get("geometry", {}):
            fragment = inspection["geometry"]["fragment"]
            start, end = fragment["start"], fragment["end"]
            raw = draft.encode()
            if (type(start) is not int or type(end) is not int or not 0 <= start < end <= len(raw)
                    or not raw[start:end].startswith(b"<svg") or not raw[start:end].endswith(b"</svg>")):
                raise ValueError(f"Invalid geometry sketch span: {key}")
            draft = revision["draft"] = raw[start:end].decode()
        if (sha256(draft.encode()).hexdigest() != inspection["sha256"]
                or sha256(b64decode(preview.split(",", 1)[1])).hexdigest() != inspection["png_sha256"]):
            raise ValueError("Render does not belong to the parent draft")
        if sketch:
            given = local_file(root, file.with_name("given.png").relative_to(root.resolve()).as_posix())
            if (inspection.get("issues") != [] or
                    sha256(given.read_bytes()).hexdigest() != inspection.get("geometry", {}).get("given_sha256")):
                raise ValueError(f"Missing, failed or changed geometry inspection: {key}")
        revision.update(preview=preview, inspection=_digest(inspection))
        if sketch and prior.get("stage") == "draw":
            if task["version"] not in ("geometry-proof-1.0", "geometry-illustrated-1.0",
                                       "geometry-illustrated-1.1") or feedback:
                raise ValueError("Expected a geometry companion proof without added feedback")
            revision.update(protocol=GEOMETRY_CONTINUATION, stage="illustrated",
                            origin=prior["parent"], turns=[*prior["turns"], ["illustrated", draft]])
    return revision


def _review_input(row, case):
    """Only allow the public problem and candidate steps from a benchmark row."""
    if "steps" in row:
        steps = row["steps"]
        if (not isinstance(steps, list) or not steps or "teacher_work" in case
                or any(not isinstance(s, str) or not s.strip() for s in steps)
                or "reference" in row or "worked_solution" in row):
            raise ValueError("A blind step review needs only the original steps and question")
        case["teacher_work"] = "\n\n".join(f"[{i}] {s}" for i, s in enumerate(steps))
        case["step_count"] = len(steps)
    if "reference" in row or "worked_solution" in row:
        key = row.get("reference")
        if type(key) not in (str, int) or not str(key).strip():
            raise ValueError("Provide a nonempty reference answer as a string or integer")
        reference = {"answer": str(key)}
        if "worked_solution" in row:
            solution = row["worked_solution"]
            if not isinstance(solution, str) or not solution.strip():
                raise ValueError("Expected an independent worked solution")
            reference["worked_solution"] = solution
        case["reference"] = reference


def _prepare(input_path, prefix, task=None, revise_from=None, model=None, environment=None, *, evidence=False):
    cases, seen = [], set()
    document = _read(prefix) if prefix else {"messages": []}
    history = document["messages"]
    edition = {}
    review_questions = set()
    if revise_from:
        parent = _read(Path(revise_from) / "manifest.json")
        if not task or (parent.get("task_profile") or {}).get("id") != task["id"]:
            raise ValueError("Use the same task family for revisions")
        if parent["model"] != model:
            raise ValueError("Revise with the original author model")
        parent_digest = _digest(parent)
        originals = {case["case_id"]: case for case in parent["cases"]}
    if prefix and document.get("task_profile") != task:
        raise ValueError("Teaching history belongs to a different task profile")
    if document.get("agent_mode") and document["agent_mode"] != environment:
        raise ValueError("Teaching history belongs to a different agent environment")
    if task and prefix and document.get("format") != TASK_LESSON_VERSION:
        raise ValueError("Use a task-scoped edition for this task profile")
    if "review_lessons" in document or document.get("format") in (LESSON_VERSION, TASK_LESSON_VERSION):
        identity = document.pop("sha256", None)
        expected = TASK_LESSON_VERSION if task else LESSON_VERSION
        if document.get("format") != expected or identity != _digest(document):
            raise ValueError("Unknown or changed tutor lesson edition")
        examples = document["review_lessons"]
        if len(examples) % 2 or any(m.get("role") != ("user", "assistant")[i % 2]
                                   or set(m) != {"role", "content"} or i % 2 and not isinstance(m["content"], str)
                                   for i, m in enumerate(examples)):
            raise ValueError("Expected complete review demonstrations")
        for example in examples[::2]:
            text, image = unpack(example["content"])
            review_questions.add(image or json.loads(text)["question"].strip())
        edition = dict(lesson_edition=identity, review_lessons=examples)
        if "observed_lessons" in document:
            for pair in document["observed_lessons"]:
                offset = pair["offset"]
                if (type(offset) is not int or not 0 <= offset <= len(history) - 2
                        or [m["role"] for m in pair["messages"]] != ["user", "assistant"]
                        or any(set(m) != {"role", "content"} or not isinstance(m["content"], str)
                               for m in pair["messages"])):
                    raise ValueError("Invalid notebook demonstration")
            edition["observed_lessons"] = document["observed_lessons"]
    if history and history[0]["role"] == "system":
        history = history[1:]
    if history and (history[-1]["role"] != "assistant" or not history[-1].get("content")
                    or history[-1].get("tool_calls")):
        raise ValueError("Lessons must end with a completed answer")
    if any(m["role"] not in ("user", "assistant", "tool") for m in history):
        raise ValueError("Unexpected lesson role")
    lessons = [{k: v for k, v in m.items() if k in ("role", "content", "tool_calls", "tool_call_id")}
               for m in history]
    lesson_images = {unpack(m["content"])[1] for m in lessons if m["role"] == "user"}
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
        if evidence:
            _review_input(row, case)
        if "available_tools" in row:
            if not environment:
                raise ValueError("Use --agent-environment for per-exercise tool permissions")
            if row["available_tools"] not in ([], ["check_python"]):
                raise ValueError(f"Unknown execution capability for {key}")
            case["available_tools"] = row["available_tools"]
            if not row["available_tools"] and document.get("agent_mode") == "python":
                raise ValueError("Use a text-only lesson edition when disabling execution")
        if "student_answer" in case and "teacher_work" not in case:
            raise ValueError(f"Existing student delivery needs a worked solution for {key}")
        if "image" in row:
            if not task:
                raise ValueError("Image exercises require a task profile")
            case["image"] = freeze_image(Path(input_path).parent, row["image"])
            repeated = case["image"] in lesson_images or case["image"] in review_questions
        else:
            repeated = (case["question"].strip() in review_questions
                        or any(case["question"] in (m.get("content") or "") for m in lessons))
        if repeated:
            raise ValueError(f"Question {key} also appears in teaching history")
        if revise_from:
            case["revision"] = _revision(input_path, row, case, revise_from, parent, parent_digest,
                                         originals.get(key), task)
            if evidence and "reference" in originals[key]:
                frozen_key = originals[key]["reference"]
                if case.setdefault("reference", frozen_key) != frozen_key:
                    raise ValueError("Cannot change the reference of a parent exercise")
        elif "feedback" in row or "render_report" in row or "geometry_followup" in row:
            raise ValueError("Supply --revise-from to use inspection feedback")
        cases.append(case)
    if not cases:
        raise ValueError("Empty dialogue batch")
    return cases, lessons, edition


class RecordedDialogue:
    def __init__(self, directory, endpoint, *, replay_only=False, image=None, task=None, effort="high", sampling=None):
        self.effort = effort
        self.sampling = sampling or {}
        self.latest_teacher = None
        self.teacher_thinking = (task or {}).get("teacher_thinking", True)
        self.image = image
        self.directory, self.endpoint = directory, endpoint
        self.replay_only = replay_only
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

    def submit(self, index, role, messages, tools, *, tool_choice="auto"):
        path = self.directory / f"{index:02}-{role}.json"
        messages = attach_exercise(messages, self.image)
        direct = role == "student" or (role == "teacher" and not self.teacher_thinking)
        body = dict(model=self.endpoint.model, messages=messages, max_tokens=self.endpoint.cap, **self.sampling,
                    stream=False, chat_template_kwargs=(
                        {"enable_thinking": False} if direct else {"reasoning_effort": self.effort}))
        if tools:
            body.update(tools=tools, tool_choice=tool_choice)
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
            if self.replay_only:
                raise ValueError("Incomplete tutor record cannot supply a lesson")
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
        if role == "teacher":
            self.latest_teacher = receipt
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
            if port.replay_only or len(port.chain) < len(port.previous) or (port.directory / "outcome.json").exists():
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


def _teacher_case(port, manifest, case, comparison_version, review_version, notebook, *, production=None):
    if manifest.get("work_unit") not in (None, INITIAL_UNIT_VERSION, UNIT_VERSION, *EVIDENCE_VERSIONS):
        raise ValueError("Unknown tutor work unit")
    environment = manifest.get("environment")
    if environment and (environment.get("version") not in (INITIAL_VERSION, WRAPPED_VERSION, ENVIRONMENT_VERSION)
                        or environment.get("mode") != ("python" if notebook else "text")):
        raise ValueError("Mismatched tutor execution environment")
    if environment and case.get("available_tools") == []:
        environment, notebook = dict(environment, mode="text"), None
    check = _record_checks(port, notebook) if notebook is not None else None
    election = RunTeacherElection(port, drafts=manifest["teacher_drafts"], max_calls=manifest["max_calls"],
                                  comparison_version=comparison_version, notebook=check,
                                  review_version=review_version, task=manifest.get("task_profile"),
                                  environment=environment)
    recheck = case.get("revision", {}).get("recheck", {})
    evidence = {k: case[k] for k in ("step_count", "reference") if k in case}
    if "review_dialogue" in manifest:
        if manifest["review_dialogue"] != REVIEW_DIALOGUE:
            raise ValueError("Unknown reviewer dialogue protocol")
        evidence["review_dialogue"] = REVIEW_DIALOGUE
    if "step_review" in manifest:
        if manifest["step_review"] not in STEP_VERSIONS or "step_count" not in case:
            raise ValueError("Unknown step review protocol")
        evidence["step_review"] = manifest["step_review"]
        evidence["verify_prefix"] = manifest.get("verify_prefix", False)
    if "focused_steps" in manifest:
        if manifest["focused_steps"] != FOCUSED_STEPS or "step_review" not in evidence:
            raise ValueError("Unknown focused reading protocol")
        evidence["focused_steps"] = True
        if "review_session" in manifest:
            if manifest["review_session"] != REVIEW_SESSION:
                raise ValueError("Unknown reviewer session")
            evidence["review_session"] = REVIEW_SESSION
        if "review_memory" in manifest:
            evidence["review_note"] = manifest["review_memory"]["note"]
    def delivery_check(drafts, reviews):
        return check_training_delivery(case, port.latest_teacher, manifest["task_profile"], drafts, reviews)

    return election.run(case["question"], lessons=manifest["lessons"], production=production,
                        delivery_check=delivery_check if manifest.get("production_lead") in DELIVERY_VERSIONS else None,
                        natural_feedback=manifest.get("production_lead") == PRODUCTION_LEAD_VERSION,
                        unit_version=manifest.get("work_unit"),
                        initial_challenge=manifest.get("initial_challenge", False),
                        evidence=evidence,
                        teach_draft=manifest.get("draft_examples_version") in (1, 2),
                        recover_missing_draft=manifest.get("draft_examples_version") == 2,
                        teacher_memory=manifest.get("teacher_memory"),
                        teacher_work=recheck.get("draft", case.get("teacher_work", "")),
                        revision=case.get("revision"),
                        review_lessons=manifest.get("review_lessons", ()),
                        observed_lessons=manifest.get("observed_lessons", ()))


def _lead_input(manifest, directory, position):
    """Only a previously committed assignment can affect the next one."""
    if "production_lead" not in manifest:
        return None, None
    if manifest["production_lead"] not in (LEAD_PILOT, *DELIVERY_VERSIONS):
        raise ValueError("Unknown production lead protocol")
    if not position:
        return initial_progress(len(manifest["cases"]), manifest["production_lead"]), None
    previous = manifest["cases"][position - 1]["case_id"]
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", previous):
        raise ValueError("Invalid parent case ID")
    outcome = _read(directory / previous / "outcome.json")
    progress = outcome["production_lead"]["after"]
    if progress["completed"] != position or progress["total"] != len(manifest["cases"]):
        raise ValueError("Changed production order")
    return progress, _digest(outcome)


def replay_teacher_case(directory, manifest, case):
    """Verify one completed case without dispatching inference or executing archived code."""
    version = manifest["version"]
    modern = version in MODEL_REVIEW_PROTOCOLS
    if manifest.get("teacher_drafts") != 1 or not (modern or version == TEACHER_COMPARISON_VERSION):
        raise ValueError("Expected a single-teacher model review or recorded comparison")
    key = case["case_id"]
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", key):
        raise ValueError("Invalid tutor case ID")
    path = directory / key
    saved = _read(path / "outcome.json")
    identity = SimpleNamespace(model=manifest["model"], cap=manifest["max_tokens"])
    port = RecordedDialogue(path, identity, replay_only=True, image=case.get("image"), sampling=manifest.get("sampling"),
                            task=manifest.get("task_profile"), effort=manifest.get("reasoning_effort", "high"))
    position = manifest["cases"].index(case) if "production_lead" in manifest else 0
    progress, parent = _lead_input(manifest, directory, position)
    # Only the presence of the notebook matters. _record_checks must find every receipt on disk.
    replay = _teacher_case(port, manifest, case, None if modern else version, version if modern else None,
                           manifest.get("notebook"), production=progress)
    if progress:
        replay["production_lead"] = complete_assignment(progress, key, replay, parent, manifest["production_lead"])
    if dict(replay, receipts=port.chain) != saved:
        raise ValueError(f"Changed lesson outcome: {key}")
    receipts = [_read(file) for file in port.previous]
    if [_digest(receipt) for receipt in receipts] != port.chain:
        raise ValueError(f"Changed lesson evidence: {key}")
    return saved, receipts


def _sampling(previous, temperature, top_p):
    from .production_lead import workflow_sampling
    sampling = dict(previous.get("sampling", {})) if previous else workflow_sampling()
    if sampling.keys() - {"temperature", "top_p"}:
        raise ValueError("Unknown tutor sampling parameter")
    for key, value in (("temperature", temperature), ("top_p", top_p)):
        if value is not None:
            sampling[key] = value
    for key, value in sampling.items():
        if type(value) not in (int, float) or not (0 <= value <= 2 if key == "temperature" else 0 < value <= 1):
            raise ValueError(f"Invalid tutor {key}")
    return sampling


def _new_math_questions(input_path):
    # Detect the default mode without ever authorizing edits to a blind submission.
    with Path(input_path).open(encoding="utf-8-sig") as source:
        return all(not {"teacher_work", "student_answer", "steps", "image"}.intersection(json.loads(line))
                   for line in source if line.strip())


def _resolve_task_profile(requested, previous):
    """Resolve a named profile once. Resuming a named batch uses its recorded edition."""
    receipt = previous.get("context_tuning")
    selector = re.fullmatch(r"@([a-zA-Z0-9_-]+)", str(requested)) if requested is not None else None
    if selector:
        name = selector[1]
        if not previous:
            from .context_tuning import load_context_tuning
            tuning = load_context_tuning()
            if name not in tuning.tutors:
                raise ValueError(f"Unknown tutor task profile @{name}")
            return tuning.tutors[name], {**tuning.receipt(), "tutor": name}
        if not receipt or receipt.get("tutor") != name:
            raise ValueError("Cannot change the task of a frozen dialogue batch")
    task = _read(Path(requested)) if requested is not None and not selector else previous.get("task_profile")
    if requested is not None or task is not None:
        validate_profile(task)
    return task, receipt


def run_tutor_batch(endpoint, input_path, output, prefix, max_calls=None, *, review_mode=None, answers=None,
                    teacher_drafts=None, notebook=None, task_profile=None, revise_from=None, environment=None,
                    notebook_factory=None, repair_existing=False, teacher_memory=None, self_challenge=False,
                    evidence_review=False, effort=None, verify_prefix=False, focused_steps=False, review_memory=None,
                    review_session=False, production_lead=False, temperature=None, top_p=None):
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    with FileLock(output / "batch.lock", timeout=0):
        frozen = output / "manifest.json"
        resuming = frozen.exists()
        previous = _read(frozen) if resuming else {}
        sampling = _sampling(previous, temperature, top_p)
        task, tuning_receipt = _resolve_task_profile(task_profile, previous)
        if task and notebook is not None and "check_python" not in task["tools"]:
            raise ValueError("This task profile does not allow the calculation notebook")
        if production_lead is None:
            production_lead = (not resuming and task and task["id"] in ("math-conversation", "math-conversation-en")
                               and task.get("solution_check") == "literal-math/2"
                               and (teacher_drafts == 1 or teacher_drafts is None and environment in ("text", "auto"))
                               and (max_calls is None or max_calls >= 4)
                               and not any((answers, notebook, self_challenge, evidence_review, review_session,
                                            verify_prefix, focused_steps, review_memory, repair_existing, revise_from))
                               and _new_math_questions(input_path))
        production_lead = production_lead or "production_lead" in previous
        if "work_unit" in previous and previous["work_unit"] not in (INITIAL_UNIT_VERSION, UNIT_VERSION, *EVIDENCE_VERSIONS):
            raise ValueError("Unknown tutor work unit")
        if resuming and evidence_review and previous.get("work_unit") not in EVIDENCE_VERSIONS:
            raise ValueError("Cannot change a frozen dialogue batch")
        effort = previous.get("reasoning_effort", "high") if effort is None else effort
        if effort not in ("high", "xhigh"):
            raise ValueError("Choose high or xhigh reasoning effort")
        review_session = review_session or bool(previous.get("review_session"))
        evidence_review = evidence_review or production_lead or review_session or previous.get("work_unit") in EVIDENCE_VERSIONS
        verify_prefix = verify_prefix or previous.get("verify_prefix", False)
        if review_memory is None:
            review_memory = previous.get("review_memory")
        focused_steps = focused_steps or review_session or bool(previous.get("focused_steps")) or review_memory is not None
        self_challenge = self_challenge or previous.get("initial_challenge", False) or (
            "work_unit" in previous and not evidence_review)
        if (self_challenge or evidence_review) and not environment:
            environment = "text"
        environment, notebook = bind_environment(task, previous, environment, notebook, notebook_factory)
        if environment and teacher_drafts is None and answers is None:
            teacher_drafts = 1
        protocol = previous["version"] if resuming else (TASK_VERSION if task else MODEL_REVIEW_VERSION)
        if (protocol == TASK_VERSION) != bool(task):
            raise ValueError("Cannot change the task of a frozen dialogue batch")
        if revise_from and (teacher_drafts if teacher_drafts is not None else previous.get("teacher_drafts")) != 1:
            raise ValueError("Revise with a single teacher")
        cases, lessons, edition = _prepare(input_path, prefix, task, revise_from, endpoint.model, environment,
                                           evidence=evidence_review)
        model_review = protocol in MODEL_REVIEW_PROTOCOLS
        imported = all("teacher_work" in case for case in cases)
        if production_lead:
            if (review_session or verify_prefix or focused_steps or revise_from or
                    any("step_count" in case for case in cases) or not task or not task.get("solution_check")):
                raise ValueError("Live production requires a math solution profile and editable assignments")
            if imported:
                repair_existing = True
        if verify_prefix and (not evidence_review or self_challenge or not all("step_count" in c for c in cases)):
            raise ValueError("Prefix checking requires blind steps with --evidence-review and no initial challenge")
        if focused_steps:
            if (not evidence_review or self_challenge or prefix or not all("step_count" in c for c in cases)):
                raise ValueError("Focused reading requires numbered evidence review without other demonstrations")
            if review_memory is not None:
                if (review_memory["version"] != CALIBRATION_VERSION or review_memory["model"] != endpoint.model
                        or review_memory["profile"] != _digest(task)):
                    raise ValueError("Incompatible reviewer calibration")
                seen = set(review_memory["questions"])
                if any(question_key(case["question"]) in seen for case in cases):
                    raise ValueError("Calibration question cannot be measured as a fresh exercise")
        if review_session:
            if verify_prefix or repair_existing or revise_from:
                raise ValueError("A review session owns its evidence requests and cannot rewrite a submission")
            if max_calls is None:
                max_calls = previous.get("max_calls", 5)
            if type(max_calls) is not int or not 2 <= max_calls <= DEFAULT_MAX_CALLS:
                raise ValueError("Select two to ten calls per review session")
        if max_calls is None:
            default_calls = 2 if (self_challenge or evidence_review) and imported and not repair_existing else DEFAULT_MAX_CALLS
            max_calls = previous["max_calls"] if resuming else default_calls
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
        if sampling:
            manifest["sampling"] = sampling
        if production_lead:
            manifest["production_lead"] = previous.get("production_lead", PRODUCTION_LEAD_VERSION)
        if effort != "high" or evidence_review:
            manifest["reasoning_effort"] = effort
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
        if task:
            manifest["task_profile"] = task
            if tuning_receipt:
                manifest["context_tuning"] = tuning_receipt
        teach_drafts = (previous.get("draft_examples_version") if resuming
                        else 2 if task and task.get("revision", {}).get("teach_drafts") else None)
        if teach_drafts and teacher_drafts == 1 and not lessons and not imported and not revise_from:
            manifest["draft_examples_version"] = teach_drafts
        memory = teacher_memory if teacher_memory is not None else previous.get("teacher_memory")
        if memory is not None:
            if (not task or memory["profile_sha256"] != _digest(task) or teacher_drafts != 1
                    or imported and (max_calls == (2 if self_challenge else 1)
                                     or evidence_review and not (repair_existing or previous.get("repair_existing")))):
                raise ValueError("Teacher memory requires the original task profile and a single author")
            manifest["teacher_memory"] = memory
        repair_existing = repair_existing or previous.get("repair_existing", False)
        if self_challenge or evidence_review:
            if (teacher_drafts != 1 or environment != "text" or not task or not task.get("revision")
                    or not task.get("bind_single_draft") or not task.get("source_review")
                    or not task.get("teacher_context") or any("image" in c or c.get("revision", {}).get("preview")
                                                            for c in cases)):
                raise ValueError("Self-challenge requires a single author and a text math profile")
            minimum = (3 if repair_existing else 1 if imported else 2) + int(self_challenge)
            if production_lead:
                minimum = (3 if imported else 4) + int(self_challenge)
            if max_calls < minimum:
                raise ValueError("Reserve calls for the author challenge and the manager decision")
            if imported and not repair_existing and not review_session and max_calls > 2:
                raise ValueError("Use at most two calls for blind review or enable --repair-existing")
            if evidence_review:
                if not resuming or "review_dialogue" in previous:
                    manifest["review_dialogue"] = previous.get("review_dialogue", REVIEW_DIALOGUE)
                if any("step_count" in case for case in cases):
                    if repair_existing or revise_from or not all("step_count" in case for case in cases):
                        raise ValueError("Indexed evaluation only accepts frozen drafts")
                    if not resuming or "step_review" in previous:
                        manifest["step_review"] = previous.get("step_review", STEP_REVIEW_VERSION)
                    if focused_steps:
                        manifest["focused_steps"] = FOCUSED_STEPS
                        if review_session:
                            manifest["review_session"] = REVIEW_SESSION
                        if review_memory is not None:
                            manifest["review_memory"] = review_memory
                    if verify_prefix:
                        if max_calls != 2:
                            raise ValueError("Reserve exactly two calls for prefix checking")
                        manifest["verify_prefix"] = True
                manifest.update(work_unit=previous.get("work_unit", EVIDENCE_VERSION),
                                initial_challenge=self_challenge)
            else:
                manifest["work_unit"] = previous.get("work_unit", UNIT_VERSION)
        if repair_existing:
            if not (environment and imported and "revision" in task and max_calls >= 3):
                raise ValueError("Repair requires an agent environment, a revision profile, "
                                 "teacher_work on every row and at least three calls")
            manifest["repair_existing"] = True
        if environment:
            # A blind review never runs the author or grants execution receipts to an imported draft.
            review_only = imported and (max_calls == (2 if self_challenge else 1)
                                        or evidence_review and not repair_existing)
            if (not task or teacher_drafts != 1 or environment not in ("text", "python")
                    or (environment == "python") != (notebook is not None)
                    or (not review_only and not repair_existing and not production_lead
                        and any("teacher_work" in c for c in cases))):
                raise ValueError("Use new exercises or review frozen drafts with one call per case")
            manifest["environment"] = dict(version=previous.get("environment", {}).get("version", ENVIRONMENT_VERSION),
                                           mode=environment)
        if edition:
            if not task and (not model_review or teacher_drafts != 1):
                raise ValueError("Paired tutor lessons require --teacher-drafts 1 with model review")
            if teacher_drafts is None and edition["review_lessons"]:
                raise ValueError("Teacher review examples cannot be used for student review. Select solutions only.")
            manifest.update(edition)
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
        if (any("image" in case or case.get("revision", {}).get("preview") for case in cases)
                or any(isinstance(m.get("content"), list) for m in lessons + edition.get("review_lessons", []))):
            if endpoint.http(endpoint.root + "/props").get("modalities", {}).get("vision") is not True:
                raise ValueError("Enable vision on the local tutor server before using image exercises")
        if not resuming:
            started = _now()
            atomic_json(frozen, {**manifest, "started": started})
        statuses = {}
        summary = output / "summary.json"
        if summary.exists() and any(not (output / c["case_id"] / "outcome.json").exists() for c in cases):
            raise ValueError("Missing outcome in a completed batch")
        for position, case in enumerate(cases):
            key = case["case_id"]
            progress, parent = _lead_input(manifest, output, position)
            port = RecordedDialogue(output / key, endpoint, image=case.get("image"), task=task, effort=effort,
                                    sampling=sampling)
            if teacher_drafts is not None:
                outcome = _teacher_case(port, manifest, case, comparison_version,
                                        protocol if model_review else None, notebook, production=progress)
                if progress:
                    outcome["production_lead"] = complete_assignment(progress, key, outcome, parent,
                                                                     manifest["production_lead"])
            else:
                dialogue = RunTutorDialogue(port, max_calls=max_calls, answer_only=answer_only, answers=answers,
                                            election_reviewer=election_reviewer,
                                            review_version=protocol if model_review else None, task=task)
                outcome = dialogue.run(case["question"], lessons=lessons, teacher_work=case.get("teacher_work", ""),
                                       student_answer=case.get("student_answer", ""),
                                       observed_lessons=manifest.get("observed_lessons", ()))
            outcome["receipts"] = port.chain
            target = port.directory / "outcome.json"
            if target.exists():
                if _read(target) != outcome:
                    raise ValueError(f"Outcome changed during replay: {key}")
            else:
                atomic_json(target, outcome)
            if progress:
                atomic_json(output / "production-progress.json", dict(
                    case_id=key, status=outcome["status"], outcome_sha256=_digest(outcome),
                    **outcome["production_lead"]))
            statuses[key] = outcome["status"]
            print(key, outcome["status"], outcome["calls"], flush=True)
        if summary.exists():
            if _read(summary)["statuses"] != statuses:
                raise ValueError("Batch status changed during replay")
        else:
            elapsed = (datetime.now(timezone.utc) - datetime.fromisoformat(started)).total_seconds()
            atomic_json(summary, dict(statuses=statuses, wall_seconds=round(elapsed, 3)))
        return statuses
