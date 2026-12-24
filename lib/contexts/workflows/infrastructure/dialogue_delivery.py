"""Track openings already delivered in full, without retaining a batch in RAM."""
from contextlib import closing, contextmanager
import sqlite3


@contextmanager
def delivered_openings(recipe):
    if recipe.get("adaptive_sft_version") != 1 or "multiturn" not in recipe["targets"]:
        yield None
        return
    # SQLite owns this temporary file. A resumed package rebuilds it from
    # admitted rows, including the final duplicate and production-cap checks.
    with closing(sqlite3.connect("")) as connection:
        connection.execute("CREATE TABLE delivered(source TEXT, opening TEXT, dialogue TEXT, PRIMARY KEY(source, opening))")
        yield DeliveredOpenings(connection)


class DeliveredOpenings:
    def __init__(self, connection):
        self.connection = connection

    def record(self, row):
        if followup := row.get("sft_followup"):
            self.connection.execute("INSERT INTO delivered VALUES (?, ?, ?)",
                                    (row["source_id"], followup["opening_id"], row["id"]))

    def mark_continued(self, row):
        match = self.connection.execute("SELECT dialogue FROM delivered WHERE source=? AND opening=?",
                                        (row["source_id"], row["id"])).fetchone()
        if match:
            row.update(status="continued", continued_in=match[0])
