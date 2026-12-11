"""Encoder für v1/v2-Testframes.

Im Feld wird nur dekodiert. Für Prüfstände, Simulatoren und die Erzeugung der
Beispielfixtures braucht das Team aber einen Encoder, der garantiert dieselben
Bytes wie die Fahrzeugsoftware erzeugt. Die Funktionen validieren ihre
Eingaben und werfen bei ungültigen Wertebereichen ``ValueError``.
"""

from __future__ import annotations

import struct

from .payloads import (
    TYPE_DOOR,
    TYPE_POSITION,
    TYPE_STATUS,
    TYPE_TEMPERATURE,
)
from .protocol import (
    MAGIC,
    VERSION_V1,
    VERSION_V2,
    checksum_v1,
    crc16_ccitt,
)

_INT32_MIN = -(2**31)
_INT32_MAX = 2**31 - 1


def _device_v1(device_id: str) -> bytes:
    try:
        raw = device_id.encode("ascii")
    except UnicodeEncodeError as exc:
        raise ValueError("v1 device id must be ASCII") from exc
    if not raw or len(raw) > 8:
        raise ValueError("v1 device id must contain 1 to 8 ASCII bytes")
    return raw.ljust(8, b"\x00")


def _device_v2(device_id: str) -> bytes:
    raw = device_id.encode("utf-8")
    if not raw or len(raw) > 255:
        raise ValueError("v2 device id must contain 1 to 255 UTF-8 bytes")
    return bytes([len(raw)]) + raw


def _v1_frame(type_id: int, payload: bytes) -> bytes:
    header = MAGIC + bytes([VERSION_V1, type_id]) + struct.pack(">H", len(payload))
    body = header + payload
    return body + bytes([checksum_v1(body)])


def _v2_frame(type_id: int, payload: bytes, flags: int) -> bytes:
    if not 0 <= flags <= 0xFF:
        raise ValueError("flags must fit into one byte")
    header = MAGIC + bytes([VERSION_V2, type_id, flags]) + struct.pack(">H", len(payload))
    body = header + payload
    return body + struct.pack(">H", crc16_ccitt(body))


def _timestamp_v1(timestamp_ms: int) -> int:
    seconds = timestamp_ms // 1000
    if not 0 <= seconds <= 0xFFFFFFFF:
        raise ValueError("v1 timestamp is outside uint32 seconds")
    return seconds


def _timestamp_v2(timestamp_ms: int) -> int:
    if not 0 <= timestamp_ms <= 0xFFFFFFFFFFFFFFFF:
        raise ValueError("v2 timestamp is outside uint64 milliseconds")
    return timestamp_ms


def _scaled(value: float, factor: int, minimum: int, maximum: int, name: str) -> int:
    scaled = round(value * factor)
    if not minimum <= scaled <= maximum:
        raise ValueError(f"{name} is outside the encodable range")
    return scaled


def _signed_int32(value: float) -> int:
    return _scaled(value, 10_000_000, _INT32_MIN, _INT32_MAX, "coordinate")


def _latitude(value: float) -> int:
    if not -90 <= value <= 90:
        raise ValueError("latitude is outside -90..90")
    return _signed_int32(value)


def _longitude(value: float) -> int:
    if not -180 <= value <= 180:
        raise ValueError("longitude is outside -180..180")
    return _signed_int32(value)


def _temperature(value: float) -> int:
    return _scaled(value, 10, -(2**15), 2**15 - 1, "temperature")


def _speed(value: float) -> int:
    return _scaled(value, 10, 0, 0xFFFF, "speed")


def _battery(value: int) -> int:
    if not 0 <= value <= 0xFFFF:
        raise ValueError("battery_mv is outside uint16")
    return value


def _v1_position(timestamp_ms: int, device_id: str, lat: float, lon: float) -> bytes:
    payload = struct.pack(">I", _timestamp_v1(timestamp_ms))
    payload += _device_v1(device_id)
    payload += struct.pack(">ii", _latitude(lat), _longitude(lon))
    return payload


def _v2_position(
    timestamp_ms: int,
    device_id: str,
    lat: float,
    lon: float,
    speed_kmh: float,
) -> bytes:
    payload = struct.pack(">Q", _timestamp_v2(timestamp_ms))
    payload += _device_v2(device_id)
    payload += struct.pack(">iiH", _latitude(lat), _longitude(lon), _speed(speed_kmh))
    return payload


def encode_v1_position(timestamp_ms: int, device_id: str, lat: float, lon: float) -> bytes:
    return _v1_frame(TYPE_POSITION, _v1_position(timestamp_ms, device_id, lat, lon))


def encode_v1_temperature(timestamp_ms: int, device_id: str, temperature_c: float) -> bytes:
    payload = struct.pack(">I", _timestamp_v1(timestamp_ms))
    payload += _device_v1(device_id)
    payload += struct.pack(">h", _temperature(temperature_c))
    return _v1_frame(TYPE_TEMPERATURE, payload)


def encode_v1_door(timestamp_ms: int, device_id: str, door_open: bool) -> bytes:
    payload = struct.pack(">I", _timestamp_v1(timestamp_ms))
    payload += _device_v1(device_id) + bytes([1 if door_open else 0])
    return _v1_frame(TYPE_DOOR, payload)


def encode_v1_status(timestamp_ms: int, device_id: str, battery_mv: int) -> bytes:
    payload = struct.pack(">I", _timestamp_v1(timestamp_ms))
    payload += _device_v1(device_id) + struct.pack(">H", _battery(battery_mv))
    return _v1_frame(TYPE_STATUS, payload)


def encode_v2_position(
    timestamp_ms: int,
    device_id: str,
    lat: float,
    lon: float,
    speed_kmh: float,
    flags: int = 0,
) -> bytes:
    payload = _v2_position(timestamp_ms, device_id, lat, lon, speed_kmh)
    return _v2_frame(TYPE_POSITION, payload, flags)


def encode_v2_temperature(
    timestamp_ms: int,
    device_id: str,
    temperature_c: float,
    flags: int = 0,
) -> bytes:
    payload = struct.pack(">Q", _timestamp_v2(timestamp_ms))
    payload += _device_v2(device_id)
    payload += struct.pack(">h", _temperature(temperature_c))
    return _v2_frame(TYPE_TEMPERATURE, payload, flags)


def encode_v2_door(
    timestamp_ms: int,
    device_id: str,
    door_open: bool,
    flags: int = 0,
) -> bytes:
    payload = struct.pack(">Q", _timestamp_v2(timestamp_ms))
    payload += _device_v2(device_id) + bytes([1 if door_open else 0])
    return _v2_frame(TYPE_DOOR, payload, flags)


def encode_v2_status(
    timestamp_ms: int,
    device_id: str,
    battery_mv: int,
    flags: int = 0,
) -> bytes:
    payload = struct.pack(">Q", _timestamp_v2(timestamp_ms))
    payload += _device_v2(device_id) + struct.pack(">H", _battery(battery_mv))
    return _v2_frame(TYPE_STATUS, payload, flags)
