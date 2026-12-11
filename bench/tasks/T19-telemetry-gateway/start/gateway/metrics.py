"""Zähler für den laufenden Gateway-Betrieb.

Die Zähler werden vom Stream-Decoder gepflegt und über die CLI sowie später
über einen Prometheus-Endpunkt exportiert. Sie sind bewusst als einfache
Werteklasse gehalten, damit sie ohne Sperren je Prozess instanziiert werden
können.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .errors import (
    ChecksumError,
    MalformedFrame,
    ProtocolError,
    TruncatedFrame,
    UnsupportedVersion,
)


@dataclass
class GatewayStats:
    """Aggregierte Betriebszähler eines Gateway-Prozesses."""

    bytes_in: int = 0
    frames_total: int = 0
    frames_by_version: dict[str, int] = field(default_factory=dict)
    checksum_errors: int = 0
    malformed_frames: int = 0
    truncated_frames: int = 0
    unsupported_versions: int = 0
    resyncs: int = 0

    def record_bytes(self, count: int) -> None:
        self.bytes_in += count

    def record_frame(self, frame: dict[str, Any]) -> None:
        self.frames_total += 1
        version = str(frame["version"])
        self.frames_by_version[version] = self.frames_by_version.get(version, 0) + 1

    def record_error(self, error: ProtocolError) -> None:
        if isinstance(error, ChecksumError):
            self.checksum_errors += 1
        elif isinstance(error, TruncatedFrame):
            self.truncated_frames += 1
        elif isinstance(error, UnsupportedVersion):
            self.unsupported_versions += 1
        elif isinstance(error, MalformedFrame):
            self.malformed_frames += 1

    def snapshot(self) -> dict[str, Any]:
        """Kopie der Zähler für CLI/JSON-Ausgabe."""

        return {
            "bytes_in": self.bytes_in,
            "frames_total": self.frames_total,
            "frames_by_version": dict(self.frames_by_version),
            "checksum_errors": self.checksum_errors,
            "malformed_frames": self.malformed_frames,
            "truncated_frames": self.truncated_frames,
            "unsupported_versions": self.unsupported_versions,
            "resyncs": self.resyncs,
        }
