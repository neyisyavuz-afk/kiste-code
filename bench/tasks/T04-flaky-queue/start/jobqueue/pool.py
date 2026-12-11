"""Worker pool for :class:`~jobqueue.queue.DurableQueue`."""

from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable, Mapping

from .errors import LeaseExpiredError, QueueClosedError
from .models import Job
from .queue import DurableQueue, QueueStats

logger = logging.getLogger(__name__)

Handler = Callable[[Job], Any]


class WorkerPool:
    """Execute queued jobs with a fixed number of threads.

    Handlers are registered per job kind and receive the full :class:`Job`
    (including ``payload`` and ``lease_token``). A normal return acknowledges
    the job; an exception requeues it until ``max_attempts`` is exhausted.
    """

    def __init__(
        self,
        queue: DurableQueue,
        handlers: Mapping[str, Handler],
        *,
        workers: int = 4,
        poll_interval: float = 0.05,
        recover_interval: float = 0.25,
        on_error: Callable[[Job, BaseException], None] | None = None,
        name: str = "jobqueue",
    ) -> None:
        if workers < 1:
            raise ValueError("workers must be >= 1")
        if not handlers:
            raise ValueError("at least one handler is required")
        self.queue = queue
        self.handlers = dict(handlers)
        self.workers = workers
        self.poll_interval = poll_interval
        self.recover_interval = recover_interval
        self.on_error = on_error
        self._name = name
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._threads: list[threading.Thread] = []
        self._recovery_thread: threading.Thread | None = None
        self._started = False
        self._shutdown = False

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    def start(self) -> "WorkerPool":
        with self._lock:
            if self._shutdown:
                raise RuntimeError("pool was shut down")
            if self._started:
                return self
            self._started = True
            for index in range(self.workers):
                thread = threading.Thread(
                    target=self._worker_loop,
                    name=f"{self._name}-worker-{index}",
                    daemon=False,
                )
                thread.start()
                self._threads.append(thread)
            if self.recover_interval and self.recover_interval > 0:
                self._recovery_thread = threading.Thread(
                    target=self._recovery_loop,
                    name=f"{self._name}-recovery",
                    daemon=True,
                )
                self._recovery_thread.start()
        return self

    def submit(
        self,
        kind: str,
        payload: Any = None,
        *,
        max_attempts: int | None = None,
        delay: float = 0.0,
    ) -> str:
        if not self._started:
            self.start()
        return self.queue.enqueue(kind, payload, max_attempts=max_attempts, delay=delay)

    def wait_idle(self, timeout: float | None = None) -> bool:
        return self.queue.wait_idle(timeout)

    def shutdown(
        self,
        *,
        wait: bool = True,
        timeout: float | None = None,
        cancel_pending: bool = False,
    ) -> None:
        """Stop claiming new work; by default drain queued jobs first."""
        with self._lock:
            if self._shutdown:
                return
            self._shutdown = True
            threads = list(self._threads)
        self._stop.set()
        self.queue.shutdown(cancel_pending=cancel_pending)
        if not wait:
            return
        if timeout is None:
            self.queue.wait_idle()
            for thread in threads:
                thread.join()
        else:
            deadline = time.monotonic() + timeout
            self.queue.wait_idle(max(0.0, deadline - time.monotonic()))
            for thread in threads:
                thread.join(max(0.0, deadline - time.monotonic()))
        recovery = self._recovery_thread
        if recovery is not None:
            recovery.join(max(0.0, 1.0))

    # ------------------------------------------------------------------
    # Worker loop
    # ------------------------------------------------------------------
    def _worker_loop(self) -> None:
        while True:
            try:
                job = self.queue.claim(timeout=self.poll_interval)
            except QueueClosedError:
                return
            except Exception:  # pragma: no cover - defensive
                logger.exception("claim failed in %s", threading.current_thread().name)
                if self._stop.is_set():
                    return
                continue
            if job is None:
                if self._stop.is_set() and self.queue.idle:
                    return
                continue
            self._execute(job)

    def _execute(self, job: Job) -> None:
        handler = self.handlers.get(job.kind)
        if handler is None:
            self._safe_nack(job, f"no handler registered for kind {job.kind!r}", retry=False)
            return
        try:
            result = handler(job)
        except LeaseExpiredError:
            return
        except Exception as exc:
            if self.on_error is not None:
                try:
                    self.on_error(job, exc)
                except Exception:  # pragma: no cover - callback
                    logger.exception("on_error callback failed")
            self._safe_nack(job, exc, retry=True)
        else:
            try:
                self.queue.ack(job.id, job.lease_token or "", result=result)
            except LeaseExpiredError:
                # The lease was recovered while the handler was running. The
                # new owner decides the outcome.
                return

    def _safe_nack(self, job: Job, error: Any, *, retry: bool) -> None:
        try:
            self.queue.nack(job.id, job.lease_token or "", error, retry=retry)
        except (LeaseExpiredError, QueueClosedError):
            return

    def _recovery_loop(self) -> None:
        while not self._stop.wait(self.recover_interval):
            try:
                self.queue.recover_expired()
            except QueueClosedError:
                return
            except Exception:  # pragma: no cover - defensive
                logger.exception("lease recovery failed")

    @property
    def stats(self) -> QueueStats:
        return self.queue.stats()

    def __enter__(self) -> "WorkerPool":
        return self.start()

    def __exit__(self, exc_type, exc, tb) -> None:
        self.shutdown(wait=True)
