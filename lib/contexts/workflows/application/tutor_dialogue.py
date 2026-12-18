"""Bounded, per-question feedback between a tutor, an answer writer and a reviewer."""
import json
import re
from hashlib import sha256
from typing import Literal, Protocol

from lib.prompts.workflow_tutor_dialogue import (
    ALTERNATIVE_ANGLES, ANSWER_REVIEWER, ELECTION_REVIEWER, FINISH_TEXT, NO_MORE_TOOLS, RESOLVE_CONFLICT,
    REVIEWER, STUDENT, TEACHER, TEXT_DELIVERY, UNFINISHED_PRODUCT,
)
from lib.prompts.workflow_tutor_review import (
    DIRECT_DELIVERY_PROTOCOLS, direct_delivery, resume_work, review_messages, working_copy,
)
from lib.prompts.workflow_tutor_task import (
    DELIVER_MISSING_DRAFT, author_instruction, uses_conversation_context, writer_instruction,
)
from ..domain.tutor_calculation import DESCRIPTION, calculate, refuted_equations, unfinished_products


DEFAULT_MAX_CALLS = 10


class DialoguePort(Protocol):
    def submit(self, index: int, role: str, messages: list, tools: list) -> dict:
        """Persist a completion before returning its OpenAI-compatible choice."""


CALCULATOR = {"type": "function", "function": {
    "name": "calculate", "description": DESCRIPTION,
    "parameters": {"type": "object", "properties": {"expression": {"type": "string"}},
                   "required": ["expression"], "additionalProperties": False},
}}


NOTEBOOK = {"type": "function", "function": {
    "name": "check_python",
    "description": (
        "独立的 Python 数学笔记本，可枚举、列方程或核对计数。提供完整代码，末行用表达式返回所求值及关键分项。"
        "可用 for、range、列表、函数、math 和 itertools.combinations 等，不支持 numpy、sympy、fractions。"
        "每次从空环境开始。限时 0.5 秒，代码 4096 字节，输出 2048 字节。只执行真实工具请求。"
    ),
    "parameters": {"type": "object", "properties": {"code": {"type": "string"}},
                   "required": ["code"], "additionalProperties": False},
}}


def lesson_view(lessons, observations):
    if not observations:
        return lessons
    visible = list(lessons)
    for pair in observations:
        start = pair["offset"]
        visible[start:start + 2] = pair["messages"]
    return visible


def _observe(call, notebook=None):
    try:
        function = call["function"]
        args = json.loads(function["arguments"])
        if (notebook is not None and function["name"] == "check_python"
                and isinstance(args, dict) and set(args) == {"code"} and isinstance(args["code"], str)):
            try:
                return {"code": args["code"], "value": notebook(args["code"])}
            except ValueError as error:
                return {"code": args["code"], "error": str(error)}
        if function["name"] != "calculate" or not isinstance(args, dict) or set(args) != {"expression"}:
            raise ValueError("Use calculate with one expression")
        return {"expression": args["expression"], "value": calculate(args["expression"])}
    except (KeyError, TypeError, ValueError, RecursionError) as error:
        return {"error": str(error) or "Invalid calculation"}


def _material(**fields):
    return json.dumps(fields, ensure_ascii=False)


def _text_delivery(messages, lesson_count, observations, instruction):
    """Keep the current drafts and evidence, without demonstrations of unavailable tools."""
    records = _material(calculator_receipts=observations)
    system = "\n".join((messages[0]["content"], instruction, records))
    return [{"role": "system", "content": system}] + [
        m for m in messages[1 + lesson_count:] if m["role"] != "tool" and not m.get("tool_calls")]


_ASSERTION = re.compile(
    r"^\s*(?:[-*]\s+)?\*\*[^*\n]+[:：]\*\*|\b(?:impossible|always|never|only|must|cannot|for all)\b"
    r"|不可能|一定|仅有|唯一|必然|任意|总是", re.IGNORECASE)


def _review_excerpts(teacher_work, student_answer):
    """Locate differing labels and scope claims. These are pointers, not findings."""
    def extract(text):
        return {line.strip(): n for n, line in enumerate(text.splitlines(), 1) if _ASSERTION.search(line)}

    teacher, student = extract(teacher_work), extract(student_answer)
    excerpts = {}
    for author, lines, other in (("teacher", teacher, student), ("student", student, teacher)):
        remaining = 1400
        for line, number in lines.items():
            if line not in other and len(line) <= remaining:
                excerpts.setdefault(author, []).append({"line": number, "quote": line})
                remaining -= len(line)
    return excerpts


def _decision(line, *, source_review=False, managed=False):
    decision = line.strip().removeprefix("决定：").strip()
    if decision.startswith("**") and decision.endswith("**"):
        decision = decision[2:-2]
    if source_review and decision == "HOLD_SOURCE":
        return decision
    if managed and decision in {"PROBE", "DEFER"}:
        return decision
    return decision if decision in {"PASS", "REVISE_TEACHER", "REVISE_STUDENT"} else None


def validate_answer_count(answers, answer_only, max_calls, *, teacher_work="", student_answer=""):
    if type(answers) is not int or answers not in (1, 2, 3):
        raise ValueError("Choose one, two or three student answers")
    if answers > 1 and not answer_only:
        raise ValueError("Multiple answers require answer review mode")
    if answers > 1 and "<tool_call>" in student_answer:
        raise ValueError("An unexecuted tool request is not a completed student answer")
    minimum = answers + 2 - bool(teacher_work) - bool(student_answer)
    if max_calls < max(3, minimum):
        raise ValueError("Too few calls for all requested answers and review")


def _blind_order(question, candidates):
    """Map blind labels to original indexes, with stable replay and one entry per distinct text."""
    unique = {}
    for index, candidate in enumerate(candidates):
        unique.setdefault(candidate["answer"], index)
    ordered = sorted(unique, key=lambda text: sha256((question + "\0" + text).encode()).digest())
    return {letter: unique[text] for letter, text in zip("ABC", ordered)}


_PICK = re.compile(r"(PASS|REVISE_TEACHER|REVISE_STUDENT|HOLD_SOURCE)\s+([A-Z])")
_MANAGER_PICK = re.compile(r"(PROBE|DEFER)\s+([A-Z])")


def _pick(line, *, managed=False):
    line = line.strip().removeprefix("决定：").strip()
    if line.startswith("**") and line.endswith("**"):
        line = line[2:-2]
    return _PICK.fullmatch(line) or (_MANAGER_PICK.fullmatch(line) if managed else None)


def _review(text, labels=None, *, wrapped_label=False, bind_single=False, accept_labeled_revise=False,
            source_review=False, managed=False):
    feedback, _, verdict = text.strip().rpartition("\n")
    if managed and not (bind_single and labels and len(labels) == 1):
        return None
    if labels:
        # Only an explicit, single-author profile can route a bare ownerless
        # revision to that teacher. Never infer approval from a shorthand.
        if accept_labeled_revise and bind_single and len(labels) == 1:
            if any(re.fullmatch(r"REVISE(?:\s+[A-Z])?", line.strip()) for line in feedback.splitlines()):
                return None
            if verdict.strip() == f"REVISE {next(iter(labels))}":
                verdict = "REVISE_TEACHER"
        # Only a sole draft has an unambiguous owner without a letter. Keep the
        # same checks for a conflicting decision or missing grounds below.
        if bind_single and len(labels) == 1 and (
                verdict.strip() in {"PASS", "REVISE_TEACHER"} or source_review and verdict.strip() == "HOLD_SOURCE"
                or managed and verdict.strip() in {"PROBE", "DEFER"}):
            verdict = f"{verdict.strip()} {next(iter(labels))}"
        if wrapped_label and verdict.strip() in labels:
            # Accept only a complete, unambiguous final decision and its own label.
            feedback, _, token = feedback.rstrip().rpartition("\n")
            verdict = token.strip() + " " + verdict.strip()
        pick = _pick(verdict, managed=managed)
        if not pick or pick[2] not in labels or any(_pick(line, managed=managed) for line in feedback.splitlines()):
            return None
        verdict = pick[1]
    decision = _decision(verdict, source_review=source_review, managed=managed)
    if not decision or not feedback.strip() or any(_decision(line, source_review=source_review, managed=managed)
                                                   for line in feedback.splitlines()):
        return None
    review = {"decision": decision, "feedback": feedback.strip()}
    if labels:
        review["label"] = pick[2]
    return review


def _disputed_pass(review):
    """Detect a possible conflict, never route a revision based only on keywords."""
    evidence = review["feedback"]
    return (review["decision"] == "PASS"
            and re.search(r"不符|有误|按字面不成立|误称|误标|写反|准确说法|更准确地说|mislabel|does not match|literally false",
                          evidence, re.I) is not None
            and re.search(r"不影响|不改变|用词|措辞|自行改正|不作为|does not affect|minor|wording",
                          evidence, re.I) is not None)


def _calculation_feedback(question, teacher_work, student_answer):
    for role, work in (("TEACHER", teacher_work), ("STUDENT", student_answer)):
        errors = refuted_equations(question, work)
        if errors:
            return dict(decision=f"REVISE_{role}", source="calculator", errors=errors,
                        feedback="请核对原稿中这些等式，各项复算结果不相等。保留成立的部分。"
                                 + json.dumps(errors, ensure_ascii=False))
        gaps = unfinished_products(work)
        if gaps:
            return dict(decision=f"REVISE_{role}", source="math_format", errors=gaps,
                        feedback=UNFINISHED_PRODUCT + _material(fragments=gaps))
    return None


def submit_turn(port, role, messages, tools, observations, *, calls, max_calls, required,
                lesson_count=0, observation_start=0, reserve=0, recover_tags=True, notebook=None, preserve_history=False,
                tool_retry: Literal["default", "off", "recheck"] = "default", delivery_note="",
                declared_only=False, recover_missing_draft=False, review_session=None):
    """Run a model turn, charging tool continuations while reserving downstream requests."""
    tool_round = 0
    recovered = False
    while True:
        calls += 1
        choice = port.submit(calls, role, list(messages), tools)
        message = choice.get("message")
        if (not isinstance(message, dict) or message.get("role") != "assistant"
                or not isinstance(message.get("content"), (str, type(None)))):
            return calls, None, "incomplete_output"
        requests = message.get("tool_calls")
        if requests is not None and not isinstance(requests, list):
            return calls, None, "invalid_tool_request"
        if not requests:
            # Some local templates stop after reasoning with no visible answer.
            # Keep the original receipt private to the run. Never publish it as a draft.
            if (recover_missing_draft and not recovered and not tools and not tool_round
                    and choice.get("finish_reason") == "stop" and not (message.get("content") or "").strip()
                    and isinstance(message.get("reasoning_content"), str) and message["reasoning_content"].strip()
                    and max_calls - calls >= required + reserve):
                recovered = True
                messages = [dict(messages[0], content=messages[0]["content"] + "\n" + DELIVER_MISSING_DRAFT),
                            *messages[1:]]
                continue
            # A model may emit a literal tool tag after the tool phase closes.
            # Keep the raw response but never interpret text as an invocation.
            if (not recovered and recover_tags and choice.get("finish_reason") == "stop"
                    and "<tool_call>" in (message.get("content") or "")
                    and max_calls - calls >= required):
                recovered = True
                tools = []
                if preserve_history:
                    # Close tool access for the retry without erasing completed exchanges.
                    messages[0] = dict(messages[0], content=messages[0]["content"] + "\n" + FINISH_TEXT)
                else:
                    messages = _text_delivery(
                        messages, lesson_count, observations[observation_start:], FINISH_TEXT)
                continue
            break
        if (not tools or choice.get("finish_reason") not in ("tool_calls", "stop")
                or len(requests) > 16 or not all(isinstance(item, dict) and
                    isinstance(item.get("id"), str) and item["id"].strip() for item in requests)
                or len({item["id"] for item in requests}) != len(requests)):
            return calls, None, "invalid_tool_request"
        if declared_only:
            offered = {tool["function"]["name"] for tool in tools}
            if any(not isinstance(item.get("function"), dict)
                   or not isinstance(item["function"].get("name"), str)
                   or item["function"]["name"] not in offered for item in requests):
                return calls, None, "invalid_tool_request"
        messages.append(message)
        tool_call = calls
        if review_session:
            calls, results = review_session.collect(port, requests, calls, max_calls - reserve)
        else:
            results = [_observe(item, notebook) for item in requests]
        tool_round += 1
        # A notebook can run successfully yet reveal a flaw in the author's calculation.
        # Leave one opportunity for a corrected cell, still reserving delivery and review.
        retry = tool_round == 1 and max_calls - calls > required + reserve
        if tool_retry == "default":
            retry = retry and (role == "reviewer" or any("error" in result for result in results))
        elif tool_retry == "off":
            retry = False
        if review_session:
            tools = review_session.available(tools, max_calls - calls - reserve)
            retry = bool(tools) and not all(r.get("reused") for r in results)
            if not review_session.keep_history:
                review_session.compact(messages)
        for item, observation in zip(requests, results):
            observations.append(dict(call=tool_call, role=role, **observation))
            notice = {}
            if delivery_note or role == "reviewer" or "error" in observation or tool_round > 1 or tool_retry == "recheck":
                notice = {"more_tools_available": retry}
                if not retry:
                    field = "instruction" if "status" in observation else "status"
                    notice[field] = "Tool phase complete. Deliver the requested text now."
                    if delivery_note and item is requests[-1]:
                        notice[field] += " " + delivery_note
            messages.append({"role": "tool", "tool_call_id": item["id"],
                             "content": _material(**observation, **notice)})
        if not retry:
            tools = []

    text = (message.get("content") or "").strip()
    if choice.get("finish_reason") != "stop" or not text or "<tool_call>" in text:
        return calls, None, "incomplete_output"
    return calls, message, None


class RunTutorDialogue:
    """A new teacher draft always invalidates the old delivery and its verdict."""

    def __init__(self, port: DialoguePort, *, max_calls=DEFAULT_MAX_CALLS, answer_only=True, answers=1,
                 election_reviewer=ELECTION_REVIEWER, review_version=None, task=None):
        self.task = task
        self.port = port
        self.max_calls = max_calls
        self.answer_only = answer_only
        self.answers = answers
        self.election_reviewer = election_reviewer
        self.review_version = review_version

    def run(self, question, *, lessons=(), teacher_work="", student_answer="", observed_lessons=()):
        if self.max_calls < 3 or not question.strip() or (student_answer and not teacher_work):
            raise ValueError("Need a question, at least three calls and a source for any existing delivery")
        calls = 0
        reviews, observations = [], []
        electing = self.answers > 1
        candidates = [{"call": 0, "answer": student_answer}] if electing and student_answer else []
        election = {"candidates": candidates, "order": {}, "selected": None}
        author = author_instruction(self.task) if self.task else TEACHER
        # The student path never exposes a Python notebook, including in author demonstrations.
        lessons = lesson_view(lessons, observed_lessons)
        teacher = [{"role": "system", "content": author}, *lessons,
                   {"role": "user", "content": question}]
        if teacher_work:
            teacher.append({"role": "assistant", "content": teacher_work})
        role = "reviewer" if student_answer and not electing else "student" if teacher_work else "teacher"
        correction = None
        pending_verdict = None

        def finish(status):
            outcome = dict(status=status, calls=calls, reviews=reviews, observations=observations,
                           teacher_work=teacher_work, student_answer=student_answer)
            if self.answers > 1:
                outcome["election"] = election
            return outcome

        def route_back(review):
            sender = review.get("source", "reviewer")
            if review["decision"] == "REVISE_STUDENT":
                return "student", review["feedback"]
            if self.review_version:
                teacher[-1:] = resume_work(teacher_work, review["feedback"], student_answer=student_answer)
                return "teacher", None
            teacher.append({"role": "user", "name": sender, "content": _material(
                sender=sender, feedback=review["feedback"], student_answer=student_answer)})
            return "teacher", None

        while calls < self.max_calls:
            # Never spend the last requests on an answer we cannot submit for review.
            required = {"teacher": 3, "student": 2, "reviewer": 1}[role]
            if electing and role != "reviewer":
                required += self.answers - len(candidates) - 1
            if self.max_calls - calls < required:
                break
            if role == "teacher":
                messages = teacher
            elif role == "student":
                work = {"teacher_work": teacher_work}
                if correction and self.review_version in DIRECT_DELIVERY_PROTOCOLS:
                    work["previous_delivery"] = working_copy(student_answer, correction)
                elif correction:
                    work.update(previous_delivery=student_answer, reviewer_feedback=correction)
                if self.task:
                    writer = writer_instruction(self.task, len(candidates) if electing else 0)
                    instruction = writer + "\n" + _material(**work)
                else:
                    angle = ALTERNATIVE_ANGLES[len(candidates)] if electing else ""
                    instruction = STUDENT + "\n" + _material(**work)
                    if angle:
                        instruction += "\n" + angle
                messages = [{"role": "system", "content": instruction},
                            {"role": "user", "content": question}]
            elif electing:
                order = _blind_order(question, candidates)
                election["order"] = order
                anonymous = {label: candidates[index]["answer"] for label, index in order.items()}
                if self.review_version:
                    messages = review_messages("answer", version=self.review_version, task=self.task, question=question,
                                               candidate_answers=anonymous)
                else:
                    messages = [{"role": "system", "content": self.election_reviewer},
                                {"role": "user", "content": _material(question=question, candidate_answers=anonymous)}]
            elif self.review_version:
                if self.answer_only:
                    messages = review_messages("answer", version=self.review_version, task=self.task, question=question,
                                               student_answer=student_answer)
                else:
                    messages = review_messages("full", version=self.review_version, task=self.task, question=question,
                                               teacher_work=teacher_work, student_answer=student_answer)
            elif self.answer_only:
                messages = [{"role": "system", "content": ANSWER_REVIEWER},
                            {"role": "user", "content": _material(question=question, student_answer=student_answer)}]
            else:
                issue = _calculation_feedback(question, teacher_work, student_answer)
                if issue:
                    reviews.append(dict(call=calls, **issue))
                    role, correction = route_back(issue)
                    continue
                material = dict(question=question, teacher_work=teacher_work, student_answer=student_answer)
                if observations:
                    material["calculator_receipts"] = observations
                excerpts = _review_excerpts(teacher_work, student_answer)
                if excerpts:
                    material["distinct_claims"] = excerpts
                messages = [{"role": "system", "content": REVIEWER},
                            {"role": "user", "content": _material(**material)}]
                if pending_verdict:
                    messages.extend([{"role": "assistant", "content": pending_verdict},
                                     {"role": "user", "name": "workflow", "content": RESOLVE_CONFLICT}])

            # Keep a complete correction cycle available when starting a review with room for one.
            reserve = 3 if role == "reviewer" and self.max_calls - calls >= 4 else 0
            tools = ([CALCULATOR] if not pending_verdict and role != "student"
                     and self.max_calls - calls > required + reserve else [])
            model_verdict = self.review_version is not None and role == "reviewer"
            if model_verdict or (self.task and "calculate" not in self.task["tools"]):
                tools = []
            if role == "teacher" and reviews and reviews[-1].get("source") == "math_format":
                tools = []
            closing = (role == "teacher" and self.review_version in DIRECT_DELIVERY_PROTOCOLS
                       and not uses_conversation_context(self.task))
            if closing and not tools:
                messages = direct_delivery(teacher, NO_MORE_TOOLS)
            if role == "teacher" and not tools and teacher_work and not self.review_version:
                messages = _text_delivery(messages, len(lessons), observations, TEXT_DELIVERY)
            isolated = (self.answer_only and role == "reviewer") or (self.answers > 1 and role == "student")
            calls, message, failure = submit_turn(
                self.port, role, messages, tools, observations, calls=calls, max_calls=self.max_calls,
                required=required, lesson_count=len(lessons) if role == "teacher" else 0,
                observation_start=len(observations) if isolated else 0, reserve=reserve,
                recover_tags=not pending_verdict and not model_verdict,
                preserve_history=bool(self.review_version) and role == "teacher",
                tool_retry="off" if self.review_version else "default",
                delivery_note=NO_MORE_TOOLS if closing else "", declared_only=bool(self.task))
            if failure:
                return finish(failure)
            # Keep formatting such as a leading indented code block in the reviewed copy.
            text = message["content"] if self.review_version in DIRECT_DELIVERY_PROTOCOLS else message["content"].strip()
            if role == "teacher":
                teacher.append({"role": "assistant", "content": text})
                teacher_work, student_answer, correction = text, "", None
                role = "student"
            elif role == "student":
                if electing:
                    candidates.append({"call": calls, "answer": message["content"]})
                    if len(candidates) < self.answers:
                        continue
                else:
                    student_answer = text
                role = "reviewer"
            else:
                review = _review(text, election["order"] if electing else None)
                if review is None:
                    return finish("invalid_review")
                if electing:
                    electing = False
                    index = election["order"][review["label"]]
                    student_answer = candidates[index]["answer"]
                    election["call"] = calls
                    if review["decision"] == "PASS":
                        election["selected"] = index
                    else:
                        election["repair_base"] = index
                if not self.review_version and not self.answer_only and _disputed_pass(review):
                    reviews.append(dict(call=calls, provisional=True, **review))
                    if pending_verdict:
                        return finish("review_conflict")
                    pending_verdict = text
                    continue
                pending_verdict = None
                reviews.append(dict(call=calls, **review))
                if review["decision"] == "PASS":
                    return finish("review_passed")
                role, correction = route_back(review)
        return finish("budget_exhausted")
