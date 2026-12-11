# jobqueue

Durable, SQLite-backed job queue for the media pipeline. Producers enqueue a
job kind plus a JSON payload; workers claim jobs with a lease, execute a
registered handler and acknowledge with the claim's fencing token.

No external dependencies; Python standard library only.

## Usage

```python
from jobqueue import DurableQueue, WorkerPool

queue = DurableQueue("pipeline/jobs.db", lease_seconds=30, max_attempts=3)

def transcode(job):
    return run_ffmpeg(job.payload["source"])

pool = WorkerPool(queue, {"transcode": transcode}, workers=4).start()
job_id = pool.submit("transcode", {"source": "in/clip.mov"})
pool.wait_idle(timeout=60)
pool.shutdown(wait=True)
queue.close()
```

## Contract

- `enqueue(kind, payload, max_attempts=None, delay=0)` stores a job and returns
  its id.
- `claim(timeout=None, worker_id=None)` atomically claims one ready job,
  increments `attempts`, sets a lease and returns a fresh `lease_token`.
- `ack(job_id, lease_token, result=None)` completes the attempt. It must reject
  stale tokens and expired leases with `LeaseExpiredError`.
- `nack(job_id, lease_token, error=None, retry=True)` reports a failure. If the
  attempt budget is left, the job is queued again; otherwise it becomes
  `failed`. Exactly `max_attempts` claims are allowed.
- `recover_expired()` requeues or fails running jobs whose lease has expired.
- `stats()` returns counts plus summed `attempts` and `retries`.
- `wait_idle(timeout=None)` waits until no job is queued or running.
- `WorkerPool.shutdown(wait=True)` drains accepted work; `cancel_pending=True`
  cancels jobs that have not started.
- Jobs and completion state survive closing and reopening the database.

A lease is measured in seconds. A worker that exceeds its lease must not
acknowledge the attempt; the next claim gets a new token. This is what makes
completion exactly-once per claim: at most one token can finalize a job, even
after a crash and recovery.

## Tests

```bash
python -m pytest -q
```

The visible regression test `tests/test_queue.py::test_stale_ack_is_rejected`
currently reproduces the CI failure: a worker with an old lease token still
completes a recovered job. Retry-exhaustion and lease-duration bugs are under
investigation.
