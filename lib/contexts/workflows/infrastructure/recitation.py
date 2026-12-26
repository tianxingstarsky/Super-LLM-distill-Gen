"""Join optional recall questions to delivered dialogue selections at final publication."""
from contextlib import closing, contextmanager
import json
import sqlite3

from lib.contexts.datasets.contracts import preferred_training_record, mark_training_control_text
from lib.domain.workflow_quality import conversation_issue
from lib.infrastructure.json_stream import iter_json_records
from lib.infrastructure.qa_history import MAX_QUESTION_CHARS, QAHistory
from ..domain.recitation import locate_passage, passage_id, question_messages, recitation_record
from .recitation_question import ask_recitation_question


@contextmanager
def prepare_recitations(runtime, candidates):
    recipe = runtime.recipe
    if (not recipe.get("qa_director", {}).get("recitation") or "sft" not in candidates
            or recipe.get("repair_inputs") or recipe.get("reasoning_required")
            or getattr(runtime, "_production_collecting", False)
            or getattr(runtime, "_production_exporting_partial", False)):
        yield None
        return
    # No network I/O while the QA publication lock is held. The temporary join
    # is bounded in RAM even when the input and the ordinary rows are spools.
    with closing(sqlite3.connect("")) as db:
        batch = RecitationBatch(runtime, db)
        batch.prepare(candidates)
        yield batch


class RecitationBatch:
    def __init__(self, runtime, db):
        self.runtime = runtime
        self.db = db
        self.stats = dict(selections=0, admitted=0, already_published=0, unresolved=0,
                          skipped_question=0, duplicate=0)
        db.executescript("""
            PRAGMA cache_size=-2048;
            CREATE TABLE sources(id TEXT PRIMARY KEY, body TEXT);
            CREATE TABLE passages(id TEXT PRIMARY KEY, body TEXT, lang TEXT, question TEXT,
                                  parent TEXT, last_sft INTEGER);
            CREATE TABLE parents(target TEXT, pos INTEGER, id TEXT, PRIMARY KEY(target, pos));
            CREATE UNIQUE INDEX at_sft ON passages(last_sft);
            CREATE TABLE questions(text TEXT PRIMARY KEY);
        """)

    def _find(self, row, contract):
        for focus in contract.get("source_line_focus") or []:
            if not isinstance(focus, dict):
                continue
            material = focus.get("material_id")
            # A production variant keeps the original material as its parent.
            if material == row.get("id") and row.get("parent_id"):
                material = row["parent_id"]
            source = self.db.execute("SELECT body FROM sources WHERE id=?", (material,)).fetchone()
            if source and (passage := locate_passage(json.loads(source[0]), focus)):
                return passage
        return None

    def prepare(self, candidates):
        inputs = self.runtime.path / "input_records.json"
        if inputs.is_file():
            for source in iter_json_records(inputs):
                if source.get("kind") == "document" and source.get("text") and source.get("source_id"):
                    self.db.execute("INSERT OR IGNORE INTO sources VALUES (?,?)",
                                    (source["id"], json.dumps(source, ensure_ascii=False)))
        for target in ("multiturn", "sft"):
            for pos, row in enumerate(candidates.get(target, ())):
                self.runtime.check_cancel()
                contract = row.get("qa_contract") or {}
                if (row.get("status") != "eligible" or row.get("images") or contract.get("visual_images")
                        or not contract.get("question") or row.get("recitation")):
                    continue
                self.db.execute("INSERT OR IGNORE INTO questions VALUES (?)", (contract["question"],))
                passage = self._find(row, contract)
                if not passage:
                    self.stats["unresolved"] += 1
                    continue
                key = passage_id(passage)
                self.db.execute("INSERT OR IGNORE INTO passages(id,body,lang) VALUES (?,?,?)",
                                (key, json.dumps(passage, ensure_ascii=False), contract.get("user_language", "zh")))
                self.db.execute("INSERT INTO parents VALUES (?,?,?)", (target, pos, key))
                if target == "sft":
                    self.db.execute("UPDATE passages SET last_sft=? WHERE id=?", (pos, key))
        with QAHistory(self.runtime.path.parent.parent / "qa-history.sqlite3") as history:
            for key, body, lang in self.db.execute("SELECT id,body,lang FROM passages ORDER BY rowid"):
                self.runtime.check_cancel()
                self.stats["selections"] += 1
                if history.has_recitation(key, exclude_run=self.runtime.state["id"]):
                    self.stats["already_published"] += 1
                    continue
                passage = json.loads(body)
                messages = question_messages(passage, lang)
                try:
                    question = ask_recitation_question(self.runtime, key=key, messages=messages).strip()
                except ValueError as exc:
                    if str(exc) != "model_visible_output_missing":
                        raise
                    question = ""
                if len(question) > MAX_QUESTION_CHARS or not recitation_record(passage, "", question, lang):
                    self.stats["skipped_question"] += 1
                elif not self.db.execute("INSERT OR IGNORE INTO questions VALUES (?)", (question,)).rowcount:
                    self.stats["duplicate"] += 1
                else:
                    self.db.execute("UPDATE passages SET question=? WHERE id=?", (question, key))

    def admitted(self, target, pos, row):
        if target in {"multiturn", "sft"}:
            self.db.execute("""UPDATE passages SET parent=? WHERE id=(
                SELECT id FROM parents WHERE target=? AND pos=?) AND parent IS NULL""",
                (row["id"], target, pos))

    def write(self, history, records, training, pos=None):
        from lib.infrastructure.workflow_review_repair import _row_training_surface_issue

        # A multi-turn-only passage is delivered at the end of the SFT stream.
        items = self.db.execute("""SELECT id,body,parent,question,lang FROM passages
            WHERE last_sft IS ? AND parent IS NOT NULL AND question IS NOT NULL""", (pos,))
        for key, body, parent, question, lang in items:
            self.runtime.check_cancel()
            if history.has_recitation(key, exclude_run=self.runtime.state["id"]):
                self.stats["already_published"] += 1
                continue
            row = recitation_record(json.loads(body), parent, question, lang)
            if conversation_issue(row["messages"]) or _row_training_surface_issue("sft", row, self.runtime.recipe):
                self.stats["skipped_question"] += 1
                continue
            if self.runtime.final_qa_duplicate(row, "sft", history):
                self.stats["duplicate"] += 1
                continue
            if self.runtime.recipe.get("qa_agent_memory_version") == 1:
                self.runtime.register_final_qa_input(row, "sft")
            training.append(mark_training_control_text(preferred_training_record("sft", row)))
            records.append(row)
            self.stats["admitted"] += 1
