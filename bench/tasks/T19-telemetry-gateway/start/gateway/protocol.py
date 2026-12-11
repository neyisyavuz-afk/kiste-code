"""Framing und Prüfsummen des Nordlicht-Telemetrieprotokolls.

Unterstützt werden die im Feld befindlichen Versionen 1 und 2. Beide beginnen
mit der Magic ``NL``, unterscheiden sich aber in Kopflänge, Gerätekennung und
Prüfsummenverfahren. Die öffentliche Funktion :func:`decode_frame` liefert für
alle Versionen dieselbe Wörterbuchform.
"""

from __future__ import annotations

import struct
from typing import Any

from .errors import (
    ChecksumError,
    MalformedFrame,
    TruncatedFrame,
    UnsupportedVersion,
)
from .payloads import decode_v1_payload, decode_v2_payload, type_name

MAGIC = b"NL"
VERSION_V1 = 1
VERSION_V2 = 2
SUPPORTED_VERSIONS = (VERSION_V1, VERSION_V2)
MAX_PAYLOAD = 65_535

V1_HEADER_SIZE = 6  # magic, version, type, uint16 length
V1_TRAILER_SIZE = 1
V2_HEADER_SIZE = 7  # magic, version, type, flags, uint16 length
V2_TRAILER_SIZE = 2


def checksum_v1(data: bytes) -> int:
    """Additive 8-Bit-Prüfsumme über alle Bytes vor dem Prüfbyte."""

    return sum(data) & 0xFF


def crc16_ccitt(data: bytes) -> int:
    """CRC-16/CCITT-FALSE (Poly 0x1021, Initialwert 0xFFFF)."""

    crc = 0xFFFF
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            if crc & 0x8000:
                crc = ((crc << 1) ^ 0x1021) & 0xFFFF
            else:
                crc = (crc << 1) & 0xFFFF
    return crc


def _check_magic(data: bytes) -> None:
    if len(data) < len(MAGIC):
        raise TruncatedFrame("frame does not contain the full magic")
    if data[: len(MAGIC)] != MAGIC:
        raise MalformedFrame("frame magic is not NL")


def _parse_v1(data: bytes) -> tuple[dict[str, Any], int]:
    if len(data) < V1_HEADER_SIZE:
        raise TruncatedFrame("v1 header is incomplete")
    type_id = data[3]
    payload_length = struct.unpack_from(">H", data, 4)[0]
    if payload_length > MAX_PAYLOAD:
        raise MalformedFrame("v1 payload exceeds maximum size")
    total = V1_HEADER_SIZE + payload_length + V1_TRAILER_SIZE
    if len(data) < total:
        raise TruncatedFrame("v1 frame is incomplete")

    body = data[: V1_HEADER_SIZE + payload_length]
    expected = checksum_v1(body)
    actual = data[V1_HEADER_SIZE + payload_length]
    if actual != expected:
        raise ChecksumError(
            f"v1 checksum mismatch: expected 0x{expected:02x}, got 0x{actual:02x}"
        )

    payload = decode_v1_payload(type_id, data[V1_HEADER_SIZE : V1_HEADER_SIZE + payload_length])
    frame = {
        "version": VERSION_V1,
        "type": type_name(type_id),
        "flags": 0,
        "payload": payload,
        "header_length": V1_HEADER_SIZE,
        "payload_length": payload_length,
        "frame_length": total,
    }
    return frame, total


def _parse_v2(data: bytes) -> tuple[dict[str, Any], int]:
    if len(data) < V2_HEADER_SIZE:
        raise TruncatedFrame("v2 header is incomplete")
    type_id = data[3]
    flags = data[4]
    payload_length = struct.unpack_from(">H", data, 5)[0]
    if payload_length > MAX_PAYLOAD:
        raise MalformedFrame("v2 payload exceeds maximum size")
    total = V2_HEADER_SIZE + payload_length + V2_TRAILER_SIZE
    if len(data) < total:
        raise TruncatedFrame("v2 frame is incomplete")

    body = data[: V2_HEADER_SIZE + payload_length]
    expected = crc16_ccitt(body)
    actual = struct.unpack_from(">H", data, V2_HEADER_SIZE + payload_length)[0]
    if actual != expected:
        raise ChecksumError(
            f"v2 CRC mismatch: expected 0x{expected:04x}, got 0x{actual:04x}"
        )

    payload = decode_v2_payload(type_id, data[V2_HEADER_SIZE : V2_HEADER_SIZE + payload_length])
    frame = {
        "version": VERSION_V2,
        "type": type_name(type_id),
        "flags": flags,
        "payload": payload,
        "header_length": V2_HEADER_SIZE,
        "payload_length": payload_length,
        "frame_length": total,
    }
    return frame, total


def frame_size(data: bytes) -> int | None:
    """Ermittelt die Gesamtlänge eines Frames aus dem Kopf.

    ``None`` bedeutet, dass der Kopf noch unvollständig ist und weitere Bytes
    abgewartet werden müssen. Ist der Kopf vollständig, wird die erwartete
    Gesamtlänge zurückgegeben, auch wenn der Puffer noch kürzer ist.
    """

    if len(data) < 3:
        return None
    if data[:2] != MAGIC:
        raise MalformedFrame("frame magic is not NL")
    version = data[2]
    if version == VERSION_V1:
        if len(data) < V1_HEADER_SIZE:
            return None
        payload_length = struct.unpack_from(">H", data, 4)[0]
        if payload_length > MAX_PAYLOAD:
            raise MalformedFrame("v1 payload exceeds maximum size")
        return V1_HEADER_SIZE + payload_length + V1_TRAILER_SIZE
    if version == VERSION_V2:
        if len(data) < V2_HEADER_SIZE:
            return None
        payload_length = struct.unpack_from(">H", data, 5)[0]
        if payload_length > MAX_PAYLOAD:
            raise MalformedFrame("v2 payload exceeds maximum size")
        return V2_HEADER_SIZE + payload_length + V2_TRAILER_SIZE
    raise UnsupportedVersion(f"unsupported protocol version {version}")


def decode_frame(data: bytes) -> dict[str, Any]:
    """Dekodiert genau einen vollständigen Frame.

    :raises TruncatedFrame: wenn Bytes fehlen.
    :raises ChecksumError: wenn die Prüfsumme nicht stimmt.
    :raises MalformedFrame: wenn Magic, Länge, Nutzdaten oder Restbytes
        nicht zum Wire-Format passen.
    :raises UnsupportedVersion: wenn die Version nicht unterstützt wird.
    """

    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise TypeError("data must be bytes-like")
    raw = bytes(data)
    _check_magic(raw)
    if len(raw) < 3:
        raise TruncatedFrame("frame version is missing")
    version = raw[2]
    if version == VERSION_V1:
        frame, consumed = _parse_v1(raw)
    elif version == VERSION_V2:
        frame, consumed = _parse_v2(raw)
    else:
        raise UnsupportedVersion(f"unsupported protocol version {version}")
    if consumed != len(raw):
        raise MalformedFrame(f"{len(raw) - consumed} trailing byte(s) after frame")
    return frame
