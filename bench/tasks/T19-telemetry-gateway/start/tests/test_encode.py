"""Sichtbare Tests für den v1/v2-Encoder."""

from __future__ import annotations

import pytest

from gateway.encode import (
    encode_v1_door,
    encode_v1_position,
    encode_v1_status,
    encode_v1_temperature,
    encode_v2_door,
    encode_v2_position,
    encode_v2_status,
    encode_v2_temperature,
)
from gateway.protocol import decode_frame


def test_v1_position_roundtrip() -> None:
    raw = encode_v1_position(1_700_000_000_000, "NL-TR-1", 53.5511, 9.9937)
    frame = decode_frame(raw)
    assert frame["payload"]["device_id"] == "NL-TR-1"
    assert frame["payload"]["lat"] == pytest.approx(53.5511)
    assert frame["payload"]["lon"] == pytest.approx(9.9937)


def test_v1_temperature_and_status() -> None:
    temperature = decode_frame(encode_v1_temperature(1_700_000_000_000, "NL-TR-1", -12.5))
    assert temperature["payload"]["temperature_c"] == pytest.approx(-12.5)

    status = decode_frame(encode_v1_status(1_700_000_000_000, "NL-TR-1", 12_100))
    assert status["payload"]["battery_mv"] == 12_100


def test_v1_alarm_types_roundtrip() -> None:
    door = decode_frame(encode_v1_door(1_700_000_000_000, "NL-TR-1", True))
    assert door["type"] == "door"
    assert door["payload"]["door_open"] is True


def test_v2_position_roundtrip_with_flags() -> None:
    raw = encode_v2_position(1_700_000_000_123, "NL-TRAILER-12", 48.1372, 11.5756, 88.4, flags=0x02)
    frame = decode_frame(raw)
    assert frame["flags"] == 0x02
    assert frame["payload"]["speed_kmh"] == pytest.approx(88.4)
    assert frame["payload"]["device_id"] == "NL-TRAILER-12"


def test_v2_temperature_status_door() -> None:
    temperature = decode_frame(encode_v2_temperature(1, "NL-TRAILER-12", 4.2))
    assert temperature["payload"]["temperature_c"] == pytest.approx(4.2)

    status = decode_frame(encode_v2_status(1, "NL-TRAILER-12", 24_000))
    assert status["payload"]["battery_mv"] == 24_000

    door = decode_frame(encode_v2_door(1, "NL-TRAILER-12", False))
    assert door["payload"]["door_open"] is False


def test_v1_device_id_validation() -> None:
    with pytest.raises(ValueError):
        encode_v1_position(1_700_000_000_000, "TOO-LONG-ID", 1.0, 2.0)
    with pytest.raises(ValueError):
        encode_v1_position(1_700_000_000_000, "NÖ", 1.0, 2.0)


def test_v2_device_id_validation() -> None:
    with pytest.raises(ValueError):
        encode_v2_position(1, "", 1.0, 2.0, 3.0)
    with pytest.raises(ValueError):
        encode_v2_position(1, "X" * 256, 1.0, 2.0, 3.0)


def test_coordinate_and_speed_ranges() -> None:
    with pytest.raises(ValueError):
        encode_v2_position(1, "NL-1", 91.0, 2.0, 3.0)
    with pytest.raises(ValueError):
        encode_v2_position(1, "NL-1", 1.0, 2.0, -0.1)
    with pytest.raises(ValueError):
        encode_v2_status(1, "NL-1", 70_000)
