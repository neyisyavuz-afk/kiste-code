"""Durable SQLite-backed job queue with leases and retries."""

from .errors import (
    InvalidJobError,
    JobNotFoundError,
    LeaseExpiredError,
    QueueClosedError,
)
from .models import Job, JobStatus
from .pool import WorkerPool
from .queue import DurableQueue, QueueStats

__all__ = [
    "DurableQueue",
    "InvalidJobError",
    "Job",
    "JobNotFoundError",
    "JobStatus",
    "LeaseExpiredError",
    "QueueClosedError",
    "QueueStats",
    "WorkerPool",
]

__version__ = "0.6.0"
