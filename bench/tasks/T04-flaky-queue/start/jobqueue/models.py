"""Job model."""

from __future__ import annotations

import enum
from dataclasses import dataclass
from typing import Any


class JobStatus(str, enum.Enum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"

    def __str__(self) -> str:  # pragma: no cover - cosmetic
        return self.value


@dataclass(frozen=True)
class Job:
    """A durable job row as handed to a worker.

    ``lease_token`` is the fencing token for the current claim. It changes on
    every claim and after lease recovery, so a worker can only acknowledge the
    attempt it actually owns.
    """

    id: str
    kind: str
    payload: Any
    status: JobStatus
    attempts: int
    max_attempts: int
    retries: int
    available_at: float
    created_at: float
    updated_at: float
    lease_expires_at: float | None = None
    lease_token: str | None = None
    worker_id: str | None = None
    result: Any = None
    last_error: str | None = None

    @property
    def terminal(self) -> bool:
        return self.status in {
            JobStatus.SUCCEEDED,
            JobStatus.FAILED,
            JobStatus.CANCELLED,
        }

    @property
    def label(self) -> str:
        return f"{self.kind}:{self.id[:8]}"
