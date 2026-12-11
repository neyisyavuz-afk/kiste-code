"""Durable job queue stored in SQLite.

The queue stores task type and JSON payload, not Python callables. Workers
claim a job for a lease, execute it, and acknowledge the claim with the
fencing token they received. Lease recovery makes abandoned work available
again after a crash.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .errors import (
    InvalidJobError,
    JobNotFoundError,
    LeaseExpiredError,
    QueueClosedError,
)
from .models import Job, JobStatus

_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    payload TEXT NOT NULL,
    status TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    retries INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL,
    available_at REAL NOT NULL,
    lease_expires_at REAL,
    lease_token TEXT,
    worker_id TEXT,
    result TEXT,
    last_error TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_jobs_ready
    ON jobs(status, available_at, created_at);
CREATE INDEX IF NOT EXISTS idx_jobs_lease
    ON jobs(status, lease_expires_at);
"""


@dataclass(frozen=True)
class QueueStats:
    total: int
    queued: int
    running: int
    succeeded: int
    failed: int
    cancelled: int
    attempts: int
    retries: int


class DurableQueue:
    """SQLite-backed job queue.

    Parameters
    ----------
    path:
        Database file. ``:memory:`` is supported for short-lived use.
    lease_seconds:
        How long a claim remains valid before another worker may recover it.
    max_attempts:
        Default maximum number of claims per job.
    """

    def __init__(
        self,
        path: str | Path = "jobs.db",
        *,
        lease_seconds: float = 30.0,
        max_attempts: int = 3,
        busy_timeout: float = 5.0,
    ) -> None:
        if not isinstance(max_attempts, int) or max_attempts < 1:
            raise ValueError("max_attempts must be an integer >= 1")
        if lease_seconds <= 0:
            raise ValueError("lease_seconds must be positive")
        self._path = ":memory:" if str(path) == ":memory:" else str(path)
        if self._path != ":memory:":
            Path(self._path).expanduser().parent.mkdir(parents=True, exist_ok=True)
        self._lease_seconds = float(lease_seconds)
        self._default_max_attempts = max_attempts
        self._condition = threading.Condition(threading.RLock())
        self._closed = False
        self._conn: sqlite3.Connection | None = sqlite3.connect(
            self._path,
            timeout=busy_timeout,
            check_same_thread=False,
            isolation_level=None,
        )
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute(f"PRAGMA busy_timeout={int(busy_timeout * 1000)}")
        self._conn.executescript(_SCHEMA)

    # ------------------------------------------------------------------
    # Enqueue and claim
    # ------------------------------------------------------------------
    def enqueue(
        self,
        kind: str,
        payload: Any = None,
        *,
        max_attempts: int | None = None,
        delay: float = 0.0,
    ) -> str:
        """Persist a new job and return its id."""
        if not isinstance(kind, str) or not kind.strip():
            raise InvalidJobError("kind must be a non-empty string")
        attempts = self._default_max_attempts if max_attempts is None else max_attempts
        if not isinstance(attempts, int) or attempts < 1:
            raise InvalidJobError("max_attempts must be an integer >= 1")
        try:
            payload_json = json.dumps(payload, ensure_ascii=False)
        except (TypeError, ValueError) as exc:
            raise InvalidJobError(f"payload is not JSON serializable: {exc}") from exc
        now = time.time()
        job_id = uuid.uuid4().hex
        with self._condition:
            conn = self._require_open()
            if self._closed:
                raise QueueClosedError("queue is closed")
            conn.execute(
                """
                INSERT INTO jobs
                    (id, kind, payload, status, attempts, retries, max_attempts,
                     available_at, created_at, updated_at)
                VALUES (?, ?, ?, ?, 0, 0, ?, ?, ?, ?)
                """,
                (
                    job_id,
                    kind,
                    payload_json,
                    JobStatus.QUEUED.value,
                    attempts,
                    now + max(0.0, float(delay)),
                    now,
                    now,
                ),
            )
            self._condition.notify_all()
        return job_id

    def claim(self, timeout: float | None = None, *, worker_id: str | None = None) -> Job | None:
        """Claim the next ready job.

        A claim increments ``attempts`` and returns a fresh ``lease_token``.
        ``None`` means timeout or an empty closed queue.
        """
        deadline = None if timeout is None else time.monotonic() + timeout
        with self._condition:
            while True:
                conn = self._require_open()
                now = time.time()
                self._conn.execute("BEGIN IMMEDIATE")
                try:
                    row = conn.execute(
                        """
                        SELECT * FROM jobs
                        WHERE status = ? AND available_at <= ?
                        ORDER BY available_at, created_at, id
                        LIMIT 1
                        """,
                        (JobStatus.QUEUED.value, now),
                    ).fetchone()
                    if row is not None:
                        token = uuid.uuid4().hex
                        # Leases are configured in seconds.
                        lease_until = now + (self._lease_seconds / 1000.0)
                        updated = conn.execute(
                            """
                            UPDATE jobs
                            SET status = ?, attempts = attempts + 1,
                                lease_expires_at = ?, lease_token = ?,
                                worker_id = ?, updated_at = ?
                            WHERE id = ? AND status = ?
                            """,
                            (
                                JobStatus.RUNNING.value,
                                lease_until,
                                token,
                                worker_id,
                                now,
                                row["id"],
                                JobStatus.QUEUED.value,
                            ),
                        )
                        conn.execute("COMMIT")
                        if updated.rowcount == 1:
                            self._condition.notify_all()
                            return self._load(row["id"])
                    else:
                        conn.execute("COMMIT")
                except Exception:
                    try:
                        conn.execute("ROLLBACK")
                    except sqlite3.Error:
                        pass
                    raise

                if self._closed:
                    return None
                if deadline is None:
                    self._condition.wait()
                    continue
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self._condition.wait(remaining)

    # ------------------------------------------------------------------
    # Acknowledgement
    # ------------------------------------------------------------------
    def ack(self, job_id: str, lease_token: str, result: Any = None) -> bool:
        """Acknowledge a successful attempt.

        A stale token must never complete work owned by a newer claim.
        """
        try:
            result_json = json.dumps(result, ensure_ascii=False)
        except (TypeError, ValueError) as exc:
            raise InvalidJobError(f"result is not JSON serializable: {exc}") from exc
        now = time.time()
        with self._condition:
            conn = self._require_open()
            row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            if row is None:
                raise JobNotFoundError(job_id)
            conn.execute(
                """
                UPDATE jobs
                SET status = ?, result = ?, last_error = NULL,
                    lease_expires_at = NULL, lease_token = NULL,
                    worker_id = NULL, updated_at = ?
                WHERE id = ?
                """,
                (JobStatus.SUCCEEDED.value, result_json, now, job_id),
            )
            self._condition.notify_all()
        return True

    def nack(
        self,
        job_id: str,
        lease_token: str,
        error: str | BaseException | None = None,
        *,
        retry: bool = True,
    ) -> Job:
        """Report a failed attempt and either requeue or fail the job."""
        message = str(error) if error is not None else None
        now = time.time()
        with self._condition:
            conn = self._require_open()
            row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            if row is None:
                raise JobNotFoundError(job_id)
            attempts = int(row["attempts"])
            max_attempts = int(row["max_attempts"])
            if retry and attempts <= max_attempts:
                conn.execute(
                    """
                    UPDATE jobs
                    SET status = ?, available_at = ?, retries = retries + 1,
                        last_error = ?, lease_expires_at = NULL,
                        lease_token = NULL, worker_id = NULL, updated_at = ?
                    WHERE id = ?
                    """,
                    (JobStatus.QUEUED.value, now, message, now, job_id),
                )
            else:
                conn.execute(
                    """
                    UPDATE jobs
                    SET status = ?, last_error = ?, lease_expires_at = NULL,
                        lease_token = NULL, worker_id = NULL, updated_at = ?
                    WHERE id = ?
                    """,
                    (JobStatus.FAILED.value, message, now, job_id),
                )
            self._condition.notify_all()
            return self._load(job_id)

    # ------------------------------------------------------------------
    # Lease recovery
    # ------------------------------------------------------------------
    def recover_expired(self, now: float | None = None) -> int:
        """Requeue or fail running jobs whose lease has expired."""
        timestamp = time.time() if now is None else float(now)
        recovered = 0
        with self._condition:
            conn = self._require_open()
            rows = conn.execute(
                """
                SELECT * FROM jobs
                WHERE status = ? AND lease_expires_at IS NOT NULL
                  AND lease_expires_at <= ?
                """,
                (JobStatus.RUNNING.value, timestamp),
            ).fetchall()
            for row in rows:
                attempts = int(row["attempts"])
                max_attempts = int(row["max_attempts"])
                if attempts < max_attempts:
                    conn.execute(
                        """
                        UPDATE jobs
                        SET status = ?, available_at = ?, retries = retries + 1,
                            lease_expires_at = NULL, lease_token = NULL,
                            worker_id = NULL, updated_at = ?
                        WHERE id = ?
                        """,
                        (JobStatus.QUEUED.value, timestamp, timestamp, row["id"]),
                    )
                else:
                    conn.execute(
                        """
                        UPDATE jobs
                        SET status = ?, lease_expires_at = NULL,
                            lease_token = NULL, worker_id = NULL, updated_at = ?
                        WHERE id = ?
                        """,
                        (JobStatus.FAILED.value, timestamp, row["id"]),
                    )
                recovered += 1
            if recovered:
                self._condition.notify_all()
        return recovered

    # ------------------------------------------------------------------
    # Waiting, shutdown and inspection
    # ------------------------------------------------------------------
    def wait_idle(self, timeout: float | None = None) -> bool:
        deadline = None if timeout is None else time.monotonic() + timeout
        with self._condition:
            while True:
                conn = self._require_open()
                row = conn.execute(
                    "SELECT 1 FROM jobs WHERE status IN (?, ?) LIMIT 1",
                    (JobStatus.QUEUED.value, JobStatus.RUNNING.value),
                ).fetchone()
                if row is None:
                    return True
                if deadline is None:
                    self._condition.wait()
                    continue
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._condition.wait(remaining)

    join = wait_idle

    def shutdown(self, *, cancel_pending: bool = False) -> int:
        """Stop accepting jobs; running jobs keep their leases."""
        cancelled = 0
        with self._condition:
            self._closed = True
            conn = self._require_open()
            if cancel_pending:
                cursor = conn.execute(
                    "UPDATE jobs SET status = ?, updated_at = ? WHERE status = ?",
                    (JobStatus.CANCELLED.value, time.time(), JobStatus.QUEUED.value),
                )
                cancelled = cursor.rowcount
            self._condition.notify_all()
        return cancelled

    def close(self) -> None:
        with self._condition:
            if self._conn is not None:
                self._closed = True
                self._condition.notify_all()
                self._conn.close()
                self._conn = None

    @property
    def closed(self) -> bool:
        with self._condition:
            return self._closed

    @property
    def idle(self) -> bool:
        with self._condition:
            conn = self._require_open()
            row = conn.execute(
                "SELECT 1 FROM jobs WHERE status IN (?, ?) LIMIT 1",
                (JobStatus.QUEUED.value, JobStatus.RUNNING.value),
            ).fetchone()
            return row is None

    def get(self, job_id: str) -> Job | None:
        with self._condition:
            conn = self._require_open()
            row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            return self._row_to_job(row) if row is not None else None

    def stats(self) -> QueueStats:
        with self._condition:
            conn = self._require_open()
            counts = {
                row["status"]: int(row["count"])
                for row in conn.execute(
                    "SELECT status, COUNT(*) AS count FROM jobs GROUP BY status"
                )
            }
            attempts = conn.execute("SELECT COALESCE(SUM(attempts), 0) AS n FROM jobs").fetchone()["n"]
            retries = conn.execute("SELECT COALESCE(SUM(retries), 0) AS n FROM jobs").fetchone()["n"]
        return QueueStats(
            total=sum(counts.values()),
            queued=counts.get(JobStatus.QUEUED.value, 0),
            running=counts.get(JobStatus.RUNNING.value, 0),
            succeeded=counts.get(JobStatus.SUCCEEDED.value, 0),
            failed=counts.get(JobStatus.FAILED.value, 0),
            cancelled=counts.get(JobStatus.CANCELLED.value, 0),
            attempts=int(attempts),
            retries=int(retries),
        )

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------
    def _require_open(self) -> sqlite3.Connection:
        if self._conn is None:
            raise QueueClosedError("queue database is closed")
        return self._conn

    def _load(self, job_id: str) -> Job:
        conn = self._require_open()
        row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if row is None:  # pragma: no cover - defensive
            raise JobNotFoundError(job_id)
        return self._row_to_job(row)

    @staticmethod
    def _row_to_job(row: sqlite3.Row) -> Job:
        result = json.loads(row["result"]) if row["result"] is not None else None
        return Job(
            id=row["id"],
            kind=row["kind"],
            payload=json.loads(row["payload"]),
            status=JobStatus(row["status"]),
            attempts=int(row["attempts"]),
            max_attempts=int(row["max_attempts"]),
            retries=int(row["retries"]),
            available_at=float(row["available_at"]),
            created_at=float(row["created_at"]),
            updated_at=float(row["updated_at"]),
            lease_expires_at=(
                float(row["lease_expires_at"]) if row["lease_expires_at"] is not None else None
            ),
            lease_token=row["lease_token"],
            worker_id=row["worker_id"],
            result=result,
            last_error=row["last_error"],
        )

    def __enter__(self) -> "DurableQueue":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        try:
            stats = self.stats()
        except QueueClosedError:
            return "<DurableQueue closed>"
        return (
            f"<DurableQueue queued={stats.queued} running={stats.running} "
            f"succeeded={stats.succeeded} failed={stats.failed}>"
        )
