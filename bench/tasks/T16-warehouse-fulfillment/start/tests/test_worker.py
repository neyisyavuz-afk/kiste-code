from __future__ import annotations

from pathlib import Path

from warehouse import WarehouseService, WorkerPool

DUE = "2026-12-20T17:00:00+01:00"


def test_worker_pool_drains_reserved_shipments(tmp_path: Path) -> None:
    service = WarehouseService(tmp_path / "warehouse.db")
    service.add_stock("SKU-1", 20)
    for index in range(3):
        shipment_id = f"SHP-{index}"
        service.add_shipment(
            shipment_id,
            customer=f"Kunde {index}",
            priority=2,
            due_at=DUE,
            lines=[{"sku": "SKU-1", "quantity": 2}],
        )
        service.reserve(shipment_id)

    results = WorkerPool(service, workers=2).drain()
    assert len(results) == 3
    assert all(result["shipment_status"] == "fulfilled" for result in results)
    summary = service.stats()
    assert summary["shipments"]["fulfilled"] == 3
    assert summary["tasks"]["completed"] == 3
    assert summary["reservations"]["consumed"] == 3
