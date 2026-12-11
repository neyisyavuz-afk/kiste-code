"""Fehlerarten der EDI-Verarbeitung.

Die Fehler tragen strukturierte Zusatzinformationen, damit die CLI und die
Import-Pipeline sie in Diagnosen und Exit-Codes übersetzen können.
"""

from __future__ import annotations


class EdiError(Exception):
    """Basisfehler für alle fachlichen EDI-Probleme."""


class ParseError(EdiError):
    """Ein Interchange oder ein Datensatz ist syntaktisch nicht lesbar."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "syntax",
        segment: str | None = None,
        field: str | None = None,
        message_number: str | None = None,
        raw_record: str | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.segment = segment
        self.field = field
        self.message_number = message_number
        self.raw_record = raw_record

    def __str__(self) -> str:
        parts = [self.message]
        if self.segment:
            parts.append(f"Segment={self.segment}")
        if self.field:
            parts.append(f"Feld={self.field}")
        return " | ".join(parts)


class ValidationError(EdiError):
    """Ein syntaktisch lesbarer Datensatz verletzt die kanonischen Regeln."""

    def __init__(self, message: str, *, field: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.field = field

    def __str__(self) -> str:
        if self.field:
            return f"{self.message} | Feld={self.field}"
        return self.message


class NotFoundError(EdiError):
    """Ein angefordertes Objekt existiert nicht."""


class UnsupportedFormatError(EdiError):
    """Das Format ist bekannt, wird von dieser Version aber nicht unterstützt."""
