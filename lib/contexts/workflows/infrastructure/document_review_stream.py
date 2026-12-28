"""Detect a stalled local review without treating any partial text as a decision."""
from lib.contexts.datasets.contracts import assistant_target_repetition
from lib.contexts.models.contracts import ModelStreamError


class RepeatedReview(ModelStreamError):
    def __init__(self, evidence):
        super().__init__("review_reasoning_loop")
        self.evidence = evidence


class ReviewStream:
    """Journal first. Only watch native reasoning before the model starts submitting."""

    def __init__(self, journal):
        self.journal = journal
        self.next_check = 2048

    @staticmethod
    def evidence(row):
        if not row or row["text_chars"] or row["reasoning_chars"] < 2048:
            return None
        tail = row["reasoning"][-6144:]
        if tail[-512:] not in tail[:-512]:
            return None
        cycle = assistant_target_repetition([{"role": "assistant", "thinking": tail}])
        if cycle:
            return {"stream_id": row["id"], "reasoning_chars": row["reasoning_chars"],
                    "period": cycle["period"], "repetitions": cycle["complete_repetitions"]}

    def __call__(self, event):
        self.journal(event)
        row = self.journal.row
        if not row or row["text_chars"] or row["reasoning_chars"] < self.next_check:
            return
        self.next_check = row["reasoning_chars"] + 512
        if evidence := self.evidence(row):
            raise RepeatedReview(evidence)
