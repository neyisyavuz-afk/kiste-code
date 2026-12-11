"""Decodierung der versionsabhängigen Telemetrie-Nutzdaten.

Ein Frame trägt in seinem Header Version und Nachrichtentyp. Die eigentliche
Nutzdatenstruktur unterscheidet sich zwischen den Protokollversionen; dieses
Modul kapselt diese Unterschiede und liefert ein einheitliches Wörterbuch.
"""

from __future__ import annotations

import struct
from typing import Any

from .errors import MalformedFrame

TYPE_POSITION = 0x01
TYPE_TEMPERATURE = 0x02
TYPE_DOOR = 0x03
TYPE_STATUS = 0x10

TYPE_NAMES = {
    TYPE_POSITION: "position",
    TYPE_TEMPERATURE: "temperature",
    TYPE_DOOR: "door",
    TYPE_STATUS: "status",
}

TYPE_IDS_BY_NAME = {name: type_id for type_id, name in TYPE_NAMES.items()}


def type_name(type_id: int) -> str:
    try:
        return TYPE_NAMES[type_id]
    except KeyError as exc:
        raise MalformedFrame(f"unknown message type 0x{type_id:02x}") from exc


def _need(data: bytes, count: int, what: str) -> None:
    if len(data) < count:
        raise MalformedFrame(f"payload too short for {what}")


def _device_id_ascii(raw: bytes) -> str:
    device = raw.rstrip(b"\x00")
    try:
        value = device.decode("ascii")
    except UnicodeDecodeError as exc:
        raise MalformedFrame("v1 device id is not ASCII") from exc
    if not value:
        raise MalformedFrame("empty device id")
    return value


def _device_id_utf8(data: bytes, offset: int) -> tuple[str, int]:
    _need(data, offset + 1, "device id length")
    length = data[offset]
    offset += 1
    if length == 0:
        raise MalformedFrame("empty device id")
    _need(data, offset + length, "device id")
    try:
        value = data[offset : offset + length].decode("utf-8")
    except UnicodeDecodeError as exc:
        raise MalformedFrame("device id is not valid UTF-8") from exc
    return value, offset + length


def _require_consumed(data: bytes, offset: int, what: str) -> None:
    if offset != len(data):
        raise MalformedFrame(f"unexpected trailing bytes in {what} payload")


def decode_v1_payload(type_id: int, data: bytes) -> dict[str, Any]:
    """Dekodiert Nutzdaten eines v1-Frames.

    v1 verwendet einen 32-Bit-Sekunden-Zeitstempel und eine feste, mit NUL
    aufgefüllte achtstellige Gerätekennung.
    """

    _need(data, 12, "v1 common header")
    timestamp_ms = struct.unpack_from(">I", data, 0)[0] * 1000
    device_id = _device_id_ascii(data[4:12])
    offset = 12
    payload: dict[str, Any] = {
        "timestamp_ms": timestamp_ms,
        "device_id": device_id,
    }

    if type_id == TYPE_POSITION:
        _need(data, offset + 8, "v1 position")
        lat_raw, lon_raw = struct.unpack_from(">ii", data, offset)
        payload["lat"] = lat_raw / 10_000_000
        payload["lon"] = lon_raw / 10_000_000
        offset += 8
    elif type_id == TYPE_TEMPERATURE:
        _need(data, offset + 2, "v1 temperature")
        payload["temperature_c"] = struct.unpack_from(">h", data, offset)[0] / 10
        offset += 2
    elif type_id == TYPE_DOOR:
        _need(data, offset + 1, "v1 door")
        state = data[offset]
        if state not in (0, 1):
            raise MalformedFrame("door state must be 0 or 1")
        payload["door_open"] = bool(state)
        offset += 1
    elif type_id == TYPE_STATUS:
        _need(data, offset + 2, "v1 status")
        payload["battery_mv"] = struct.unpack_from(">H", data, offset)[0]
        offset += 2
    else:
        type_name(type_id)

    _require_consumed(data, offset, "v1")
    return payload


def decode_v2_payload(type_id: int, data: bytes) -> dict[str, Any]:
    """Dekodiert Nutzdaten eines v2-Frames.

    v2 nutzt Millisekunden, eine längenvariable UTF-8-Gerätekennung und für
    Positionsmeldungen zusätzlich die Geschwindigkeit.
    """

    _need(data, 8, "v2 timestamp")
    timestamp_ms = struct.unpack_from(">Q", data, 0)[0]
    device_id, offset = _device_id_utf8(data, 8)
    payload: dict[str, Any] = {
        "timestamp_ms": timestamp_ms,
        "device_id": device_id,
    }

    if type_id == TYPE_POSITION:
        _need(data, offset + 10, "v2 position")
        lat_raw, lon_raw, speed_raw = struct.unpack_from(">iiH", data, offset)
        payload["lat"] = lat_raw / 10_000_000
        payload["lon"] = lon_raw / 10_000_000
        payload["speed_kmh"] = speed_raw / 10
        offset += 10
    elif type_id == TYPE_TEMPERATURE:
        _need(data, offset + 2, "v2 temperature")
        payload["temperature_c"] = struct.unpack_from(">h", data, offset)[0] / 10
        offset += 2
    elif type_id == TYPE_DOOR:
        _need(data, offset + 1, "v2 door")
        state = data[offset]
        if state not in (0, 1):
            raise MalformedFrame("door state must be 0 or 1")
        payload["door_open"] = bool(state)
        offset += 1
    elif type_id == TYPE_STATUS:
        _need(data, offset + 2, "v2 status")
        payload["battery_mv"] = struct.unpack_from(">H", data, offset)[0]
        offset += 2
    else:
        type_name(type_id)

    _require_consumed(data, offset, "v2")
    return payload
