"""Erzeugt die binären Beispielfixtures im Verzeichnis fixtures/.

Aufruf aus dem Projektwurzelverzeichnis::

    python tools/make_fixtures.py
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from gateway.encode import (  # noqa: E402
    encode_v1_position,
    encode_v1_temperature,
    encode_v2_door,
    encode_v2_position,
)


def v1_position() -> bytes:
    return encode_v1_position(1_730_000_000_000, "NL-TR-07", 53.5511, 9.9937)


def v1_temperature() -> bytes:
    return encode_v1_temperature(1_730_000_100_000, "NL-TR-08", -3.5)


def v2_position() -> bytes:
    return encode_v2_position(1_730_000_000_123, "NL-TRAILER-12", 53.5511, 9.9937, 62.5)


def v2_door() -> bytes:
    return encode_v2_door(1_730_000_000_456, "NL-TRAILER-12", True, flags=0x01)


def main() -> None:
    fixtures = ROOT / "fixtures"
    fixtures.mkdir(exist_ok=True)
    files = {
        "v1_position.bin": v1_position(),
        "v1_temperature.bin": v1_temperature(),
        "v2_position.bin": v2_position(),
        "v2_door.bin": v2_door(),
        "mixed_v1_v2.bin": v1_position() + v2_position() + v1_temperature(),
    }
    bad_checksum = bytearray(v1_position())
    bad_checksum[-1] ^= 0x40
    files["bad_v1_checksum.bin"] = bytes(bad_checksum)

    bad_crc = bytearray(v2_position())
    bad_crc[-1] ^= 0x01
    files["bad_v2_crc.bin"] = bytes(bad_crc)

    files["truncated_v2.bin"] = v2_position()[:10]

    for name, data in files.items():
        (fixtures / name).write_bytes(data)
        print(f"{name}: {len(data)} bytes")


if __name__ == "__main__":
    main()
