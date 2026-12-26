"""Separate per-run journal for advice and the exact notes assigned to each review."""
from __future__ import annotations

from contextlib import closing, contextmanager
from functools import lru_cache
import json
from pathlib import Path
import sqlite3
from uuid import uuid4

from lib.infrastructure.workflow_store import digest, now, read_json
from ..domain.run_discussion import (
    MAX_REVIEW_MESSAGES, check_discussion_message, check_discussion_target, review_message_ids,
)


_PUBLIC = "id, at, speaker, text, reply_to, unit_id"


def _recipe_digest(path):
    recipe = read_json(path)
    return digest(recipe) if isinstance(recipe, dict) else None


@lru_cache(maxsize=128)
def _display_digest(path, identity):
    # Activity and discussion side by side share a verified digest. Do not
    # retain the recipe or cache writable journal authorization.
    return _recipe_digest(path)


def _owner(run: Path, *, write=True) -> tuple[str, str]:
    if (run.is_symlink() or run.resolve().parent != run.parent.resolve()
            or any((run / name).is_symlink() for name in ("state.json", "recipe.json", "discussion.sqlite3"))):
        raise ValueError("invalid_discussion_path")
    try:
        state = read_json(run / "state.json")
        path = run / "recipe.json"
        if write:
            recipe_hash = _recipe_digest(path)
        else:
            st = path.stat()
            recipe_hash = _display_digest(path.absolute(), (st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns))
    except FileNotFoundError:
        raise ValueError("control_run_not_found") from None
    if not isinstance(state, dict) or state.get("id") != run.name:
        raise ValueError("control_run_id_mismatch")
    if recipe_hash is None or state.get("recipe_hash") != recipe_hash:
        raise ValueError("recipe_changed_create_new_run")
    return run.name, state["recipe_hash"]


@contextmanager
def _journal(run: Path, *, write: bool, timeout: float = 10):
    owner = _owner(run, write=write)
    path = run / "discussion.sqlite3"
    if not write and not path.exists():
        yield None
        return
    uri = path.absolute().as_uri() + ("?mode=rwc" if write else "?mode=ro")
    try:
        with closing(sqlite3.connect(uri, uri=True, timeout=timeout)) as db, db:
            db.row_factory = sqlite3.Row
            # Serialize read/choose/commit across workers without taking the execution lock.
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='owner'").fetchone():
                if not write:  # The first writer may still be preparing the journal.
                    yield None
                    return
                db.execute("CREATE TABLE owner (run_id TEXT, recipe_hash TEXT)")
                db.execute("INSERT INTO owner VALUES (?, ?)", owner)
                db.execute("""CREATE TABLE messages (
                    seq INTEGER PRIMARY KEY, id TEXT UNIQUE, at TEXT, speaker TEXT, text TEXT,
                    reply_to TEXT, unit_id TEXT, submission TEXT UNIQUE, payload_hash TEXT, claimed_by TEXT)""")
                db.execute("CREATE INDEX pending_notes ON messages(seq) WHERE claimed_by IS NULL AND speaker!='lead'")
                db.execute("CREATE UNIQUE INDEX lead_replies ON messages(reply_to) WHERE speaker='lead'")
                db.execute("CREATE TABLE reviews (request_id TEXT PRIMARY KEY, unit_id TEXT, message_ids TEXT)")
            if tuple(db.execute("SELECT run_id, recipe_hash FROM owner").fetchone() or ()) != owner:
                raise ValueError("control_discussion_owner_mismatch")
            yield db
    except sqlite3.Error as exc:
        raise ValueError("control_discussion_unavailable") from exc


def read_discussion(run: Path, *, limit: int = 80) -> list[dict]:
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("invalid_discussion_limit")
    with _journal(run, write=False) as db:
        if db is None:
            return []
        rows = db.execute(f"""SELECT {_PUBLIC},
            CASE WHEN speaker='lead' THEN NULL
                 WHEN claimed_by IS NULL THEN 'pending'
                 WHEN EXISTS (SELECT 1 FROM messages reply WHERE reply.speaker='lead'
                              AND reply.reply_to=note.id) THEN 'answered'
                 ELSE 'assigned' END AS status
            FROM messages note ORDER BY seq DESC LIMIT ?""", (limit,))
        messages = [{k: v for k, v in dict(row).items() if v is not None} for row in rows][::-1]
        # Display names are local attribution, never part of the review input.
        if messages and db.execute("SELECT 1 FROM sqlite_master WHERE name='supervisors'").fetchone():
            targets = {m["id"]: m for m in messages}
            marks = ",".join("?" for _ in targets)
            for key, actor, parent in db.execute(
                    f"SELECT id,actor,parent_actor FROM supervisors WHERE id IN ({marks})", tuple(targets)):
                targets[key].update(actor=actor, parent_actor=parent)
        return messages


def post_discussion(run: Path, *, request_id: str, speaker: str, text: str, reply_to: str = "",
                    unit_id: str = "", actor: str = "", parent_actor: str = "") -> dict:
    if speaker not in ("user", "supervisor"):
        raise ValueError("invalid_discussion_speaker")
    return _post(run, request_id, speaker, text, reply_to, unit_id, actor, parent_actor)


def post_lead_reply(run: Path, *, request_id: str, text: str, reply_to: str, unit_id: str = "") -> dict:
    """A review can reply once to each of the notes actually assigned to it."""
    if not reply_to:
        raise ValueError("invalid_discussion_parent")
    return _post(run, request_id, "lead", text, reply_to, unit_id)


def _post(run, request_id, speaker, text, reply_to, unit_id, actor="", parent_actor=""):
    check_discussion_target(request_id, unit_id)
    check_discussion_message(text, reply_to)
    submission = digest([speaker, request_id, reply_to if speaker == "lead" else ""])
    payload_hash = digest([text, reply_to, unit_id])
    with _journal(run, write=True) as db:
        previous = db.execute(f"SELECT {_PUBLIC}, payload_hash FROM messages WHERE submission=?",
                              (submission,)).fetchone()
        if previous:
            message = dict(previous)
            if message.pop("payload_hash") != payload_hash:
                raise ValueError("control_request_id_conflict")
            return message
        if reply_to:
            parent = db.execute("SELECT unit_id, claimed_by FROM messages WHERE id=?", (reply_to,)).fetchone()
            if not parent:
                raise ValueError("invalid_discussion_parent")
            target = parent["unit_id"]
            if speaker == "lead":
                if parent["claimed_by"] != request_id:
                    raise ValueError("discussion_not_assigned")
                target = db.execute("SELECT unit_id FROM reviews WHERE request_id=?", (request_id,)).fetchone()[0]
            if unit_id and target and unit_id != target:
                raise ValueError("discussion_unit_mismatch")
            unit_id = unit_id or target
        message = dict(id=uuid4().hex, at=now(), speaker=speaker, text=text, reply_to=reply_to, unit_id=unit_id)
        db.execute(f"""INSERT INTO messages ({_PUBLIC}, submission, payload_hash)
            VALUES (:id, :at, :speaker, :text, :reply_to, :unit_id, :submission, :payload_hash)""",
            {**message, "submission": submission, "payload_hash": payload_hash})
        if actor and speaker == "supervisor":
            db.execute("""CREATE TABLE IF NOT EXISTS supervisors (
                id TEXT PRIMARY KEY, actor TEXT, parent_actor TEXT)""")
            db.execute("INSERT INTO supervisors VALUES (?,?,?)", (message["id"], actor, parent_actor))
        return message


def _pending_threads(db, unit_id):
    roots = db.execute("""SELECT id, reply_to, length(text) AS size FROM messages
        WHERE claimed_by IS NULL AND speaker!='lead' AND unit_id IN ('', ?)
        ORDER BY seq LIMIT ?""", (unit_id, MAX_REVIEW_MESSAGES))
    for note in roots:
        thread = [note]
        while thread[-1]["reply_to"] and len(thread) < MAX_REVIEW_MESSAGES:
            parent = db.execute("SELECT id, reply_to, length(text) AS size FROM messages WHERE id=?",
                                (thread[-1]["reply_to"],)).fetchone()
            if not parent:
                raise ValueError("invalid_discussion_parent")
            thread.append(parent)
        yield thread


def _review_threads(db, unit_id, retain_advice):
    yield from _pending_threads(db, unit_id)
    if retain_advice and unit_id:
        # A measurement can matter on several revisions. Keep it in this
        # unit's review context, after pending threads, without claiming it twice.
        for note in db.execute("""SELECT m.id, length(m.text) AS size FROM messages m
                JOIN reviews r ON r.request_id=m.claimed_by
                WHERE m.speaker='supervisor' AND r.unit_id=?
                ORDER BY m.seq DESC LIMIT ?""", (unit_id, MAX_REVIEW_MESSAGES)):
            yield [note]


def review_discussion(run: Path, *, request_id: str, unit_id: str, retain_advice=False) -> list[dict]:
    """Freeze the input window even when empty. A replay must never claim newer advice."""
    check_discussion_target(request_id, unit_id)
    with _journal(run, write=True) as db:
        review = db.execute("SELECT unit_id, message_ids FROM reviews WHERE request_id=?", (request_id,)).fetchone()
        if review:
            if review["unit_id"] != unit_id:
                raise ValueError("control_request_id_conflict")
            ids = json.loads(review["message_ids"])
        else:
            ids = review_message_ids(_review_threads(db, unit_id, retain_advice))
            db.execute("INSERT INTO reviews VALUES (?, ?, ?)", (request_id, unit_id, json.dumps(ids)))
            db.executemany("""UPDATE messages SET claimed_by=? WHERE id=?
                AND claimed_by IS NULL AND speaker!='lead' AND unit_id IN ('', ?)""",
                ((request_id, message_id, unit_id) for message_id in ids))
        if not ids:
            return []
        placeholders = ",".join("?" for _ in ids)
        rows = db.execute(f"SELECT {_PUBLIC}, claimed_by FROM messages WHERE id IN ({placeholders}) ORDER BY seq", ids)
        messages = [dict(row) for row in rows]
        if len(messages) != len(ids):
            raise ValueError("control_discussion_unavailable")
        for message in messages:
            message["pending"] = message.pop("claimed_by") == request_id
        return messages
