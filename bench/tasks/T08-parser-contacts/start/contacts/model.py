"""Data types returned by the contacts importer."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Contact:
    """A normalized contact from an import file."""

    name: str
    email: str
    phone: str | None
    company: str | None
    line: int
    source: str = ""


@dataclass
class RowIssue:
    """A row that was skipped or accepted with a warning."""

    line: int
    reason: str
    raw: str
    source: str = ""


@dataclass
class ParseResult:
    """Result of parsing one contact file."""

    contacts: list[Contact] = field(default_factory=list)
    skipped: list[RowIssue] = field(default_factory=list)
    warnings: list[RowIssue] = field(default_factory=list)
    encoding: str = "utf-8"
    delimiter: str = ","
    source: str = ""


@dataclass
class FileSummary:
    """Per-file counters inside a merged import."""

    source: str
    encoding: str
    delimiter: str
    contacts: int
    skipped: int
    warnings: int


@dataclass
class MergeResult:
    """Combined result for several import files."""

    contacts: list[Contact] = field(default_factory=list)
    skipped: list[RowIssue] = field(default_factory=list)
    warnings: list[RowIssue] = field(default_factory=list)
    files: list[FileSummary] = field(default_factory=list)
