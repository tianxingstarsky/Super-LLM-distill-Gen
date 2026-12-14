"""Durable repository inbox. Only stable deliveries are indexed, never shadow patches."""

import json
import os
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from threading import Event, Thread

from lib.io_utils import atomic_json
from .cli_production_jobs import JobFiles, previous_run
from .cli_production_store import ProductionStore, _canonical
from .cli_repository_box import _regular
from .cli_repository_input import RepositoryPack
from .cli_repository_lessons import (
    _issue_digest,
    repository_actions,
    verified_previous_failure,
)
from ..domain.dialogue import dialogue_digest
from ..domain.repository_evolution import repository_failure


@contextmanager
def worker_heartbeat(root):
    """Distinguish a long inference from an exited worker. Progress has its own timestamp."""
    halt = Event()

    def beat(status):
        atomic_json(
            root / "heartbeat.json",
            dict(
                pid=os.getpid(),
                status=status,
                launch=os.getenv("DF_REPOSITORY_LAUNCH"),
                at=datetime.now(timezone.utc).isoformat(),
            ),
        )

    def pulse():
        while not halt.wait(30):
            try:
                beat("alive")
            except OSError:
                continue

    beat("alive")
    thread = Thread(target=pulse, name="repository-heartbeat", daemon=True)
    thread.start()
    try:
        yield
    finally:
        halt.set()
        thread.join()
        beat("exited")


def load_project(projects, dependencies, row):
    if row.keys() - {"id", "project"}:
        raise ValueError("unexpected_repository_inputs")
    folder = previous_run(projects, row.get("project"))
    if not folder.is_dir() or folder.name != row["project"]:
        raise ValueError("unknown_repository_project")
    _regular((Path(projects) / row["project"]).lstat())
    manifest = folder / "task.json"
    if not manifest.is_file():
        raise ValueError("missing_repository_task")
    _regular(manifest.lstat())
    try:
        return RepositoryPack(folder, dependencies)
    except (PermissionError, IsADirectoryError, NotADirectoryError) as exc:
        raise ValueError("unreadable_repository_pack") from exc


def replay_failure(folder, summary=None):
    folder = Path(folder)
    first = json.loads((folder / "author/requests/01-assistant.json").read_bytes())
    issue = _issue_digest(first["request"])
    if summary is None:
        summary = verified_previous_failure(folder)
    if JobFiles(folder).usage() != summary["usage"]:
        raise ValueError("repository_usage_changed")
    return repository_failure(
        issue, summary, repository_actions(folder, expected_issue=issue)
    )


_METRICS = ("calls", "total_tokens", "elapsed_seconds", "unconfirmed")


def _arm_usage(folder):
    return {
        name: JobFiles(folder / name).usage()
        for name in ("control", "trial", "independent", "refine")
        if (folder / name).is_dir()
    }


def _combined(arms):
    return {field: sum(arm[field] for arm in arms.values()) for field in _METRICS}


def _learning_usage(root):
    calls, tokens, seconds = 0, 0, 0.0
    for path in root.glob("library/experience-evolution/*/official-requests/*.json"):
        if path.name.startswith("."):
            continue
        receipt = json.loads(path.read_bytes())
        usage = receipt["response_details"].get("usage", {})
        calls += usage.get("calls", 1)
        tokens += usage.get("prompt_tokens", 0) + usage.get("completion_tokens", 0)
        seconds += receipt["seconds"]
    return dict(calls=calls, total_tokens=tokens, elapsed_seconds=round(seconds, 3))


class RepositoryQueue(ProductionStore):
    """All state transitions use the single worker lock and SQLite transactions."""

    @staticmethod
    def delivery_key(record):
        if record["status"] != "checks_passed":
            raise ValueError("invalid_repository_delivery")
        return record["issue"]

    def initialize(self):
        split_usage = self.db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='arm_usage'"
        ).fetchone()
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS plans (
                job TEXT PRIMARY KEY, issue TEXT UNIQUE, pack TEXT, plan TEXT
            );
            CREATE TABLE IF NOT EXISTS observations (
                seq INTEGER PRIMARY KEY, issue TEXT UNIQUE, observation TEXT, cycle INTEGER
            );
            CREATE INDEX IF NOT EXISTS unconsumed ON observations(seq) WHERE cycle IS NULL;
            CREATE TABLE IF NOT EXISTS cycles (
                id INTEGER PRIMARY KEY, status TEXT, parent TEXT, lessons TEXT, comparisons TEXT,
                error TEXT
            );
            CREATE INDEX IF NOT EXISTS cycle_status ON cycles(status,id);
            CREATE TABLE IF NOT EXISTS arm_usage (
                job TEXT, arm TEXT, calls INTEGER, tokens INTEGER, seconds REAL, unconfirmed INTEGER,
                PRIMARY KEY(job,arm)
            );
        """)
        if not split_usage:
            with self.db:
                for (key,) in self.db.execute("SELECT key FROM jobs WHERE calls>0"):
                    self.record_usage(key, _arm_usage(self.root / "jobs" / key))

    def remember(self, failure):
        if failure:
            self.db.execute(
                """INSERT INTO observations(issue,observation) VALUES (?,?)
                   ON CONFLICT(issue) DO UPDATE SET observation=excluded.observation
                   WHERE observations.cycle IS NULL
                   AND json_type(observations.observation, '$.episodes') IS NULL
                   AND json_type(excluded.observation, '$.episodes') = 'array'""",
                (failure["issue"], _canonical(failure)),
            )

    def active(self):
        row = self.db.execute(
            "SELECT lessons FROM cycles WHERE status='adopt' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        return json.loads(row[0]) if row else []

    def trial(self):
        row = self.db.execute(
            "SELECT id,lessons,comparisons FROM cycles WHERE status='pending'"
        ).fetchone()
        if row:
            sources = [
                issue
                for (issue,) in self.db.execute(
                    "SELECT issue FROM observations WHERE cycle=?", (row[0],)
                )
            ]
            return dict(
                id=row[0],
                lessons=json.loads(row[1]),
                comparisons=json.loads(row[2]),
                sources=sources,
            )

    def plan(self, key, pack):
        issue = dialogue_digest(pack.problem)
        known = self.db.execute(
            "SELECT 1 FROM observations WHERE issue=?", (issue,)
        ).fetchone()
        row = self.db.execute(
            "SELECT job,pack,plan FROM plans WHERE issue=? OR job=?", (issue, key)
        ).fetchone()
        if row:
            if row[0] != key:
                raise ValueError("duplicate_repository_issue")
            if row[1] != pack.digest:
                raise ValueError("repository_pack_changed")
            frozen = json.loads(row[2])
            if known and frozen["trial"]:
                frozen["trial"] = None
                frozen["exclude_comparison"] = True
            return frozen
        pending = self.trial()
        plan = dict(issue=issue, stable=self.active(), trial=None if known else pending)
        if known and pending:
            plan["exclude_comparison"] = True
        with self.db:
            self.db.execute(
                "INSERT INTO plans VALUES (?,?,?,?)",
                (key, issue, pack.digest, _canonical(plan)),
            )
        return plan

    def begin_cycle(self, size, *, before_reserve=None):
        if not size or self.trial():
            return None
        # Each contrast contains a complete same-issue group. Ordinary failures
        # still need a full batch, and must never get folded into that group.
        rows = self.db.execute(
            "SELECT seq,observation FROM observations WHERE cycle IS NULL "
            "AND json_type(observation,'$.episodes') IS NOT NULL ORDER BY seq LIMIT 1"
        ).fetchall()
        if not rows:
            rows = self.db.execute(
                "SELECT seq,observation FROM observations WHERE cycle IS NULL ORDER BY seq LIMIT ?",
                (size,),
            ).fetchall()
            if len(rows) < size:
                return None
        if before_reserve:
            before_reserve()
        stable = self.active()
        parent = stable[0].partition(":")[0] if stable else None
        with self.db:
            cursor = self.db.execute(
                "INSERT INTO cycles(status,parent,comparisons) VALUES ('learning',?,'[]')",
                (parent,),
            )
            identifier = cursor.lastrowid
            self.db.executemany(
                "UPDATE observations SET cycle=? WHERE seq=?",
                [(identifier, n) for n, _ in rows],
            )
        return dict(
            id=identifier, parent=parent, failures=[json.loads(row[1]) for row in rows]
        )

    def end_cycle(self, identifier, lessons, error=None):
        status = "blocked" if error else "pending" if lessons else "no_update"
        with self.db:
            self.db.execute(
                "UPDATE cycles SET status=?,lessons=?,error=? WHERE id=? AND status='learning'",
                (status, _canonical(lessons), error, identifier),
            )

    def recover_learning(self):
        # Rediscover a verified proposal after a crash between the two durable writes.
        # When dispatch was uncertain, retrying would risk a second model request.
        for identifier, parent in self.db.execute(
            "SELECT id,parent FROM cycles WHERE status='learning'"
        ).fetchall():
            directory = self.root / "cycles" / str(identifier)
            rows = self.db.execute(
                "SELECT observation FROM observations WHERE cycle=? ORDER BY seq",
                (identifier,),
            )
            cycle = dict(
                id=identifier,
                parent=parent,
                failures=[json.loads(row[0]) for row in rows],
            )

            def missing():
                raise ValueError("interrupted_learning")

            try:
                lessons = JobFiles(directory).checkpoint("proposal", cycle, missing)
            except (ValueError, TypeError):
                self.end_cycle(identifier, [], "interrupted_learning")
            else:
                self.end_cycle(identifier, lessons)

    def decide(self, identifier, comparisons, decision):
        updated = self.db.execute(
            "UPDATE cycles SET comparisons=?,status=? WHERE id=? AND status='pending'",
            (_canonical(comparisons), decision, identifier),
        )
        if updated.rowcount != 1:
            raise ValueError("stale_repository_trial")

    def progress(self):
        cycles = dict(
            self.db.execute("SELECT status,count(*) FROM cycles GROUP BY status")
        )
        waiting, contrasts = self.db.execute(
            "SELECT count(*),count(json_type(observation,'$.episodes')) "
            "FROM observations WHERE cycle IS NULL"
        ).fetchone()
        last = self.db.execute(
            "SELECT id,status,parent,lessons,comparisons,error FROM cycles ORDER BY id DESC LIMIT 1"
        ).fetchone()
        latest = None
        if last:
            latest = dict(
                id=last[0],
                status=last[1],
                parent=last[2],
                lessons=json.loads(last[3] or "[]"),
                comparisons=json.loads(last[4]),
                error=last[5],
            )
        return dict(
            active=self.active(), latest=latest, cycles=cycles, waiting_failures=waiting - contrasts,
            waiting_contrasts=contrasts,
        )

    def record_usage(self, key, arms):
        self.db.executemany(
            "INSERT INTO arm_usage VALUES (?,?,?,?,?,?)",
            [
                (key, name, *(values[field] for field in _METRICS))
                for name, values in arms.items()
            ],
        )

    def complete(self, key, record, issues, failure, decision):
        arms = _arm_usage(self.root / "jobs" / key)
        usage = _combined(arms)
        with self.db:
            if decision:
                self.decide(*decision)
            self.remember(failure)
            self.record_usage(key, arms)
            self.finish(key, record=record, issues=issues, usage=usage)
        atomic_json(self.root / "jobs" / key / "usage.json", usage)
        atomic_json(
            self.root / "last-completed.json",
            dict(key=key, issues=issues, evolution=self.progress()),
        )

    def publish(self):
        summary = super().publish()
        evolution = self.progress()
        evolution["usage"] = _learning_usage(self.root)
        arms = {name: dict.fromkeys(_METRICS, 0) for name in ("control", "trial")}
        for name, *values in self.db.execute(
            "SELECT arm,sum(calls),sum(tokens),sum(seconds),sum(unconfirmed) FROM arm_usage GROUP BY arm"
        ):
            arms[name] = dict(zip(_METRICS, values, strict=True))
        (summary["unconfirmed_jobs"],) = self.db.execute(
            "SELECT count(DISTINCT job) FROM arm_usage WHERE unconfirmed>0"
        ).fetchone()
        # In-flight work has receipts but no terminal ledger entry yet.
        for (key,) in self.db.execute(
            "SELECT key FROM jobs JOIN plans ON job=key WHERE record IS NULL AND issues IS NULL"
        ):
            pending = _arm_usage(self.root / "jobs" / key)
            for name, usage in pending.items():
                arms.setdefault(name, dict.fromkeys(_METRICS, 0))
                for field in _METRICS:
                    arms[name][field] += usage[field]
            summary["unconfirmed_jobs"] += int(bool(_combined(pending)["unconfirmed"]))
        total = _combined(arms)
        for usage in arms.values():
            usage["elapsed_seconds"] = round(usage["elapsed_seconds"], 3)
        summary.update(total, arms=arms)
        if "independent" in arms or "refine" in arms:
            # Include only settled searches. A control and its alternatives share one issue.
            count, first, recovered = self.db.execute(
                """SELECT count(*),
                          count(CASE WHEN json_extract(record,'$.submission') LIKE '%/control/%' THEN 1 END),
                          count(CASE WHEN json_extract(record,'$.submission') LIKE '%/independent/%'
                                       OR json_extract(record,'$.submission') LIKE '%/refine/%' THEN 1 END)
                   FROM jobs WHERE key IN
                       (SELECT job FROM arm_usage WHERE arm IN ('independent','refine'))"""
            ).fetchone()
            summary["exploration"] = dict(
                tasks=count, first_pass=first, recovered=recovered, unresolved=count - first - recovered
            )
        for key, value in evolution["usage"].items():
            summary[key] += value
        summary["elapsed_seconds"] = round(summary["elapsed_seconds"], 3)
        return dict(summary, evolution=evolution)
