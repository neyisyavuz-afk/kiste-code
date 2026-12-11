import pytest

from dispatch.legacy import legacy_group_for, legacy_plan, legacy_problems
from dispatch.models import Hub, Route, Shipment
from dispatch.storage import DispatchStore


@pytest.fixture
def store(tmp_path):
    store = DispatchStore(tmp_path / "dispatch.db")
    store.initialize()
    store.add_hubs(
        [
            Hub.from_dict({"code": "HAM", "name": "Hamburg", "cutoff": "18:00"}),
            Hub.from_dict({"code": "BER", "name": "Berlin", "cutoff": "17:30"}),
            Hub.from_dict({"code": "LEJ", "name": "Leipzig", "cutoff": "17:00"}),
        ]
    )
    store.add_route(
        Route.from_dict(
            {
                "route_id": "R-HAM-BER-1",
                "origin": "HAM",
                "destination": "BER",
                "depart_at": "05:30",
                "duration_min": 210,
                "capacity_kg": 1000,
                "capacity_m3": 10,
            }
        )
    )
    yield store
    store.close()


def make_shipment(shipment_id, destination="BER", weight=400, status="ready", priority=2):
    return Shipment.from_dict(
        {
            "id": shipment_id,
            "customer": "Test",
            "origin": "HAM",
            "destination": destination,
            "weight_kg": weight,
            "volume_m3": 2.0,
            "ready_at": "2026-12-03T04:00",
            "due_at": "2026-12-03T17:00",
            "priority": priority,
            "status": status,
        }
    )


def test_legacy_plan_groups_by_destination_in_priority_order(store):
    store.add_shipments(
        [
            make_shipment("SHP-B", priority=1),
            make_shipment("SHP-A", priority=2),
        ]
    )
    plan = legacy_plan(store, "2026-12-03")
    assert plan["date"] == "2026-12-03"
    assert len(plan["groups"]) == 1
    assert plan["groups"][0]["shipment_ids"] == ["SHP-B", "SHP-A"]
    assert plan["groups"][0]["weight_kg"] == 800
    assert legacy_group_for(plan, "ber")["route_id"] == "R-HAM-BER-1"


def test_legacy_plan_skips_other_day_announced_and_unknown_lane(store):
    store.add_shipments(
        [
            make_shipment("SHP-OK"),
            make_shipment("SHP-ANNOUNCED", status="announced"),
            make_shipment("SHP-NO-LANE", destination="LEJ"),
        ]
    )
    plan = legacy_plan(store, "2026-12-03")
    assert [group["shipment_ids"] for group in plan["groups"]] == [["SHP-OK"]]
    assert plan["skipped"] == [{"shipment_id": "SHP-NO-LANE", "reason": "no_route"}]
    assert legacy_problems(plan) == []


def test_legacy_plan_does_not_check_capacity(store):
    store.add_shipments([make_shipment("SHP-1", weight=900), make_shipment("SHP-2", weight=900)])
    plan = legacy_plan(store, "2026-12-03")
    assert plan["groups"][0]["weight_kg"] == 1800
