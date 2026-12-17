"""Carry a production lead's dialogue between windows without copying it into training rows."""
from collections import deque
from copy import deepcopy
from hashlib import sha256
import json
import re

from lib.contexts.review.contracts import review_document
from lib.prompts.workflow_goal_review import (
    COMPLETE_REASON_V1, CONFIRM_PASSAGE_V1, CONFIRM_REPAIR_V1, REPAIR_QUOTES_V1,
)


def _encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _digest(value):
    return sha256(_encode(value).encode()).hexdigest()


def freeze_conversation(coaching):
    """Import reviewed exchanges as dialogue. Only an explicitly selected note guides authors."""
    if coaching is None:
        coaching = {"turns": []}
    if (not isinstance(coaching, dict) or coaching.keys() - {"turns", "author_note", "author_input"}
            or not isinstance(coaching.get("turns"), list)
            or coaching.get("author_input", "guided") not in ("guided", "question_only")
            or coaching.get("author_input") == "question_only" and coaching.get("author_note")
            or not isinstance(coaching.get("author_note", ""), str)):
        raise ValueError("invalid_goal_coaching")
    sources = set()
    for turn in coaching["turns"]:
        if (not isinstance(turn, dict) or turn.keys() != {"source", "feedback", "reflection"}
                or not all(isinstance(v, str) and v.strip() for v in turn.values())
                or not re.fullmatch("[0-9a-f]{64}", turn["source"]) or turn["source"] in sources):
            raise ValueError("invalid_goal_coaching_turn")
        sources.add(turn["source"])
    return {"version": 2, "coaching": deepcopy(coaching), "digest": _digest(coaching),
            "complete_reason": COMPLETE_REASON_V1, "confirm_repair": CONFIRM_REPAIR_V1,
            "repair_quotes": REPAIR_QUOTES_V1, "confirm_passage": CONFIRM_PASSAGE_V1}


def _pair(question, reply):
    return ({"role": "user", "content": question}, {"role": "assistant", "content": reply})


class GoalConversation:
    """One lead thread per goal, rebuilt from ordered receipts. Never nest production_context."""

    def __init__(self, frozen):
        self.version = frozen["version"]
        self.seed = frozen["digest"]
        self.taught = len(frozen["coaching"]["turns"])
        self.seen = self.size = 0
        self.history = deque()
        self.failures = deque(maxlen=4)

    def report_failure(self, row, observation=None):
        """Failures without a usable submission are events, never simulated leader replies."""
        if self.version < 2:
            return
        event = {"id": row["id"], "reason": row.get("reason") or "unassessed"}
        if observation:
            event["submission"] = observation.get("error") or observation["status"]
        self.failures.append(event)

    def remember(self, audit):
        # A submitted check can still fail delivery. Keep the observed outcome alongside the
        # decision. An unresolved or malformed submission isn't an assistant demonstration.
        pairs = []
        for index, attempt in enumerate(audit["attempts"]):
            observation = attempt["observation"]
            if observation.get("status") != "observed" or not observation.get("action"):
                continue
            dialogue = [m for m in attempt["payload"]["messages"] if m["role"] in {"user", "assistant"}]
            prior = {"previous_candidate": dialogue, "case_outcome": audit["stop"]}
            if self.version >= 2:
                prior["previous_candidate"] = review_document(dialogue)
                if index + 1 < len(audit["attempts"]):
                    prior["case_outcome"] = "returned_for_revision"
                    if edit := attempt.get("revision", {}).get("passage_edit"):
                        prior["applied_edit"] = edit
                        prior["subsequent_outcome"] = audit["stop"]
                if delivery := attempt.get("delivery"):
                    prior["delivery"] = {key: delivery[key] for key in ("status", "passed", "raw_response")
                                         if key in delivery}
            pairs.extend(_pair(_encode(prior), _encode(observation["raw_response"])))
        if not pairs:
            return
        self.seen += 1
        size = sum(len(message["content"].encode()) for message in pairs)
        self.history.append((size, _digest(pairs), pairs))
        self.size += size
        # Bound working memory in long runs. Evict only entire cases, including all revisions.
        # Original messages and decisions remain in the authenticated review receipts.
        while self.size > 256 * 1024:
            self.size -= self.history.popleft()[0]

    def snapshot(self):
        return {"taught": self.taught, "seen": self.seen, "retained": len(self.history),
                **({"recent_failures": list(self.failures)} if self.failures else {}),
                "digest": _digest([self.seed, *(key for _, key, _ in self.history)])}

    def messages(self, frozen, *, available=None):
        messages = []
        for turn in frozen["coaching"]["turns"]:
            messages.extend(_pair(turn["feedback"], turn["reflection"]))
        if available is not None:
            available -= sum(len(m["content"].encode()) for m in messages)
        retained = []
        for size, _, exchange in reversed(self.history):
            if available is not None:
                # Account for the continuity object of each tool message too.
                available -= size + 3 * len(exchange)
                if available < 0:
                    break
            retained.append(exchange)
        for exchange in reversed(retained):
            messages.extend(deepcopy(exchange))
        return messages
