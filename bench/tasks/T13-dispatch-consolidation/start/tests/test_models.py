from datetime import date, time

import pytest

from dispatch.models import Hub, Route, Shipment, ValidationError
from dispatch.timeutil import TimeFormatError, parse_date


def test_hub_normalises_code_and_cutoff():
    hub = Hub.from_dict({"code": "ham", "name": "Hamburg", "cutoff": "18:00"})
    assert hub.code == "HAM"
    assert hub.cutoff == time(18, 0)
    assert hub.cutoff_at(date(2026, 12, 3)).hour == 18


def test_route_computes_arrival_across_midnight():
    route = Route.from_dict(
        {
            "route_id": "R-1",
            "origin": "HAM",
            "destination": "BER",
            "depart_at": "23:30",
            "duration_min": 90,
            "capacity_kg": 1000,
            "capacity_m3": 10,
        }
    )
    assert route.departure_at(date(2026, 12, 3)).hour == 23
    arrival = route.arrival_at(date(2026, 12, 3))
    assert arrival.day == 4
    assert arrival.hour == 1


def test_shipment_roundtrip_preserves_fields():
    shipment = Shipment.from_dict(
        {
            "id": "SHP-1",
            "customer": "Möbel Nord",
            "origin": "ham",
            "destination": "ber",
            "weight_kg": 1200,
            "volume_m3": 3.5,
            "ready_at": "2026-12-03T05:00",
            "due_at": "2026-12-03T16:00",
            "priority": "express",
            "status": "ready",
        }
    )
    assert shipment.origin == "HAM"
    assert shipment.priority == 1
    assert Shipment.from_dict(shipment.to_dict()) == shipment


def test_shipment_rejects_impossible_deadline():
    with pytest.raises(ValidationError):
        Shipment.from_dict(
            {
                "id": "SHP-2",
                "customer": "Test",
                "origin": "HAM",
                "destination": "BER",
                "weight_kg": 10,
                "volume_m3": 1,
                "ready_at": "2026-12-03T10:00",
                "due_at": "2026-12-03T09:00",
                "priority": 2,
            }
        )


@pytest.mark.parametrize("field,value", [("weight_kg", 0), ("volume_m3", -1), ("priority", 4)])
def test_shipment_rejects_invalid_numbers(field, value):
    payload = {
        "id": "SHP-3",
        "customer": "Test",
        "origin": "HAM",
        "destination": "BER",
        "weight_kg": 10,
        "volume_m3": 1,
        "ready_at": "2026-12-03T05:00",
        "due_at": "2026-12-03T16:00",
        "priority": 2,
    }
    payload[field] = value
    with pytest.raises(ValidationError):
        Shipment.from_dict(payload)


def test_parse_date_is_strict():
    assert parse_date("2026-12-03") == date(2026, 12, 3)
    with pytest.raises(TimeFormatError):
        parse_date("03.12.2026")
    with pytest.raises(TimeFormatError):
        parse_date("2026-12-3")
