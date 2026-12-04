"""A WAL ledger for immutable upstream snapshots and sanitized terminal artifacts."""

import hashlib
import hmac
import json
import secrets
import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from time import time
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .ingest import CallInput, canonical
from .models import AuthorityEvent, DeadLetter, ToolCall, Turn
from .ops_schema import DDL_OPERATIONS
from .safe_export import Projection, export_event, project
from .verdict import HybridResult

DDL = """
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY, call_key TEXT NOT NULL, state TEXT NOT NULL
        CHECK(state IN ('pending','audited','dead')),
    attempts INTEGER NOT NULL DEFAULT 0, result TEXT,
    code TEXT
);
CREATE INDEX IF NOT EXISTS jobs_state ON jobs(state, id);
CREATE TABLE IF NOT EXISTS receipts (
    id INTEGER PRIMARY KEY, source TEXT NOT NULL, received INTEGER NOT NULL,
    rejected INTEGER NOT NULL, duplicate INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS checkpoint (
    source TEXT NOT NULL, job_id TEXT NOT NULL REFERENCES jobs(id),
    PRIMARY KEY(source, job_id)
);
CREATE TABLE IF NOT EXISTS rejected (
    source TEXT NOT NULL, record INTEGER NOT NULL, code TEXT NOT NULL, call_ref TEXT NOT NULL,
    PRIMARY KEY(source, record, code, call_ref)
);
CREATE TABLE IF NOT EXISTS events (
    id TEXT PRIMARY KEY, job_id TEXT NOT NULL REFERENCES jobs(id), ordinal INTEGER NOT NULL,
    kind TEXT NOT NULL, payload TEXT NOT NULL, UNIQUE(job_id, ordinal)
);
CREATE TABLE IF NOT EXISTS findings (
    id TEXT PRIMARY KEY, job_id TEXT NOT NULL REFERENCES jobs(id), payload TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS findings_job ON findings(job_id);
"""


@dataclass(frozen=True, slots=True)
class Job:
    id: str
    call_key: str
    item: CallInput


@dataclass(frozen=True, slots=True)
class Finished:
    job: Job
    result: HybridResult
    code: str | None = None
    elapsed_ms: float | None = None
    trace: tuple[dict[str, object], ...] = ()
    projections: dict[int, Projection] | None = None


@contextmanager
def coordinator(path: Path) -> Iterator[None]:
    """One producer per DB. The OS drops this lock when its process dies."""
    import sys

    with path.with_suffix(path.suffix + ".lock").open("a+b") as stream:
        stream.seek(0, 2)
        if stream.tell() == 0:
            stream.write(b"0")
            stream.flush()
        stream.seek(0)
        if sys.platform == "win32":
            import msvcrt

            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


class Store:
    conn: Any

    def __init__(self, path: Path):
        self.conn = sqlite3.connect(path, timeout=10, isolation_level=None)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=FULL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        version = self.conn.execute("PRAGMA user_version").fetchone()[0]
        if version not in (0, 1, 2):
            self.conn.close()
            raise ValueError("unsupported database schema")
        if version == 0:
            self.conn.executescript("BEGIN IMMEDIATE;" + DDL + "PRAGMA user_version=1; COMMIT;")
        if version < 2:
            self.conn.executescript(
                "BEGIN IMMEDIATE;" + DDL_OPERATIONS + "PRAGMA user_version=2; COMMIT;"
            )
        self._identity()

    def _identity(self) -> None:
        self.conn.execute(
            "INSERT OR IGNORE INTO settings VALUES ('identity', ?)", (secrets.token_bytes(32),)
        )
        self.key: bytes = self.conn.execute(
            "SELECT value FROM settings WHERE key='identity'"
        ).fetchone()[0]

    def close(self) -> None:
        self.conn.close()

    @contextmanager
    def tx(self) -> Iterator[None]:
        if self.conn.in_transaction:
            yield
            return
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.conn.commit()
        except BaseException:
            self.conn.rollback()
            raise

    def identify(self, value: object) -> str:
        return hmac.new(self.key, canonical(value).encode(), hashlib.sha256).hexdigest()

    def job(self, item: CallInput, version: str) -> Job:
        body = item.call.model_dump(mode="json")
        if body.get("agent_id") is None:
            body.pop("agent_id", None)
        for event in body["events"]:
            if event.get("audio") is None:
                event.pop("audio", None)
        return Job(
            self.identify(["job", version, body, item.ordered, item.issues]),
            self.identify(["call", item.call.call_id]),
            item,
        )

    def register(
        self,
        source: str,
        jobs: Sequence[Job],
        rejected: Sequence[DeadLetter],
        *,
        retry: bool = False,
    ) -> tuple[list[Job], int, dict[str, HybridResult]]:
        pending: list[Job] = []
        pending_ids: set[str] = set()
        existing: dict[str, HybridResult] = {}
        duplicates = 0
        with self.tx():
            replay = self.conn.execute(
                "SELECT 1 FROM receipts WHERE source=? LIMIT 1", (source,)
            ).fetchone()
            if retry and replay is None:
                raise ValueError("replay source not registered for this configuration")
            for job in jobs:
                if not retry:
                    inserted = self.conn.execute(
                        "INSERT OR IGNORE INTO jobs(id,call_key,state) VALUES (?,?, 'pending')",
                        (job.id, job.call_key),
                    ).rowcount
                    duplicates += int(inserted == 0)
                else:
                    duplicates += 1
                if not retry:
                    self.conn.execute(
                        "INSERT OR IGNORE INTO checkpoint VALUES(?,?)", (source, job.id)
                    )
                row = self.conn.execute(
                    "SELECT j.state, j.result FROM jobs j JOIN checkpoint c ON c.job_id=j.id "
                    "WHERE c.source=? AND j.id=?",
                    (source, job.id),
                ).fetchone()
                if row is None:
                    raise ValueError("replay job mismatch")
                state, raw = row
                if state == "dead" and retry:
                    self.conn.execute(
                        "UPDATE jobs SET state='pending', attempts=0, code=NULL WHERE id=?",
                        (job.id,),
                    )
                    state = "pending"
                if state == "pending":
                    if job.id not in pending_ids:
                        pending.append(job)
                        pending_ids.add(job.id)
                else:
                    existing[job.id] = HybridResult.model_validate_json(raw)
            self.conn.executemany(
                "INSERT OR IGNORE INTO rejected VALUES (?,?,?,?)",
                [(source, r.record, r.code, r.call_ref or "") for r in rejected],
            )
            # A diagnostic attached to an accepted call is not a rejected input record.
            accepted = {job.item.ref for job in jobs}
            refused = sum(r.call_ref is None or r.call_ref not in accepted for r in rejected)
            self.conn.execute(
                "INSERT INTO receipts(source, received, rejected, duplicate) VALUES(?,?,?,?)",
                (source, len(jobs) + refused, refused, duplicates),
            )
        return pending, duplicates, existing

    def attempt(self, job: Job, maximum: int) -> int | None:
        row = self.conn.execute(
            "UPDATE jobs SET attempts=attempts+1 WHERE id=? AND state='pending' AND attempts<? "
            "RETURNING attempts",
            (job.id, maximum),
        ).fetchone()
        return int(row[0]) if row else None

    def finish(self, batch: Sequence[Finished]) -> None:
        with self.tx():
            for done in batch:
                job, result = done.job, done.result
                updated = self.conn.execute(
                    "UPDATE jobs SET state=?, result=?, code=? WHERE id=? AND state='pending'",
                    (
                        "dead" if done.code else "audited",
                        result.model_dump_json(),
                        done.code,
                        job.id,
                    ),
                )
                if not updated.rowcount:
                    continue
                self.conn.execute("DELETE FROM events WHERE job_id=?", (job.id,))
                finding_rows = []
                offsets: dict[str, list[tuple[str, int, int]]] = {}
                for finding in result.findings:
                    ev = finding.evidence
                    identity = [finding.category, finding.rule_id, ev.model_dump(mode="json")]
                    fid = self.identify(["finding", job.id, identity])
                    finding_rows.append((fid, job.id, finding.model_dump_json()))
                    if ev.event_ref and ev.start is not None and ev.end is not None:
                        offsets.setdefault(ev.event_ref, []).append((fid, ev.start, ev.end))
                event_rows = []
                for ordinal, event in enumerate(job.item.call.events, 1):
                    exported: dict[str, object]
                    if isinstance(event, Turn):
                        projection = (done.projections or {}).get(ordinal) or project(event.text)
                        exported = export_event(event, projection)
                        exported["highlights"] = [
                            {"finding": fid, "start": span[0], "end": span[1]}
                            for fid, a, b in offsets.get(f"event-{ordinal}", ())
                            if (span := projection.locate(a, b)) is not None
                        ]
                    elif isinstance(event, ToolCall):
                        exported = export_event(event)
                    else:
                        assert isinstance(event, AuthorityEvent)
                        exported = {
                            "action": event.action,
                            "granted": event.granted,
                            "timestamp": event.timestamp.isoformat() if event.timestamp else None,
                        }
                    eid = self.identify(["event", job.id, event.event_id, ordinal])
                    event_rows.append((eid, job.id, ordinal, event.kind, json.dumps(exported)))
                self.conn.executemany("INSERT INTO events VALUES(?,?,?,?,?)", event_rows)
                self.conn.executemany("INSERT OR IGNORE INTO findings VALUES(?,?,?)", finding_rows)
                self.record_meta(done)

    def record_meta(self, done: Finished) -> None:
        call = done.job.item.call
        agent = (
            "agent-" + self.identify(["agent", call.agent_id])[:12]
            if call.agent_id
            else "unassigned"
        )
        zone = call.timezone
        if zone:
            try:
                ZoneInfo(zone)
            except (ZoneInfoNotFoundError, ValueError):
                zone = "invalid"
        self.conn.execute("DELETE FROM audit_meta WHERE job_id=?", (done.job.id,))
        self.conn.execute(
            "INSERT INTO audit_meta VALUES(?,?,?,?,?,?,?,?)",
            (
                done.job.id,
                time(),
                agent,
                call.started_at.isoformat() if call.started_at else None,
                zone,
                int(call.account.do_not_call)
                if call.account and call.account.do_not_call is not None
                else None,
                done.elapsed_ms,
                json.dumps(done.trace),
            ),
        )

    def backlog(self) -> tuple[int, int]:
        """Pending and dead-lettered jobs, answered from the state index."""
        pending, dead = (
            self.conn.execute("SELECT count(*) FROM jobs WHERE state=?", (state,)).fetchone()[0]
            for state in ("pending", "dead")
        )
        return int(pending), int(dead)

    def counts(self) -> dict[str, int]:
        received, rejected, duplicate = self.conn.execute(
            "SELECT coalesce(sum(received),0), coalesce(sum(rejected),0), "
            "coalesce(sum(duplicate),0) FROM receipts"
        ).fetchone()
        states = dict(self.conn.execute("SELECT state,count(*) FROM jobs GROUP BY state"))
        return {
            "received": received,
            "rejected": rejected,
            "duplicate": duplicate,
            "pending": states.get("pending", 0),
            "audited": states.get("audited", 0),
            "dead_lettered": states.get("dead", 0),
        }
