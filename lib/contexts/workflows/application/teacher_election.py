"""Select complete, independently authored solutions without a second answer writer."""

from lib.prompts.workflow_tutor_dialogue import (
    COMPARE_SYMBOLS, COMPARISON_REVIEWER, CONTINUE_TEACHER, DELIVER_SYMBOLS,
    DISPLAY_COMPARISON_VERSION, FINISH_REVIEW, INITIAL_COMPARISON_VERSION, NO_MORE_TOOLS, PRIOR_CHECKS,
    INLINE_COMPARISON_VERSION, TEACHER, TEACHER_COMPARISON_VERSION, TEACHER_ELECTION_REVIEWER,
)
from ..domain.tutor_comparison import check_comparison, question_symbols
from .tutor_dialogue import CALCULATOR, DialoguePort, _blind_order, _material, _review, submit_turn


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


def validate_teacher_election(drafts, max_calls, cases):
    if type(drafts) is not int or drafts not in (1, 2, 3):
        raise ValueError("Choose one, two or three teacher drafts")
    if max_calls < drafts + 1:
        raise ValueError("Too few calls for independent drafts and their review")
    if any("teacher_work" in case or "student_answer" in case for case in cases):
        raise ValueError("Teacher elections start from questions without existing solutions")


class RunTeacherElection:
    """The first solution and each challenger start with the same lessons and question."""

    def __init__(self, port: DialoguePort, *, drafts, max_calls, comparison_version=None, notebook=None):
        self.port = port
        self.drafts = drafts
        self.max_calls = max_calls
        self.compare = comparison_version is not None
        self.initial_comparison = comparison_version == INITIAL_COMPARISON_VERSION
        self.keep_history = comparison_version == TEACHER_COMPARISON_VERSION
        self.inline_math = self.keep_history or comparison_version == INLINE_COMPARISON_VERSION
        self.source_delivery = self.inline_math or comparison_version == DISPLAY_COMPARISON_VERSION
        self.notebook = notebook

    def run(self, question, *, lessons=()):
        candidates, reviews, observations = [], [], []
        election = dict(candidates=candidates, order={}, selected=None)
        calls = 0
        work = ""
        previous = None
        symbols = question_symbols(question, mixed_script=not self.initial_comparison) if self.compare else []
        author_start = 0
        initial = [{"role": "system", "content": TEACHER}, *lessons,
                   {"role": "user", "content": question}]
        revisions = []

        def finish(status):
            return dict(status=status, calls=calls, reviews=reviews, observations=observations,
                        teacher_work=work, student_answer="", election=election)

        def comparison_checks():
            return dict(teacher_checks=[o for o in observations if o["role"] == "teacher"],
                        reviewer_checks=[o for o in observations if o["role"] == "reviewer"])

        def turn(role, messages, required):
            nonlocal calls
            remaining = self.max_calls - calls
            # A review may use a calculator, but keep room for a repair and its verdict.
            reserve = 2 if role == "reviewer" and remaining >= 3 else 0
            tools = [CALCULATOR] if remaining > required + reserve else []
            comparing = self.compare and (role == "reviewer" or bool(reviews))
            if comparing and tools and self.notebook:
                tools.append(NOTEBOOK)
            tool_retry = "default"
            delivery_note = ""
            if comparing:
                tool_retry = "recheck" if role == "teacher" and not self.initial_comparison else "off"
                instructions = [messages[0]["content"]]
                prior_checks = previous is not None if role == "reviewer" else len(reviews) > 1
                if not self.initial_comparison and prior_checks:
                    instructions.append(PRIOR_CHECKS)
                if self.source_delivery and symbols:
                    if role == "teacher":
                        delivery_note = DELIVER_SYMBOLS
                        if not tools:
                            instructions.append(delivery_note)
                    elif previous:
                        instructions.append(COMPARE_SYMBOLS)
                if not tools:
                    instructions.append(FINISH_REVIEW if role == "reviewer" and not self.initial_comparison else NO_MORE_TOOLS)
                messages[0] = dict(messages[0], content="\n".join(instructions))
            calls, message, failure = submit_turn(
                self.port, role, messages, tools, observations, calls=calls, max_calls=self.max_calls,
                required=required, lesson_count=len(lessons) if role == "teacher" and not comparing else 0,
                preserve_history=self.keep_history and role == "teacher",
                observation_start=len(observations), reserve=reserve,
                notebook=self.notebook if comparing else None, tool_retry=tool_retry, delivery_note=delivery_note)
            return message, failure

        for index in range(self.drafts):
            # Never share a candidate's tool observations, draft or assistant history.
            start = calls + 1
            message, failure = turn("teacher", list(initial), self.drafts - index + 1)
            if failure == "incomplete_output":
                # A truncated solve cannot vote or prevent the other independent draws.
                election.setdefault("incomplete", []).append(dict(start_call=start, call=calls))
                continue
            if failure:
                return finish(failure)
            candidates.append(dict(start_call=start, call=calls, answer=message["content"]))

        if not candidates:
            return finish("incomplete_output")
        order = election["order"] = _blind_order(question, candidates)
        anonymous = {label: candidates[i]["answer"] for label, i in order.items()}
        while True:
            material = dict(question=question, candidate_answers=anonymous)
            if self.compare:
                material.update(symbols=symbols, previous=previous)
                if not self.initial_comparison and previous:
                    material.update(comparison_checks())
                else:
                    material["teacher_checks"] = observations[author_start:]
            messages = [{"role": "system", "content": COMPARISON_REVIEWER if self.compare else TEACHER_ELECTION_REVIEWER},
                        {"role": "user", "content": _material(**material)}]
            review_start = len(observations)
            message, failure = turn("reviewer", messages, 1)
            if failure:
                return finish(failure)
            review = _review(message["content"], anonymous)
            if not review or review["decision"] not in ("PASS", "REVISE_TEACHER"):
                return finish("invalid_review")
            label = review["label"]
            work = anonymous[label]
            accepted = review["decision"] == "PASS"
            if self.compare and accepted:
                review["evidence"] = check_comparison(review["feedback"], question, work,
                                                      locate_math=self.source_delivery, inline_math=self.inline_math)
                if not review["evidence"]:
                    reviews.append(dict(call=calls, provisional=True, **review))
                    return finish("invalid_review")
            if not reviews:
                election["call"] = calls
                election["selected" if accepted else "repair_base"] = order[label]
            reviews.append(dict(call=calls, **review))
            if accepted:
                return finish("review_passed")
            if self.max_calls - calls < 2:
                return finish("budget_exhausted")

            # Feedback belongs to the selected author. Discard the other branches.
            context = initial
            notes = dict(sender="reviewer", feedback=review["feedback"])
            if self.compare:
                previous = dict(draft=work, feedback=review["feedback"])
                notes["symbols"] = symbols
                if not self.initial_comparison and len(reviews) > 1:
                    notes.update(comparison_checks())
                else:
                    notes.update(reviewer_checks=observations[review_start:],
                                 teacher_checks=observations[author_start:review_start])
                context = [{"role": "system", "content": CONTINUE_TEACHER}]
                if self.keep_history:
                    context.extend([*lessons, initial[-1], *revisions])
                else:
                    context.append(initial[-1])
                author_start = len(observations)
            draft = {"role": "assistant", "content": work}
            feedback = {"role": "user", "name": "reviewer", "content": _material(**notes)}
            repair = [*context, draft, feedback]
            if self.keep_history:
                # The latest feedback carries all checks and symbol indices once.
                comment = _material(sender="reviewer", feedback=review["feedback"])
                revisions.extend([draft, dict(feedback, content=comment)])
            message, failure = turn("teacher", repair, 2)
            if failure:
                return finish(failure)
            work = message["content"]
            anonymous = {"A": work}
