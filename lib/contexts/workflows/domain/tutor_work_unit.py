"""Evidence owned by one exercise. A challenge is never a verdict or a new delivery."""


class TutorWorkUnit:
    def __init__(self, draft_call, revision):
        self.history = []
        if revision:
            self.history.append(dict(answer=revision["draft"], prior_inspection=revision["feedback"]))
        self.draft_call = draft_call  # Zero denotes an imported answer.
        self.challenges = []
        self.focus = None
        self.initial_check_due = True

    def needs_challenge(self):
        return self.initial_check_due or self.focus is not None

    def record_challenge(self, call, evidence):
        entry = dict(call=call, observation=evidence)
        if self.focus:
            entry.update(self.focus)
        self.challenges.append(entry)
        self.initial_check_due = False
        self.focus = None

    def situation(self, remaining):
        # A focused follow-up needs both an author turn and a manager decision.
        actions = ["PASS", "REVISE_TEACHER", "HOLD_SOURCE", "DEFER"]
        if remaining >= 2 and not any("manager_question" in c for c in self.challenges):
            actions.append("PROBE")
        return dict(draft_call=self.draft_call, history=self.history, challenges=self.challenges,
                    calls_after_decision=remaining, available_actions=actions)

    def request_probe(self, call, question):
        self.focus = dict(manager_call=call, manager_question=question)

    def bind_decision(self, decision):
        decision.update(draft_call=self.draft_call, challenge_calls=[c["call"] for c in self.challenges])

    def advance(self, answer, decision, next_call):
        self.history.append(dict(answer=answer, decision=decision, challenges=self.challenges))
        self.draft_call = next_call
        self.challenges = []
