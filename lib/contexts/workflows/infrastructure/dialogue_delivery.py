"""Track openings already delivered in full, without retaining a batch in RAM."""
from contextlib import closing, contextmanager
import sqlite3

from ..domain.dialogue import dialogue_digest


@contextmanager
def delivered_openings(recipe):
    if recipe.get("adaptive_sft_version") != 1 or "multiturn" not in recipe["targets"]:
        yield None
        return
    # SQLite owns this temporary file. A resumed package rebuilds it from
    # admitted rows, including the final duplicate and production-cap checks.
    with closing(sqlite3.connect("")) as connection:
        connection.execute("CREATE TABLE delivered(source TEXT, opening TEXT, dialogue TEXT, PRIMARY KEY(source, opening))")
        connection.execute("CREATE TABLE disputed(source TEXT, opening TEXT, body TEXT, dialogue TEXT, "
                           "PRIMARY KEY(source, opening, body))")
        yield DeliveredOpenings(connection)


class DeliveredOpenings:
    def __init__(self, connection):
        self.connection = connection
        self.has_disputes = False

    def record(self, row):
        if followup := row.get("sft_followup"):
            self.connection.execute("INSERT INTO delivered VALUES (?, ?, ?)",
                                    (row["source_id"], followup["opening_id"], row["id"]))

    def observe_review(self, row):
        """A later, explicit rejection of the same opening supersedes an earlier approval."""
        followup = row.get("sft_followup")
        if not followup:
            return
        for attempt in (row.get("guided_review") or {}).get("attempts", []):
            decision = attempt.get("observation") or {}
            focus = decision.get("focus") or {}
            if (decision.get("status") != "observed" or (decision.get("verdict") or {}).get("keep") is not False
                    or focus.get("turn") != 1 or not focus.get("defect")):
                continue
            messages = attempt.get("payload", {}).get("messages", [])
            end = next((i for i, m in enumerate(messages) if m.get("role") == "assistant"), None)
            if end is None or not any(focus["defect"] in (messages[end].get(k) or "")
                                      for k in ("content", "reasoning_content")):
                continue
            body = dialogue_digest(messages[:end + 1])
            if body == followup.get("opening_sha256"):
                self.connection.execute("INSERT OR IGNORE INTO disputed VALUES (?, ?, ?, ?)",
                                        (row["source_id"], followup["opening_id"], body, row["id"]))
                self.has_disputes = True
                return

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
            "SELECT dialogue FROM disputed WHERE source=? AND opening=? AND body=?",
            (row["source_id"], row["id"], dialogue_digest(messages))).fetchone()
        if match:
            row.update(status="quarantined", reason="opening_rejected_in_dialogue", disputed_in=match[0])

    def mark_continued(self, row):
        match = self.connection.execute("SELECT dialogue FROM delivered WHERE source=? AND opening=?",
                                        (row["source_id"], row["id"])).fetchone()
        if match:
            row.update(status="continued", continued_in=match[0])
