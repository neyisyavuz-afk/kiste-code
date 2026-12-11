"""Ingest-Pipeline und Zusammenfassung."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable

from .readers import read_csv, read_json


class IngestPipeline:
    """Sammelt normalisierte Datensätze aus mehreren Dateien."""

    def __init__(self) -> None:
        self._records: list[dict[str, str]] = []

    def ingest_file(self, path: str | Path) -> int:
        """Lies eine Datei anhand ihrer Endung und liefere die Anzahl neuer Sätze."""

        suffix = Path(path).suffix.lower()
        if suffix == ".csv":
            records = read_csv(path)
        elif suffix == ".json":
            records = read_json(path)
        else:
            raise ValueError(f"nicht unterstütztes Format: {suffix or '<ohne Endung>'}")
        self._records.extend(records)
        return len(records)

    def extend(self, records: Iterable[dict[str, str]]) -> None:
        self._records.extend(dict(record) for record in records)

    def records(self) -> list[dict[str, str]]:
        return [dict(record) for record in self._records]

    def summary(self) -> dict[str, Any]:
        domains: dict[str, int] = {}
        for record in self._records:
            domain = record["email"].split("@", 1)[1]
            domains[domain] = domains.get(domain, 0) + 1
        return {
            "count": len(self._records),
            "unique_emails": len({record["email"] for record in self._records}),
            "domains": dict(sorted(domains.items())),
        }
