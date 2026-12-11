"""Einfacher Worker-Pool für vollständige Kommissionierungen.

Die Worker teilen sich einen Service; jede Operation öffnet eine eigene
SQLite-Verbindung. Es gibt noch keine Lease-Wiederaufnahme.
"""

from __future__ import annotations

import threading
from typing import Any

from .service import WarehouseService


def work_once(
    service: WarehouseService, worker_id: str, *, lease_seconds: float = 60
) -> dict | None:
    task = service.claim(worker_id, lease_seconds=lease_seconds)
    if task is None:
        return None
    quantities = dict(task["lines"])
    service.pick(
        task["task_id"],
        worker_id=worker_id,
        token=task["lease_token"],
        quantities=quantities,
    )
    return service.pack(
        task["task_id"], worker_id=worker_id, token=task["lease_token"]
    )


class WorkerPool:
    def __init__(self, service: WarehouseService, workers: int = 2) -> None:
        if workers < 1:
            raise ValueError("workers muss mindestens 1 sein")
        self.service = service
        self.workers = workers

    def drain(self, *, max_tasks: int = 1000) -> list[dict]:
        results: list[dict] = []
        lock = threading.Lock()
        stop = threading.Event()

        def run(worker_id: str) -> None:
            while not stop.is_set():
                with lock:
                    if len(results) >= max_tasks:
                        stop.set()
                        return
                result = work_once(self.service, worker_id)
                if result is None:
                    return
                with lock:
                    results.append(result)

        threads = [
            threading.Thread(target=run, args=(f"worker-{index + 1}",), daemon=True)
            for index in range(self.workers)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        return results
