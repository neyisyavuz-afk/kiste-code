"""CSV- und JSON-Reader.

Die Normalisierung von E-Mail, Telefon und Datum ist hier bewusst in beiden
Readern enthalten, damit jeder Reader für sich funktioniert.
"""

from __future__ import annotations

import csv
import json
from datetime import datetime
from pathlib import Path
from typing import Any

_REQUIRED_COLUMNS = ("email", "phone", "date")


def _normalize_email(value: Any, context: str) -> str:
    email = "" if value is None else str(value).strip().lower()
    if email.count("@") != 1:
        raise ValueError(f"{context}: ungültige E-Mail-Adresse: {value!r}")
    local, domain = email.split("@")
    if (
        not local
        or not domain
        or domain[0] not in "abcdefghijklmnopqrstuvwxyz0123456789"
        or "." not in domain
        or domain.startswith(".")
        or domain.endswith(".")
        or any(ch.isspace() for ch in email)
    ):
        raise ValueError(f"{context}: ungültige E-Mail-Adresse: {value!r}")
    return email


def _normalize_phone(value: Any, context: str) -> str:
    raw = "" if value is None else str(value).strip()
    cleaned = raw
    for separator in (" ", "-", "(", ")", ".", "/"):
        cleaned = cleaned.replace(separator, "")
    if cleaned.startswith("00"):
        cleaned = "+" + cleaned[2:]
    if cleaned.startswith("+"):
        digits = cleaned[1:]
        if not digits.isdigit():
            raise ValueError(f"{context}: ungültige Telefonnummer: {value!r}")
        canonical = "+" + digits
    else:
        if not cleaned.isdigit():
            raise ValueError(f"{context}: ungültige Telefonnummer: {value!r}")
        canonical = cleaned
    digit_count = len(canonical.lstrip("+"))
    if not 7 <= digit_count <= 15:
        raise ValueError(f"{context}: ungültige Telefonnummer: {value!r}")
    return canonical


def _normalize_date(value: Any, context: str) -> str:
    raw = "" if value is None else str(value).strip()
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%d.%m.%Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(raw, fmt).date().isoformat()
        except ValueError:
            continue
    raise ValueError(f"{context}: ungültiges Datum: {value!r}")


def _normalize_name(value: Any) -> str:
    if value is None:
        return ""
    return " ".join(str(value).split())


def read_csv(path: str | Path) -> list[dict[str, str]]:
    """Lies eine CSV-Datei und liefere normalisierte Datensätze."""

    records: list[dict[str, str]] = []
    with open(path, newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        if reader.fieldnames is None:
            return records
        mapping = {str(name).strip().lower(): name for name in reader.fieldnames}
        missing = [column for column in _REQUIRED_COLUMNS if column not in mapping]
        if missing:
            raise ValueError(f"CSV-Datei ohne Pflichtspalte(n): {', '.join(missing)}")

        for line_number, row in enumerate(reader, start=2):
            raw = {column: row.get(original) for column, original in mapping.items()}
            if all(value is None or str(value).strip() == "" for value in raw.values()):
                continue
            context = f"Zeile {line_number}"
            records.append(
                {
                    "email": _normalize_email(raw.get("email"), context),
                    "phone": _normalize_phone(raw.get("phone"), context),
                    "date": _normalize_date(raw.get("date"), context),
                    "name": _normalize_name(raw.get("name")),
                }
            )
    return records


def read_json(path: str | Path) -> list[dict[str, str]]:
    """Lies eine JSON-Liste und liefere normalisierte Datensätze."""

    with open(path, encoding="utf-8-sig") as handle:
        data = json.load(handle)
    if not isinstance(data, list):
        raise ValueError("JSON-Datei muss eine Liste von Datensätzen enthalten")

    records: list[dict[str, str]] = []
    for index, item in enumerate(data, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"Datensatz {index}: Objekt erwartet")
        context = f"Datensatz {index}"
        records.append(
            {
                "email": _normalize_email(item.get("email"), context),
                "phone": _normalize_phone(item.get("phone"), context),
                "date": _normalize_date(item.get("date"), context),
                "name": _normalize_name(item.get("name")),
            }
        )
    return records
