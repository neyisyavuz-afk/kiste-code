"""Nordlicht Telemetrie-Gateway.

Dekodiert Fahrzeug- und Trailer-Telemetrie der Protokollversionen 1 und 2.
"""

from .errors import (
    ChecksumError,
    MalformedFrame,
    ProtocolError,
    TruncatedFrame,
    UnsupportedVersion,
)
from .metrics import GatewayStats
from .protocol import MAGIC, SUPPORTED_VERSIONS, decode_frame
from .stream import FrameDecoder

__all__ = [
    "ChecksumError",
    "FrameDecoder",
    "GatewayStats",
    "MAGIC",
    "MalformedFrame",
    "ProtocolError",
    "SUPPORTED_VERSIONS",
    "TruncatedFrame",
    "UnsupportedVersion",
    "decode_frame",
]
