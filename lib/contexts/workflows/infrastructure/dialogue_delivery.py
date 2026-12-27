"""Reconcile adaptive SFT openings with their full dialogues on each packaging pass."""
from contextlib import closing, contextmanager
import sqlite3

from ..domain.dialogue import dialogue_digest


@contextmanager
def delivered_openings(recipe):
    if recipe.get("adaptive_sft_version") != 1 or "multiturn" not in recipe["targets"]:
        yield None
        return
    # SQLite owns this temporary file. A resumed package rebuilds it from
    # final decisions, including the duplicate and production-cap checks.
    with closing(sqlite3.connect("")) as connection:
        connection.execute("CREATE TABLE delivered(source TEXT, opening TEXT, dialogue TEXT, PRIMARY KEY(source, opening))")
        connection.execute("CREATE TABLE disputed(source TEXT, opening TEXT, body TEXT, dialogue TEXT, reason TEXT, "
                           "PRIMARY KEY(source, opening, body))")
        yield DeliveredOpenings(connection)


class DeliveredOpenings:
    def __init__(self, connection):
        self.connection = connection
        self.has_disputes = False

    def record(self, row):
        self.observe_review(row)
        if row["status"] == "eligible" and (followup := row.get("sft_followup")):
            self.connection.execute("INSERT INTO delivered VALUES (?, ?, ?)",
                                    (row["source_id"], followup["opening_id"], row["id"]))

    def observe_review(self, row):
        """Hold an exact opening when its continuation failed or explicitly rejected it."""
        followup = row.get("sft_followup")
        if not followup:
            return
        # A natural stop after one exchange produces no continuation row.
        # Keep failed continuations in the audit, without treating the first
        # exchange as an independent delivery or changing its saved verdict.
        reason = ("opening_followup_not_admitted" if row.get("status") in {"quarantined", "duplicate", "surplus"}
                  else None)
        body = followup.get("opening_sha256")
        for attempt in (row.get("guided_review") or {}).get("attempts", []):
            edits = (attempt.get("revision") or {}).get("turn_edits", [])
            if any(edit["turn"] == 1 for edit in edits):
                # The lead can point to a later primary defect and still have
                # requested an edit of the opening in the same conversation.
                original = attempt["payload"]["messages"]
                end = next((i for i, m in enumerate(original) if m.get("role") == "assistant"), None)
                if end is not None and dialogue_digest(original[:end + 1]) == body:
                    reason = "opening_rejected_in_dialogue"
                    break
            decision = attempt.get("observation") or {}
            focus = decision.get("focus") or {}
            if decision.get("status") != "observed" or focus.get("turn") != 1 or not focus.get("defect"):
                continue
            # The authenticated target can differ from the submitted quote by
            # its punctuation. A corrected opening supersedes it even if the
            # review also checked keep. Do not retire a different body.
            hint = attempt.get("hint") or {}
            quote = focus["defect"]
            if (hint.get("turn") == 1 and isinstance(hint.get("reconsider"), str)
                    and hint["reconsider"] and attempt.get("revision") is not None):
                quote = hint["reconsider"]
            elif (decision.get("verdict") or {}).get("keep") is not False:
                continue
            messages = attempt.get("payload", {}).get("messages", [])
            end = next((i for i, m in enumerate(messages) if m.get("role") == "assistant"), None)
            if end is None or not any(quote in (messages[end].get(k) or "")
                                      for k in ("content", "reasoning_content")):
                continue
            if dialogue_digest(messages[:end + 1]) == body:
                reason = "opening_rejected_in_dialogue"
                break
        if reason and body:
            self.connection.execute("INSERT OR IGNORE INTO disputed VALUES (?, ?, ?, ?, ?)",
                                    (row["source_id"], followup["opening_id"], body, row["id"], reason))
            self.has_disputes = True

    def reconcile(self, target, row):
        if target == "sft":
            self.mark_continued(row)
        if not self.has_disputes or row["status"] != "eligible":
            return
        if target == "sft":
            messages = row["messages"]
        elif (target in {"dpo", "orpo", "rlaif"}
              and (row.get("preference_negative_source") or {}).get("origin") == "guided_revision"):
            # Compare the actual positive, ignoring only per-format serialization metadata.
            messages = [*row["prompt"], *({k: v for k, v in m.items()
                        if k not in {"control_text_config", "control_text_node"}} for m in row["chosen"])]
        else:
            return
        match = self.connection.execute(
            "SELECT dialogue, reason FROM disputed WHERE source=? AND opening=? AND body=?",
            (row["source_id"], row["id"], dialogue_digest(messages))).fetchone()
        if match:
            row.update(status="quarantined", reason=match[1], disputed_in=match[0])

    def mark_continued(self, row):
        match = self.connection.execute("SELECT dialogue FROM delivered WHERE source=? AND opening=?",
                                        (row["source_id"], row["id"])).fetchone()
        if match:
            row.update(status="continued", continued_in=match[0])
