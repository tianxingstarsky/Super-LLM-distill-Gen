"""Select complete, independently authored solutions without a second answer writer."""

from lib.prompts.workflow_tutor_dialogue import TEACHER, TEACHER_ELECTION_REVIEWER
from .tutor_dialogue import CALCULATOR, DialoguePort, _blind_order, _material, _review, submit_turn


def validate_teacher_election(drafts, max_calls, cases):
    if type(drafts) is not int or drafts not in (1, 2, 3):
        raise ValueError("Choose one, two or three teacher drafts")
    if max_calls < drafts + 1:
        raise ValueError("Too few calls for independent drafts and their review")
    if any("teacher_work" in case or "student_answer" in case for case in cases):
        raise ValueError("Teacher elections start from questions without existing solutions")


class RunTeacherElection:
    """The first solution and each challenger start with the same lessons and question."""

    def __init__(self, port: DialoguePort, *, drafts, max_calls):
        self.port = port
        self.drafts = drafts
        self.max_calls = max_calls

    def run(self, question, *, lessons=()):
        candidates, reviews, observations = [], [], []
        election = dict(candidates=candidates, order={}, selected=None)
        calls = 0
        work = ""
        initial = [{"role": "system", "content": TEACHER}, *lessons,
                   {"role": "user", "content": question}]

        def finish(status):
            return dict(status=status, calls=calls, reviews=reviews, observations=observations,
                        teacher_work=work, student_answer="", election=election)

        def turn(role, messages, required):
            nonlocal calls
            remaining = self.max_calls - calls
            # A review may use a calculator, but keep room for a repair and its verdict.
            reserve = 2 if role == "reviewer" and remaining >= 3 else 0
            tools = [CALCULATOR] if remaining > required + reserve else []
            calls, message, failure = submit_turn(
                self.port, role, messages, tools, observations, calls=calls, max_calls=self.max_calls,
                required=required, lesson_count=len(lessons) if role == "teacher" else 0,
                observation_start=len(observations), reserve=reserve)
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
            messages = [{"role": "system", "content": TEACHER_ELECTION_REVIEWER},
                        {"role": "user", "content": _material(question=question, candidate_answers=anonymous)}]
            message, failure = turn("reviewer", messages, 1)
            if failure:
                return finish(failure)
            review = _review(message["content"], anonymous)
            if not review or review["decision"] not in ("PASS", "REVISE_TEACHER"):
                return finish("invalid_review")
            label = review["label"]
            work = anonymous[label]
            accepted = review["decision"] == "PASS"
            if not reviews:
                election["call"] = calls
                election["selected" if accepted else "repair_base"] = order[label]
            reviews.append(dict(call=calls, **review))
            if accepted:
                return finish("review_passed")
            if self.max_calls - calls < 2:
                return finish("budget_exhausted")

            # Feedback belongs to the selected author. Discard the other branches.
            feedback = _material(sender="reviewer", feedback=review["feedback"])
            repair = [*initial, {"role": "assistant", "content": work},
                      {"role": "user", "name": "reviewer", "content": feedback}]
            message, failure = turn("teacher", repair, 2)
            if failure:
                return finish(failure)
            work = message["content"]
            anonymous = {"A": work}
