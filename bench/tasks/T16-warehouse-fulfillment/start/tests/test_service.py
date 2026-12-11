from __future__ import annotations

from pathlib import Path

import pytest

from warehouse import (
    ConflictError,
    InsufficientStock,
    ValidationError,
    WarehouseService,
)

DUE = "2026-12-20T17:00:00+01:00"


def make_service(tmp_path: Path) -> WarehouseService:
    return WarehouseService(tmp_path / "warehouse.db")


def test_add_stock_is_cumulative(tmp_path: Path) -> None:
    service = make_service(tmp_path)
    first = service.add_stock("SKU-1", 5)
    second = service.add_stock("SKU-1", 3)
    assert first["on_hand"] == 5
    assert second["on_hand"] == 8


def test_add_shipment_is_idempotent_for_same_payload(tmp_path: Path) -> None:
    service = make_service(tmp_path)
    shipment = service.add_shipment(
        "SHP-1",
        customer="Kunde",
        priority=2,
        due_at=DUE,
        lines=[{"sku": "SKU-1", "quantity": 2}],
    )
    again = service.add_shipment(
        "SHP-1",
        customer="Kunde",
        priority=2,
        due_at=DUE,
        lines=[{"sku": "SKU-1", "quantity": 2}],
    )
    assert again["shipment_id"] == shipment["shipment_id"]
    with pytest.raises(ConflictError):
        service.add_shipment(
            "SHP-1",
            customer="Anders",
            priority=2,
            due_at=DUE,
            lines=[{"sku": "SKU-1", "quantity": 2}],
        )


def test_validation_rejects_bad_lines(tmp_path: Path) -> None:
    service = make_service(tmp_path)
    with pytest.raises(ValidationError):
        service.add_shipment(
            "SHP-1",
            customer="Kunde",
            priority=2,
            due_at=DUE,
            lines=[],
        )
    with pytest.raises(ValidationError):
        service.add_shipment(
            "SHP-1",
            customer="Kunde",
            priority=9,
            due_at=DUE,
            lines=[{"sku": "SKU-1", "quantity": 1}],
        )


def test_reserve_checks_available_stock(tmp_path: Path) -> None:
    service = make_service(tmp_path)
    service.add_stock("SKU-1", 3)
    service.add_shipment(
        "SHP-1",
        customer="Kunde",
        priority=2,
        due_at=DUE,
        lines=[{"sku": "SKU-1", "quantity": 5}],
    )
    with pytest.raises(InsufficientStock) as error:
        service.reserve("SHP-1")
    assert error.value.sku == "SKU-1"
    assert service.get_shipment("SHP-1")["status"] == "open"


def test_reserve_is_idempotent_while_active(tmp_path: Path) -> None:
    service = make_service(tmp_path)
    service.add_stock("SKU-1", 10)
    service.add_shipment(
        "SHP-1",
        customer="Kunde",
        priority=2,
        due_at=DUE,
        lines=[{"sku": "SKU-1", "quantity": 4}],
    )
    first = service.reserve("SHP-1", ttl_seconds=300)
    second = service.reserve("SHP-1", ttl_seconds=300)
    assert second["reservation_id"] == first["reservation_id"]
    assert service.get_shipment("SHP-1")["status"] == "reserved"


def test_full_pick_and_pack_consumes_stock(tmp_path: Path) -> None:
    service = make_service(tmp_path)
    service.add_stock("SKU-1", 10)
    service.add_shipment(
        "SHP-1",
        customer="Kunde",
        priority=2,
        due_at=DUE,
        lines=[{"sku": "SKU-1", "quantity": 4}],
    )
    service.reserve("SHP-1")
    task = service.claim("worker-1")
    assert task is not None
    picked = service.pick(
        task["task_id"],
        worker_id="worker-1",
        token=task["lease_token"],
        quantities={"SKU-1": 4},
    )
    assert picked["picked"] == {"SKU-1": 4}
    result = service.pack(
        task["task_id"], worker_id="worker-1", token=task["lease_token"]
    )
    assert result["shipment_status"] == "fulfilled"
    assert result["backorder_id"] is None
    assert service.get_shipment("SHP-1")["status"] == "fulfilled"
    stock = service.add_stock("SKU-1", 0)
    assert stock["on_hand"] == 6
    summary = service.stats()
    assert summary["shipments"]["fulfilled"] == 1
    assert summary["tasks"]["completed"] == 1


def test_claim_orders_by_priority_and_due_at(tmp_path: Path) -> None:
    service = make_service(tmp_path)
    service.add_stock("SKU-1", 20)
    for shipment_id, priority, due in (
        ("SHP-LOW", 3, "2026-12-20T10:00:00+01:00"),
        ("SHP-HIGH-LATE", 1, "2026-12-21T10:00:00+01:00"),
        ("SHP-HIGH-EARLY", 1, "2026-12-20T09:00:00+01:00"),
    ):
        service.add_shipment(
            shipment_id,
            customer="Kunde",
            priority=priority,
            due_at=due,
            lines=[{"sku": "SKU-1", "quantity": 1}],
        )
        service.reserve(shipment_id)
    first = service.claim("worker-1")
    assert first is not None
    assert first["shipment_id"] == "SHP-HIGH-EARLY"


def test_cancel_releases_reserved_shipment(tmp_path: Path) -> None:
    service = make_service(tmp_path)
    service.add_stock("SKU-1", 10)
    service.add_shipment(
        "SHP-1",
        customer="Kunde",
        priority=2,
        due_at=DUE,
        lines=[{"sku": "SKU-1", "quantity": 4}],
    )
    service.reserve("SHP-1")
    cancelled = service.cancel("SHP-1")
    assert cancelled["status"] == "cancelled"
    assert cancelled["reservation_status"] == "released"
    # Der Bestand ist wieder frei.
    service.add_shipment(
        "SHP-2",
        customer="Kunde 2",
        priority=2,
        due_at=DUE,
        lines=[{"sku": "SKU-1", "quantity": 4}],
    )
    assert service.reserve("SHP-2")["status"] == "active"


def test_recover_expired_is_a_noop_in_this_version(tmp_path: Path) -> None:
    service = make_service(tmp_path)
    assert service.recover_expired() == {
        "leases_recovered": 0,
        "reservations_expired": 0,
    }
