"""Naive CSV reader for contact exports."""

from __future__ import annotations

import csv
import io
from pathlib import Path

from .model import Contact, FileSummary, MergeResult, ParseResult


class ContactsParseError(RuntimeError):
    """Raised when an import file cannot be read."""


def parse_file(path: str | Path) -> ParseResult:
    """Read *path* and return the parsed contacts."""

    source = str(path)
    try:
        with open(path, "r", encoding="utf-8-sig", newline="") as handle:
            return _parse(handle, source=source)
    except UnicodeDecodeError as exc:
        raise ContactsParseError(f"cannot decode {path}: {exc}") from exc
    except OSError as exc:
        raise ContactsParseError(f"cannot read {path}: {exc}") from exc


def parse_text(text: str, *, source: str = "<text>") -> ParseResult:
    """Parse CSV text that is already decoded."""

    if text.startswith("\ufeff"):
        text = text[1:]
    return _parse(io.StringIO(text, newline=""), source=source)


def parse_files(paths: list[str | Path]) -> MergeResult:
    """Read several files and concatenate their results."""

    merged = MergeResult()
    for raw_path in paths:
        result = parse_file(raw_path)
        merged.contacts.extend(result.contacts)
        merged.skipped.extend(result.skipped)
        merged.warnings.extend(result.warnings)
        merged.files.append(
            FileSummary(
                source=result.source,
                encoding=result.encoding,
                delimiter=result.delimiter,
                contacts=len(result.contacts),
                skipped=len(result.skipped),
                warnings=len(result.warnings),
            )
        )
    return merged


def _parse(handle: io.TextIOBase, *, source: str) -> ParseResult:
    reader = csv.DictReader(handle)
    contacts: list[Contact] = []

    for row in reader:
        name = (row.get("name") or "").strip()
        email = (row.get("email") or "").strip()
        phone = (row.get("phone") or "").strip()
        company = (row.get("company") or "").strip()

        contacts.append(
            Contact(
                name=name,
                email=email,
                phone=phone or None,
                company=company or None,
                line=reader.line_num,
                source=source,
            )
        )

    return ParseResult(
        contacts=contacts,
        skipped=[],
        warnings=[],
        encoding="utf-8",
        delimiter=",",
        source=source,
    )
