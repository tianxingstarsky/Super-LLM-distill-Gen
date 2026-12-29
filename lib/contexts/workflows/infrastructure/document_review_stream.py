"""Detect a stalled local review without treating any partial text as a decision."""
from lib.contexts.datasets.contracts import assistant_target_repetition
from lib.contexts.models.contracts import ModelStreamError

_MIN_CYCLES = 8
_MAX_BLOCK = 8192


def _verbatim_block(tail):
    """Confirm entire back-to-back copies, not just a repeated quotation."""
    if len(tail) < 512 * _MIN_CYCLES:
        return None
    previous = tail.rfind(tail[-512:], 0, len(tail) - 512)
    if previous < 0:
        return None
    period = len(tail) - 512 - previous
    if period <= min(_MAX_BLOCK, len(tail) // _MIN_CYCLES) and tail.endswith(tail[-period:] * _MIN_CYCLES):
        return period


class RepeatedReview(ModelStreamError):
    def __init__(self, evidence):
        super().__init__("review_reasoning_loop")
        self.evidence = evidence


class ReviewStream:
    """Journal first. Only watch native reasoning before the model starts submitting."""

    def __init__(self, journal):
        self.journal = journal
        self._reset()

    def _reset(self):
        self.next_check = 2048
        self._seen = 0
        self._tail = ""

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
        if event.get("type") == "start":
            self._reset()
        row = self.journal.row
        if not row or row["text_chars"] or row["reasoning_chars"] < self.next_check:
            return
        self.next_check = row["reasoning_chars"] + 512
        # The UI keeps a short preview. A long review can repeat an entire
        # multi-paragraph draft, too large for eight copies in that preview.
        delta = row["reasoning_chars"] - self._seen
        self._seen = row["reasoning_chars"]
        if delta > len(row["reasoning"]):
            self._tail = ""  # Never bridge an unobserved gap.
        self._tail = (self._tail + row["reasoning"][-delta:])[-_MAX_BLOCK * _MIN_CYCLES:]
        if evidence := self.evidence(row):
            raise RepeatedReview(evidence)
        if period := _verbatim_block(self._tail):
            raise RepeatedReview({"stream_id": row["id"], "reasoning_chars": self._seen,
                                  "period_chars": period, "repetitions": _MIN_CYCLES})
