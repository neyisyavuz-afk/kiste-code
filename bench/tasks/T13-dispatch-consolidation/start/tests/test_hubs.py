from datetime import date, datetime

import pytest

from dispatch.hubs import CapacityError, HubDirectory, TourLoad
from dispatch.models import Hub, Route, Shipment


def make_route(**overrides):
    data = {
        "route_id": "R-1",
        "origin": "HAM",
        "destination": "BER",
        "depart_at": "05:30",
        "duration_min": 210,
        "capacity_kg": 1000,
        "capacity_m3": 10,
    }
    data.update(overrides)
    return Route.from_dict(data)


def make_shipment(weight=400, volume=2.0, shipment_id="SHP-1"):
    return Shipment.from_dict(
        {
            "id": shipment_id,
            "customer": "Test",
            "origin": "HAM",
            "destination": "BER",
            "weight_kg": weight,
            "volume_m3": volume,
            "ready_at": "2026-12-03T04:00",
            "due_at": "2026-12-03T17:00",
            "priority": 2,
        }
    )


def test_hub_cutoff_is_inclusive():
    directory = HubDirectory.from_iterable(
        [Hub.from_dict({"code": "BER", "name": "Berlin", "cutoff": "17:30"})]
    )
    assert directory.accepts_arrival("BER", datetime(2026, 12, 3, 17, 30))
    assert not directory.accepts_arrival("BER", datetime(2026, 12, 3, 17, 31))
    assert not directory.accepts_arrival("XXX", datetime(2026, 12, 3, 12, 0))
    assert directory.cutoff_at("BER", date(2026, 12, 3)).hour == 17


def test_tour_load_counts_weight_and_volume():
    load = TourLoad(make_route())
    load.add(make_shipment(400, 2.0))
    load.add(make_shipment(500, 3.5, "SHP-2"))
    assert load.weight_kg == 900
    assert load.volume_m3 == 5.5
    assert load.remaining_weight_kg == 100
    assert load.summary()["remaining_volume_m3"] == 4.5


def test_tour_load_rejects_overweight_and_wrong_lane():
    load = TourLoad(make_route())
    with pytest.raises(CapacityError):
        load.add(make_shipment(1001, 2.0))
    wrong = Shipment.from_dict(
        {
            "id": "SHP-X",
            "customer": "Test",
            "origin": "BRE",
            "destination": "BER",
            "weight_kg": 100,
            "volume_m3": 1,
            "ready_at": "2026-12-03T04:00",
            "due_at": "2026-12-03T17:00",
            "priority": 2,
        }
    )
    with pytest.raises(CapacityError):
        load.add(wrong)
