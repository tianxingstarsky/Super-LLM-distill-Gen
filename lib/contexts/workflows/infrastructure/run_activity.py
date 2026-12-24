"""Run-local command lifecycles. No command lines, prompts, credentials or model inputs."""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import psutil

from lib.infrastructure.workflow_store import now
from .run_discussion import _journal


@contextmanager
def observe_operation(run: Path, action: str, actor: str, parent_actor: str):
    """Commit before dispatch. Never hold a journal transaction across a worker call."""
    key = uuid4().hex
    try:
        process = psutil.Process()
        with _journal(run, write=True, timeout=0.3) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS operations (
                id TEXT PRIMARY KEY, started_at TEXT, at TEXT, action TEXT, actor TEXT,
                parent_actor TEXT, status TEXT, pid INTEGER, birth REAL)""")
            at = now()
            db.execute("INSERT INTO operations VALUES (?,?,?,?,?,?,?,?,?)",
                       (key, at, at, action, actor, parent_actor, "running", process.pid, process.create_time()))
            # Long-lived supervisors may poll the same unit for days.
            db.execute("""DELETE FROM operations WHERE rowid IN (
                SELECT rowid FROM operations WHERE status!='running' ORDER BY at DESC LIMIT -1 OFFSET 99)""")
    except (OSError, ValueError, psutil.Error):
        # Observability must not replace a protocol error or block a cancellation.
        yield
        return
    status = "failed"
    try:
        yield
        status = "completed"
    except (KeyboardInterrupt, SystemExit):
        status = "interrupted"
        raise
    finally:
        try:
            with _journal(run, write=True, timeout=0.3) as db:
                db.execute("UPDATE operations SET at=?,status=? WHERE id=?", (now(), status, key))
        except (OSError, ValueError):
            pass  # A missing completion is never promoted to success.


def read_activity(run: Path) -> list[dict]:
    with _journal(run, write=False, timeout=0.3) as db:
        if db is None or not db.execute("SELECT 1 FROM sqlite_master WHERE name='operations'").fetchone():
            return []
        rows = [dict(row) for row in db.execute("SELECT * FROM operations ORDER BY at,rowid")]
    for row in rows:
        pid, birth = row.pop("pid"), row.pop("birth")
        if row["status"] == "running":
            try:
                if psutil.Process(pid).create_time() == birth:
                    continue
            except psutil.Error:
                pass
            row["status"] = "interrupted"
    return rows
