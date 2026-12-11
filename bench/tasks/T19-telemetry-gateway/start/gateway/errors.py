"""Öffentliche Fehlerhierarchie des Telemetrie-Gateways.

Die Klassen sind Teil der Bibliotheks-API. Aufrufer sollen Protokollfehler
anhand des Typs behandeln können, nicht anhand von Fehlertexten.
"""


class ProtocolError(Exception):
    """Oberklasse für alle Fehler beim Lesen eines Telemetrie-Frames."""


class TruncatedFrame(ProtocolError):
    """Der Puffer endet mitten in einem Frame."""


class MalformedFrame(ProtocolError):
    """Der Frame ist vollständig, verletzt aber das Wire-Format."""


class ChecksumError(ProtocolError):
    """Prüfsumme bzw. CRC stimmt nicht mit den Nutzdaten überein."""


class UnsupportedVersion(ProtocolError):
    """Die Versionsnummer wird von diesem Decoder nicht unterstützt."""
