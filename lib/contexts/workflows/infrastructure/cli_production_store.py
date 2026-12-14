"""One SQLite ledger per locked batch. JSONL files are rebuildable projections."""

from __future__ import annotations

import json
import math
import os
import sqlite3
import tempfile
from contextlib import ExitStack
from hashlib import sha256
from pathlib import Path

from lib.io_utils import _replace_state


def _canonical(value):
    text = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    # json.loads may admit isolated surrogate escapes. SQLite text and published rows require valid UTF-8.
    text.encode()
    return text


def _unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate_field")
    return fields


def _input(raw):
    try:
        row = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_fields)
        if isinstance(row, dict):
            payload = _canonical(row)
            identity = {k: v for k, v in row.items() if k != "id"}
            identity_text = _canonical(identity) if "id" in row else payload
            return sha256(identity_text.encode()).hexdigest(), payload, None
        issue = "input_not_object"
    except (ValueError, RecursionError):
        issue = "invalid_json"
    return sha256(b"invalid\0" + raw).hexdigest(), None, _canonical([issue])


def _question_key(record):
    messages = record["messages"]
    if set(record) != {"messages"} or not isinstance(messages, list) or len(messages) != 2:
        raise ValueError("invalid_delivery")
    for turn, role in zip(messages, ("user", "assistant"), strict=True):
        if (
            set(turn) != {"role", "content"}
            or turn["role"] != role
            or not isinstance(turn["content"], str)
            or not turn["content"].strip()
        ):
            raise ValueError("invalid_delivery")
    return sha256(messages[0]["content"].strip().encode()).hexdigest()


class ProductionStore:
    """The caller holds the run lock. A terminal job cannot be edited or billed twice."""

    delivery_key = staticmethod(_question_key)

    def __init__(self, root: Path):
        self.root = Path(root)

    def __enter__(self):
        self.db = sqlite3.connect(self.root / "queue.sqlite3", timeout=30)
        try:
            self.db.executescript("""
                CREATE TABLE IF NOT EXISTS jobs (
                    seq INTEGER PRIMARY KEY, key TEXT NOT NULL UNIQUE, payload TEXT,
                    question_key TEXT UNIQUE, record TEXT, issues TEXT,
                    calls INTEGER NOT NULL DEFAULT 0, total_tokens INTEGER NOT NULL DEFAULT 0,
                    elapsed_seconds REAL NOT NULL DEFAULT 0,
                    CHECK (record IS NULL OR issues IS NULL)
                );
                CREATE INDEX IF NOT EXISTS pending_jobs ON jobs(seq)
                    WHERE record IS NULL AND issues IS NULL;
            """)
        except BaseException:
            self.db.close()
            raise
        return self

    def __exit__(self, *exc):
        self.db.close()

    def ingest(self, input_file: Path):
        with Path(input_file).open("rb") as handle, self.db:
            for number, raw in enumerate(handle):
                if number == 0:
                    raw = raw.removeprefix(b"\xef\xbb\xbf")
                raw = raw.strip()
                if raw:
                    self.db.execute(
                        "INSERT INTO jobs(key,payload,issues) VALUES (?,?,?) ON CONFLICT(key) DO NOTHING",
                        _input(raw),
                    )

    def pending(self):
        # Keyset traversal closes each cursor before the caller commits a job.
        seq = 0
        while True:
            row = self.db.execute(
                "SELECT seq,key,payload FROM jobs WHERE seq>? AND record IS NULL AND issues IS NULL "
                "ORDER BY seq LIMIT 1",
                (seq,),
            ).fetchone()
            if not row:
                return
            seq, key, payload = row
            yield key, json.loads(payload)

    def finish(self, key, *, record: dict | None, issues: list[str], usage: dict):
        calls, tokens, seconds = usage["calls"], usage["total_tokens"], usage["elapsed_seconds"]
        if (
            type(calls) is not int
            or type(tokens) is not int
            or min(calls, tokens) < 0
            or not math.isfinite(seconds)
            or seconds < 0
        ):
            raise ValueError("invalid_production_usage")
        question = output = None
        with self.db:
            if not issues:
                try:
                    question = self.delivery_key(record)
                    output = _canonical(record)
                except (KeyError, TypeError, ValueError):
                    issues = ["invalid_delivery"]
                else:
                    if self.db.execute("SELECT 1 FROM jobs WHERE question_key=?", (question,)).fetchone():
                        issues = ["duplicate_question"]
            cursor = self.db.execute(
                "UPDATE jobs SET question_key=?,record=?,issues=?,calls=?,total_tokens=?,elapsed_seconds=? "
                "WHERE key=? AND record IS NULL AND issues IS NULL",
                (
                    None if issues else question,
                    None if issues else output,
                    _canonical(issues) if issues else None,
                    calls,
                    tokens,
                    seconds,
                    key,
                ),
            )
            if cursor.rowcount != 1:
                raise ValueError("production_job_not_pending")

    def publish(self):
        summary = dict(
            accepted=0,
            quarantined=0,
            pending=0,
            calls=0,
            total_tokens=0,
            elapsed_seconds=0.0,
            unconfirmed_jobs=0,
        )
        with ExitStack() as cleanup, ExitStack() as writers:
            files = {}
            for name in ("accepted.jsonl", "quarantine.jsonl"):
                target = self.root / name
                handle = writers.enter_context(tempfile.NamedTemporaryFile(dir=self.root, delete=False))
                cleanup.callback(Path(handle.name).unlink, missing_ok=True)
                files[target] = handle
            accepted, quarantine = files.values()
            rows = self.db.execute(
                "SELECT key,record,issues,calls,total_tokens,elapsed_seconds FROM jobs ORDER BY seq"
            )
            for key, record, issues, calls, tokens, seconds in rows:
                if record is not None:
                    accepted.write(record.encode() + b"\n")
                    summary["accepted"] += 1
                elif issues is not None:
                    reasons = json.loads(issues)
                    summary["unconfirmed_jobs"] += int("unconfirmed_request" in reasons)
                    entry = _canonical({"key": key, "issues": reasons})
                    quarantine.write(entry.encode() + b"\n")
                    summary["quarantined"] += 1
                else:
                    summary["pending"] += 1
                summary["calls"] += calls
                summary["total_tokens"] += tokens
                summary["elapsed_seconds"] += seconds
            for handle in files.values():
                handle.flush()
                os.fsync(handle.fileno())
            writers.close()
            for path, handle in files.items():
                _replace_state(handle.name, path)
        summary["total"] = summary["accepted"] + summary["quarantined"] + summary["pending"]
        summary["elapsed_seconds"] = round(summary["elapsed_seconds"], 3)
        return summary
