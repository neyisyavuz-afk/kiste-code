"""Visible tests for the worker pool."""

from __future__ import annotations

import threading
import time

from jobqueue import DurableQueue, JobStatus, WorkerPool


def test_worker_pool_processes_jobs(tmp_path):
    queue = DurableQueue(tmp_path / "jobs.db", lease_seconds=10)
    seen = []
    lock = threading.Lock()

    def handle(job):
        with lock:
            seen.append(job.payload["n"])
        return "ok"

    pool = WorkerPool(queue, {"work": handle}, workers=4).start()
    for value in range(40):
        pool.submit("work", {"n": value})
    assert pool.wait_idle(timeout=10) is True
    pool.shutdown(wait=True, timeout=5)

    assert sorted(seen) == list(range(40))
    stats = queue.stats()
    assert stats.succeeded == 40
    assert stats.attempts == 40
    queue.close()


def test_handler_failure_is_retried(tmp_path):
    queue = DurableQueue(tmp_path / "jobs.db", lease_seconds=10)
    calls = []

    def handle(job):
        calls.append(job.id)
        if len(calls) < 3:
            raise RuntimeError("temporary")
        return "ok"

    pool = WorkerPool(queue, {"work": handle}, workers=2).start()
    job_id = pool.submit("work", {"x": 1}, max_attempts=3)
    assert pool.wait_idle(timeout=10) is True
    pool.shutdown(wait=True, timeout=5)

    job = queue.get(job_id)
    assert job.status is JobStatus.SUCCEEDED
    assert job.attempts == 3
    assert len(calls) == 3
    assert queue.stats().retries == 2
    queue.close()


def test_shutdown_drains_pending_jobs(tmp_path):
    queue = DurableQueue(tmp_path / "jobs.db", lease_seconds=10)
    done = []

    def handle(job):
        time.sleep(0.003)
        done.append(job.id)

    pool = WorkerPool(queue, {"work": handle}, workers=2).start()
    for _ in range(25):
        pool.submit("work")
    pool.shutdown(wait=True, timeout=10)

    assert len(done) == 25
    assert queue.stats().succeeded == 25
    queue.close()
