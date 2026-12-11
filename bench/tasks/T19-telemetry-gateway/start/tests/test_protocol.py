"""Sichtbare Tests für die bestehenden Protokollversionen 1 und 2."""

from __future__ import annotations

import struct
from pathlib import Path

import pytest

from gateway.errors import ChecksumError, MalformedFrame, TruncatedFrame, UnsupportedVersion
from gateway.protocol import checksum_v1, crc16_ccitt, decode_frame

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


def read_fixture(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def test_decode_v1_position() -> None:
    frame = decode_frame(read_fixture("v1_position.bin"))
    assert frame["version"] == 1
    assert frame["type"] == "position"
    assert frame["flags"] == 0
    assert frame["payload"] == {
        "timestamp_ms": 1_730_000_000_000,
        "device_id": "NL-TR-07",
        "lat": pytest.approx(53.5511),
        "lon": pytest.approx(9.9937),
    }
    assert frame["frame_length"] == len(read_fixture("v1_position.bin"))


def test_decode_v2_position() -> None:
    frame = decode_frame(read_fixture("v2_position.bin"))
    assert frame["version"] == 2
    assert frame["type"] == "position"
    assert frame["payload"]["device_id"] == "NL-TRAILER-12"
    assert frame["payload"]["speed_kmh"] == pytest.approx(62.5)
    assert frame["payload"]["lat"] == pytest.approx(53.5511)


def test_decode_v2_door_flags() -> None:
    frame = decode_frame(read_fixture("v2_door.bin"))
    assert frame["type"] == "door"
    assert frame["flags"] == 0x01
    assert frame["payload"]["door_open"] is True


def test_v1_checksum_mismatch() -> None:
    with pytest.raises(ChecksumError):
        decode_frame(read_fixture("bad_v1_checksum.bin"))


def test_v2_crc_mismatch() -> None:
    with pytest.raises(ChecksumError):
        decode_frame(read_fixture("bad_v2_crc.bin"))


def test_truncated_frame() -> None:
    with pytest.raises(TruncatedFrame):
        decode_frame(read_fixture("truncated_v2.bin"))


def test_trailing_bytes_rejected() -> None:
    with pytest.raises(MalformedFrame):
        decode_frame(read_fixture("v1_position.bin") + b"x")


def test_bad_magic() -> None:
    with pytest.raises(MalformedFrame):
        decode_frame(b"XX\x01\x00\x00")


def test_unknown_version() -> None:
    with pytest.raises(UnsupportedVersion):
        decode_frame(b"NL\x09\x00\x00")


def test_checksum_and_crc_helpers() -> None:
    assert checksum_v1(b"\x01\x02\x03") == 6
    assert crc16_ccitt(b"123456789") == 0x29B1


def test_roundtrip_helpers_agree_with_decoder() -> None:
    payload = struct.pack(">I", 1_700_000_000) + b"NL-TR-01" + struct.pack(">h", 215)
    header = b"NL" + bytes([1, 0x02]) + struct.pack(">H", len(payload))
    body = header + payload
    frame = decode_frame(body + bytes([checksum_v1(body)]))
    assert frame["payload"]["temperature_c"] == pytest.approx(21.5)
