"""Bounded, per-question feedback between a tutor, an answer writer and a reviewer."""
import json
from typing import Protocol

from lib.prompts.workflow_tutor_dialogue import FINISH_TEXT, REVIEWER, STUDENT, TEACHER
from ..domain.tutor_calculation import DESCRIPTION, calculate, refuted_equations


class DialoguePort(Protocol):
    def submit(self, index: int, role: str, messages: list, tools: list) -> dict:
        """Persist a completion before returning its OpenAI-compatible choice."""


CALCULATOR = {"type": "function", "function": {
    "name": "calculate", "description": DESCRIPTION,
    "parameters": {"type": "object", "properties": {"expression": {"type": "string"}},
                   "required": ["expression"], "additionalProperties": False},
}}


def _observe(call):
    try:
        function = call["function"]
        args = json.loads(function["arguments"])
        if function["name"] != "calculate" or not isinstance(args, dict) or set(args) != {"expression"}:
            raise ValueError("Use calculate with one expression")
        return {"expression": args["expression"], "value": calculate(args["expression"])}
    except (KeyError, TypeError, ValueError, RecursionError) as error:
        return {"error": str(error) or "Invalid calculation"}


def _material(**fields):
    return json.dumps(fields, ensure_ascii=False)


def _decision(line):
    decision = line.strip().removeprefix("决定：").strip()
    if decision.startswith("**") and decision.endswith("**"):
        decision = decision[2:-2]
    return decision if decision in {"PASS", "REVISE_TEACHER", "REVISE_STUDENT"} else None


def _review(text):
    heading, _, feedback = text.strip().partition("\n")
    decision = _decision(heading)
    if not decision or not feedback.strip() or any(_decision(line) for line in feedback.splitlines()):
        return None
    return {"decision": decision, "feedback": feedback.strip()}


def _calculation_feedback(question, teacher_work, student_answer):
    for role, work in (("TEACHER", teacher_work), ("STUDENT", student_answer)):
        errors = refuted_equations(question, work)
        if errors:
            return dict(decision=f"REVISE_{role}", source="calculator", errors=errors,
                        feedback="请核对原稿中这些等式，各项复算结果不相等。保留成立的部分。"
                                 + json.dumps(errors, ensure_ascii=False))
    return None


class RunTutorDialogue:
    """A new teacher draft always invalidates the old delivery and its verdict."""

    def __init__(self, port: DialoguePort, *, max_calls=8):
        self.port = port
        self.max_calls = max_calls

    def run(self, question, *, lessons=(), teacher_work="", student_answer=""):
        if self.max_calls < 3 or not question.strip() or (student_answer and not teacher_work):
            raise ValueError("Need a question, at least three calls and a source for any existing delivery")
        calls = 0
        reviews, observations = [], []
        teacher = [{"role": "system", "content": TEACHER}, *lessons,
                   {"role": "user", "content": question}]
        if teacher_work:
            teacher.append({"role": "assistant", "content": teacher_work})
        role = "reviewer" if student_answer else "student" if teacher_work else "teacher"
        correction = None

        def finish(status):
            return dict(status=status, calls=calls, reviews=reviews, observations=observations,
                        teacher_work=teacher_work, student_answer=student_answer)

        def route_back(review):
            sender = review.get("source", "reviewer")
            if review["decision"] == "REVISE_STUDENT":
                return "student", review["feedback"]
            teacher.append({"role": "user", "name": sender, "content": _material(
                sender=sender, feedback=review["feedback"], student_answer=student_answer)})
            return "teacher", None

        while calls < self.max_calls:
            # Never spend the last requests on an answer we cannot submit for review.
            required = {"teacher": 3, "student": 2, "reviewer": 1}[role]
            if self.max_calls - calls < required:
                break
            if role == "teacher":
                messages = teacher
            elif role == "student":
                work = {"teacher_work": teacher_work}
                if correction:
                    work.update(previous_delivery=student_answer, reviewer_feedback=correction)
                messages = [{"role": "system", "content": STUDENT + "\n" + _material(**work)},
                            {"role": "user", "content": question}]
            else:
                issue = _calculation_feedback(question, teacher_work, student_answer)
                if issue:
                    reviews.append(dict(call=calls, **issue))
                    role, correction = route_back(issue)
                    continue
                material = dict(question=question, teacher_work=teacher_work, student_answer=student_answer)
                if observations:
                    material["calculator_receipts"] = observations
                messages = [{"role": "system", "content": REVIEWER},
                            {"role": "user", "content": _material(**material)}]

            tools = [CALCULATOR] if role != "student" and self.max_calls - calls > required else []
            tool_round = 0
            recovered = False
            while True:
                calls += 1
                choice = self.port.submit(calls, role, list(messages), tools)
                message = choice.get("message")
                if (not isinstance(message, dict) or message.get("role") != "assistant"
                        or not isinstance(message.get("content"), (str, type(None)))):
                    return finish("incomplete_output")
                requests = message.get("tool_calls")
                if requests is not None and not isinstance(requests, list):
                    return finish("invalid_tool_request")
                if not requests:
                    # A model may emit a literal tool tag after the tool phase closes.
                    # Keep the raw response but never interpret text as an invocation.
                    if (not recovered and choice.get("finish_reason") == "stop"
                            and "<tool_call>" in (message.get("content") or "")
                            and self.max_calls - calls >= required):
                        recovered = True
                        tools = []
                        records = _material(verified_tool_returns=observations)
                        system = messages[0]["content"] + "\n" + FINISH_TEXT + "\n" + records
                        # The retry needs the current exchange, not past demonstrations of other tools.
                        start = 1 + len(lessons) if role == "teacher" else 1
                        messages = [{"role": "system", "content": system}] + [
                            m for m in messages[start:] if m["role"] != "tool" and not m.get("tool_calls")]
                        continue
                    break
                if (not tools or choice.get("finish_reason") not in ("tool_calls", "stop")
                        or len(requests) > 16 or not all(isinstance(item, dict) and
                            isinstance(item.get("id"), str) and item["id"].strip() for item in requests)
                        or len({item["id"] for item in requests}) != len(requests)):
                    return finish("invalid_tool_request")
                messages.append(message)
                results = [_observe(item) for item in requests]
                tool_round += 1
                retry = (tool_round == 1 and self.max_calls - calls > required
                         and (role == "reviewer" or any("error" in result for result in results)))
                for item, observation in zip(requests, results):
                    observations.append(dict(call=calls, role=role, **observation))
                    notice = {}
                    if role == "reviewer" or "error" in observation or tool_round > 1:
                        notice = {"more_tools_available": retry}
                        if not retry:
                            notice["status"] = "Tool phase complete. Deliver the requested text now."
                    messages.append({"role": "tool", "tool_call_id": item["id"],
                                     "content": _material(**observation, **notice)})
                if not retry:
                    tools = []

            text = (message.get("content") or "").strip()
            if choice.get("finish_reason") != "stop" or not text or "<tool_call>" in text:
                return finish("incomplete_output")
            if role == "teacher":
                teacher.append({"role": "assistant", "content": text})
                teacher_work, student_answer, correction = text, "", None
                role = "student"
            elif role == "student":
                student_answer = text
                role = "reviewer"
            else:
                review = _review(text)
                if review is None:
                    return finish("invalid_review")
                reviews.append(dict(call=calls, **review))
                if review["decision"] == "PASS":
                    return finish("review_passed")
                role, correction = route_back(review)
        return finish("budget_exhausted")
