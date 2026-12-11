"""Import-Pipeline: Datei lesen, parsen, kanonisieren und speichern."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .encoding import read_edi_file
from .errors import NotFoundError
from .model import ParseResult, shipment_created_event
from .parser import parse_edi
from .store import EdiStore


def normalize_partner(value: str) -> str:
    candidate = value.strip().lower()
    candidate = re.sub(r"\s+", "-", candidate)
    candidate = re.sub(r"[^a-z0-9_-]", "", candidate)
    if not candidate:
        raise ValueError("Partnerkennung ist leer")
    return candidate


@dataclass
class ImportResult:
    import_id: int | None
    status: str
    partner: str
    control_number: str
    messages_imported: int = 0
    messages_duplicate: int = 0
    messages_quarantined: int = 0
    events_created: int = 0
    quarantine_ids: list[int] = field(default_factory=list)
    resolved: int = 0
    still_open: int = 0
    format_version: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "import_id": self.import_id,
            "status": self.status,
            "partner": self.partner,
            "control_number": self.control_number,
            "messages_imported": self.messages_imported,
            "messages_duplicate": self.messages_duplicate,
            "messages_quarantined": self.messages_quarantined,
            "events_created": self.events_created,
            "quarantine_ids": list(self.quarantine_ids),
            "resolved": self.resolved,
            "still_open": self.still_open,
            "format_version": self.format_version,
        }

    @property
    def exit_code(self) -> int:
        if self.status == "partial" or self.still_open:
            return 1
        return 0


class EdiImporter:
    def __init__(self, store: EdiStore) -> None:
        self.store = store

    def import_file(
        self, path: str | Path, *, partner: str | None = None
    ) -> ImportResult:
        text, _encoding = read_edi_file(path)
        parsed = parse_edi(text, source_name=str(path))
        resolved_partner = normalize_partner(partner or parsed.sender)
        existing = self.store.find_import(resolved_partner, parsed.control_number)
        if existing is not None:
            return ImportResult(
                import_id=int(existing["id"]),
                status="duplicate",
                partner=resolved_partner,
                control_number=parsed.control_number,
                format_version=str(existing["format_version"]),
            )

        import_id = self.store.create_import(
            partner=resolved_partner,
            control_number=parsed.control_number,
            format_version=parsed.format_version,
            status="imported",
            source_file=str(path),
            sender=parsed.sender,
            receiver=parsed.receiver,
            message_count=len(parsed.messages),
        )
        imported = 0
        for message in parsed.messages:
            event = shipment_created_event(
                message.shipment,
                partner=resolved_partner,
                control_number=parsed.control_number,
                message_number=message.message_number,
                source_format=parsed.format_version,
                occurred_at=parsed.occurred_at,
                source_file=str(path),
            )
            event_id = self.store.add_event(
                import_id=import_id,
                partner=resolved_partner,
                control_number=parsed.control_number,
                message_number=message.message_number,
                event_type=event.event_type,
                shipment_id=event.shipment_id,
                occurred_at=event.occurred_at,
                payload=event.payload,
            )
            self.store.record_message(
                import_id=import_id,
                message_number=message.message_number,
                shipment_id=message.shipment.shipment_id,
                status="imported",
                event_id=event_id,
            )
            imported += 1
        self.store.update_import(import_id, imported_count=imported)
        return ImportResult(
            import_id=import_id,
            status="imported",
            partner=resolved_partner,
            control_number=parsed.control_number,
            messages_imported=imported,
            events_created=imported,
            format_version=parsed.format_version,
        )

    def reprocess_file(
        self, path: str | Path, *, partner: str | None = None
    ) -> ImportResult:
        """Reprocess a corrected interchange.

        In this version only complete v3 interchanges exist, so a corrected file
        is simply imported again. The v4 onboarding extends this with open
        quarantine resolution.
        """
        result = self.import_file(path, partner=partner)
        if result.status == "duplicate":
            existing = self.store.find_import(result.partner, result.control_number)
            if existing is None:
                raise NotFoundError("Import nicht gefunden")
            open_items = self.store.open_quarantines_for_control(
                result.partner, result.control_number
            )
            result.still_open = len(open_items)
            result.status = "partial" if open_items else "imported"
        return result
