"""Dateien lesen und Zeichensätze sicher erkennen.

Die Partner liefern UTF-8 (mit oder ohne BOM) und historisch CP1252. UTF-8
gewinnt, wenn die Bytes gültig sind; andernfalls wird CP1252 verwendet.
"""

from __future__ import annotations

from pathlib import Path

from .errors import ParseError


def decode_edi(data: bytes, *, source_name: str = "") -> tuple[str, str]:
    if data.startswith(b"\xef\xbb\xbf"):
        try:
            return data.decode("utf-8-sig"), "utf-8-sig"
        except UnicodeDecodeError as exc:
            raise ParseError(
                f"Ungültiges UTF-8 trotz BOM in {source_name or 'Eingabe'}: {exc}",
                code="encoding",
            ) from exc
    try:
        return data.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        try:
            return data.decode("cp1252"), "cp1252"
        except UnicodeDecodeError as exc:
            raise ParseError(
                f"Weder UTF-8 noch CP1252 lesbar in {source_name or 'Eingabe'}: {exc}",
                code="encoding",
            ) from exc


def read_edi_file(path: str | Path) -> tuple[str, str]:
    source = Path(path)
    try:
        data = source.read_bytes()
    except OSError as exc:
        raise ParseError(f"Datei nicht lesbar: {source}: {exc}", code="io") from exc
    if not data.strip():
        raise ParseError(f"Datei ist leer: {source}", code="syntax")
    return decode_edi(data, source_name=str(source))
