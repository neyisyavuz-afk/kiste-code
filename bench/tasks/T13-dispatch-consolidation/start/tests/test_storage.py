from datetime import date

import pytest

from dispatch.models import Hub, Route, Shipment, ValidationError
from dispatch.storage import DispatchStore


@pytest.fixture
def store(tmp_path):
    store = DispatchStore(tmp_path / "dispatch.db")
    store.initialize()
    yield store
    store.close()


def shipment(shipment_id="SHP-1", status="ready"):
    return Shipment.from_dict(
        {
            "id": shipment_id,
            "customer": "Testkunde",
            "origin": "HAM",
            "destination": "BER",
            "weight_kg": 500,
            "volume_m3": 2.5,
            "ready_at": "2026-12-03T05:00",
            "due_at": "2026-12-03T16:00",
            "priority": 2,
            "status": status,
        }
    )


def test_store_creates_schema_and_roundtrips_master_data(store):
    store.add_hub(Hub.from_dict({"code": "HAM", "name": "Hamburg", "cutoff": "18:00"}))
    store.add_route(
        Route.from_dict(
            {
                "route_id": "R-1",
                "origin": "HAM",
                "destination": "BER",
                "depart_at": "05:30",
                "duration_min": 210,
                "capacity_kg": 1000,
                "capacity_m3": 10,
            }
        )
    )
    store.add_shipment(shipment())

    assert store.get_hub("HAM").name == "Hamburg"
    assert store.get_route("R-1").arrival_at(date(2026, 12, 3)).hour == 9
    assert store.get_shipment("SHP-1").due_at.day == 3
    assert store.counts() == {"hubs": 1, "routes": 1, "shipments": 1}
    assert store.schema_version() == 1


def test_list_shipments_filters_day_and_status(store):
    store.add_shipment(shipment("SHP-1"))
    store.add_shipment(shipment("SHP-2", status="announced"))
    assert [item.id for item in store.list_shipments(on_date="2026-12-03")] == [
        "SHP-1",
        "SHP-2",
    ]
    assert [item.id for item in store.list_shipments(status="ready")] == ["SHP-1"]
    assert store.list_shipments(on_date="2026-12-04") == []


def test_duplicate_keys_are_rejected(store):
    store.add_shipment(shipment())
    with pytest.raises(ValidationError):
        store.add_shipment(shipment())
    assert len(store.shipment_snapshot()) == 1


def test_bulk_add_is_atomic_on_duplicate(store):
    a = shipment("SHP-1")
    b = shipment("SHP-1")
    with pytest.raises(ValidationError):
        store.add_shipments([a, b])
    assert store.list_shipments() == []
