"""Sichtbare Tests für Nutzdaten-Grenzen und Fehlerfälle der Versionen 1/2."""

from __future__ import annotations

import struct

import pytest

from gateway.errors import MalformedFrame, ProtocolError
from gateway.protocol import checksum_v1, crc16_ccitt, decode_frame


def v1_raw(type_id: int, payload: bytes) -> bytes:
    header = b"NL" + bytes([1, type_id]) + struct.pack(">H", len(payload))
    body = header + payload
    return body + bytes([checksum_v1(body)])


def v2_raw(type_id: int, payload: bytes, flags: int = 0) -> bytes:
    header = b"NL" + bytes([2, type_id, flags]) + struct.pack(">H", len(payload))
    body = header + payload
    return body + struct.pack(">H", crc16_ccitt(body))


def v1_common(device: bytes = b"NL-TR-01") -> bytes:
    return struct.pack(">I", 1_700_000_000) + device


def v2_common(device: bytes = b"NL-TRAILER-1") -> bytes:
    return struct.pack(">Q", 1_700_000_000_123) + bytes([len(device)]) + device


def test_v1_temperature_door_status() -> None:
    temperature = decode_frame(v1_raw(0x02, v1_common() + struct.pack(">h", -125)))
    assert temperature["payload"]["temperature_c"] == pytest.approx(-12.5)

    door = decode_frame(v1_raw(0x03, v1_common() + b"\x01"))
    assert door["payload"]["door_open"] is True

    status = decode_frame(v1_raw(0x10, v1_common() + struct.pack(">H", 11_900)))
    assert status["payload"]["battery_mv"] == 11_900


def test_v2_temperature_door_status() -> None:
    temperature = decode_frame(v2_raw(0x02, v2_common() + struct.pack(">h", 42)))
    assert temperature["payload"]["temperature_c"] == pytest.approx(4.2)

    door = decode_frame(v2_raw(0x03, v2_common() + b"\x00"))
    assert door["payload"]["door_open"] is False

    status = decode_frame(v2_raw(0x10, v2_common() + struct.pack(">H", 24_000)))
    assert status["payload"]["battery_mv"] == 24_000


@pytest.mark.parametrize("type_id", [0x01, 0x02, 0x03, 0x10])
def test_v1_short_payload_is_malformed(type_id: int) -> None:
    with pytest.raises(MalformedFrame):
        decode_frame(v1_raw(type_id, b"\x00\x01"))


def test_v1_trailing_payload_bytes_are_malformed() -> None:
    payload = v1_common() + struct.pack(">h", 100) + b"x"
    with pytest.raises(MalformedFrame):
        decode_frame(v1_raw(0x02, payload))


def test_v1_invalid_device_id() -> None:
    with pytest.raises(MalformedFrame):
        decode_frame(v1_raw(0x03, struct.pack(">I", 1) + b"\xff" * 8 + b"\x00"))


def test_v1_invalid_door_state() -> None:
    with pytest.raises(MalformedFrame):
        decode_frame(v1_raw(0x03, v1_common() + b"\x02"))


def test_v2_short_payload_is_malformed() -> None:
    with pytest.raises(MalformedFrame):
        decode_frame(v2_raw(0x01, b"\x00\x00"))


def test_v2_invalid_utf8_device_id() -> None:
    payload = struct.pack(">Q", 1) + b"\x02\xff\xfe" + b"\x00"
    with pytest.raises(MalformedFrame):
        decode_frame(v2_raw(0x03, payload))


def test_v2_invalid_door_state() -> None:
    with pytest.raises(MalformedFrame):
        decode_frame(v2_raw(0x03, v2_common() + b"\x03"))


def test_unknown_type_is_malformed() -> None:
    with pytest.raises(MalformedFrame):
        decode_frame(v1_raw(0x7F, v1_common() + b"\x00"))
    with pytest.raises(MalformedFrame):
        decode_frame(v2_raw(0x7F, v2_common() + b"\x00"))


def test_payload_uses_declared_length_not_trailer_position() -> None:
    # Ein v2-Frame mit zu kurzer Längenangabe darf die CRC nicht als Nutzdaten
    # interpretieren, sondern muss den Frame als malformed ablehnen.
    payload = v2_common() + b"\x00"
    raw = bytearray(v2_raw(0x03, payload))
    raw[5:7] = struct.pack(">H", len(payload) - 1)
    with pytest.raises(ProtocolError):
        decode_frame(bytes(raw))
