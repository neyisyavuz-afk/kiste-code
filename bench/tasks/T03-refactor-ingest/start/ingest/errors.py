"""Fehlertypen des Ingest-Pakets."""

from __future__ import annotations


class IngestError(Exception):
    """Basisklasse für erwartbare Import- und Normalisierungsfehler."""


class NormalizationError(IngestError, ValueError):
    """Ein Datensatz enthält ein ungültiges Feld."""


class UnsupportedFormatError(IngestError, ValueError):
    """Die Dateiendung wird nicht unterstützt."""
