"""Visible tests for the durable queue primitives."""

from __future__ import annotations

import time

import pytest

from jobqueue import DurableQueue, JobStatus, LeaseExpiredError


def test_enqueue_claim_ack_is_durable(tmp_path):
    path = tmp_path / "jobs.db"
    queue = DurableQueue(path, lease_seconds=5)
    job_id = queue.enqueue("send_mail", {"to": "ops@example.test"})

    job = queue.claim(timeout=1, worker_id="worker-a")
    assert job is not None
    assert job.id == job_id
    assert job.status is JobStatus.RUNNING
    assert job.attempts == 1
    assert job.lease_token
    assert job.payload == {"to": "ops@example.test"}

    assert queue.ack(job.id, job.lease_token, result={"sent": True}) is True
    assert queue.get(job_id).status is JobStatus.SUCCEEDED
    queue.close()

    reopened = DurableQueue(path, lease_seconds=5)
    restored = reopened.get(job_id)
    assert restored is not None
    assert restored.status is JobStatus.SUCCEEDED
    assert restored.result == {"sent": True}
    assert reopened.stats().succeeded == 1
    reopened.close()


def test_nack_requeues_until_success(tmp_path):
    queue = DurableQueue(tmp_path / "jobs.db", lease_seconds=5)
    job_id = queue.enqueue("flaky")
    first = queue.claim(timeout=1)
    assert first is not None
    queue.nack(first.id, first.lease_token, "temporary", retry=True)
    assert queue.get(job_id).status is JobStatus.QUEUED

    second = queue.claim(timeout=1)
    assert second is not None
    assert second.attempts == 2
    queue.ack(second.id, second.lease_token)
    stats = queue.stats()
    assert stats.succeeded == 1
    assert stats.retries == 1
    assert stats.attempts == 2
    queue.close()


def test_expired_lease_can_be_recovered(tmp_path):
    queue = DurableQueue(tmp_path / "jobs.db", lease_seconds=0.05)
    job_id = queue.enqueue("slow")
    job = queue.claim(timeout=1)
    assert job is not None
    time.sleep(0.1)
    assert queue.recover_expired() == 1
    recovered = queue.get(job_id)
    assert recovered.status is JobStatus.QUEUED
    assert recovered.retries == 1
    queue.close()


def test_stale_ack_is_rejected(tmp_path):
    queue = DurableQueue(tmp_path / "jobs.db", lease_seconds=0.05)
    queue.enqueue("work")
    first = queue.claim(timeout=1)
    assert first is not None
    time.sleep(0.1)
    queue.recover_expired()
    second = queue.claim(timeout=1)
    assert second is not None
    with pytest.raises(LeaseExpiredError):
        queue.ack(first.id, first.lease_token or "")
    assert queue.get(second.id).status is JobStatus.RUNNING
    queue.close()
