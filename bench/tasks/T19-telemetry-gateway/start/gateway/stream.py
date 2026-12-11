"""Inkrementeller Stream-Decoder für Telemetrieframes.

Der Decoder arbeitet auf beliebigen TCP-/Serial-Fragmenten. Er puffert
unvollständige Frames, überspringt Störbytes und kann nach beschädigten Frames
wieder auf die Magic-Synchronisation aufsetzen.
"""

from __future__ import annotations

from .errors import ProtocolError, TruncatedFrame
from .metrics import GatewayStats
from .protocol import MAGIC, decode_frame, frame_size


class FrameDecoder:
    """Zustandsbehafteter Decoder für einen kontinuierlichen Byte-Strom."""

    def __init__(self) -> None:
        self._buffer = bytearray()
        self.stats = GatewayStats()
        self.errors: list[ProtocolError] = []

    @property
    def pending_bytes(self) -> int:
        return len(self._buffer)

    def feed(self, data: bytes) -> list[dict]:
        """Verarbeitet neue Bytes und liefert alle soeben vollständigen Frames.

        Beschädigte Frames führen nicht zu einer Ausnahme: Der Decoder merkt
        den Fehler vor, verwirft ein Byte und sucht die nächste Magic. Nur
        wirklich unvollständige Frames bleiben im Puffer.
        """

        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise TypeError("data must be bytes-like")
        raw = bytes(data)
        self.stats.record_bytes(len(raw))
        self._buffer.extend(raw)
        frames: list[dict] = []

        while self._buffer:
            index = self._buffer.find(MAGIC)
            if index < 0:
                # Ein abschließendes "N" kann der Anfang der nächsten Magic sein.
                if self._buffer.endswith(MAGIC[:1]):
                    del self._buffer[:-1]
                else:
                    self._buffer.clear()
                break
            if index > 0:
                del self._buffer[:index]
                self.stats.resyncs += 1

            try:
                total = frame_size(self._buffer)
            except ProtocolError as error:
                self._drop_error(error)
                continue
            if total is None or len(self._buffer) < total:
                break
            try:
                frame = decode_frame(bytes(self._buffer[:total]))
            except ProtocolError as error:
                self._drop_error(error)
                continue
            frames.append(frame)
            self.stats.record_frame(frame)
            del self._buffer[:total]

        return frames

    def _drop_error(self, error: ProtocolError) -> None:
        self.errors.append(error)
        self.stats.record_error(error)
        self.stats.resyncs += 1
        if self._buffer:
            del self._buffer[0]

    def finish(self) -> None:
        """Schließt den Stream ab.

        Verbleiben unvollständige Bytes, wird ein :class:`TruncatedFrame`
        gemeldet. Der Puffer wird dabei geleert, damit der Decoder für einen
        neuen Stream wiederverwendet werden kann.
        """

        if not self._buffer:
            return
        error = TruncatedFrame("stream ended in the middle of a frame")
        self.stats.record_error(error)
        self.errors.append(error)
        self._buffer.clear()
        raise error
