"""Parser für das bestehende NLE3-Format.

NLE3 ist ein zeilenorientiertes Pipe-Format. Ein Interchange enthält genau
eine Sendung. Die Struktur ist in ``docs/edi-mapping.md`` dokumentiert.
"""

from __future__ import annotations

from .errors import ParseError, UnsupportedFormatError, ValidationError
from .model import Address, ParsedMessage, ParseResult, Shipment
from .timeutil import iso_utc, normalize_iso_datetime, parse_compact_timestamp, parse_decimal, parse_int


def detect_format(text: str) -> str:
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("NLE3|"):
            return "3"
        if stripped.startswith("UNB+") or stripped.startswith("UNA"):
            return "4"
        raise ParseError(f"Unbekanntes Format, erste Zeile: {stripped[:80]!r}")
    raise ParseError("Leere EDI-Nachricht")


def parse_edi(text: str, *, source_name: str = "") -> ParseResult:
    version = detect_format(text)
    if version == "3":
        return parse_v3(text, source_name=source_name)
    raise UnsupportedFormatError(
        "Format v4 ist in dieser Version noch nicht freigeschaltet"
    )


def _split_line(line: str, *, line_number: int) -> list[str]:
    if "|" not in line:
        raise ParseError(
            f"Zeile {line_number}: Trennzeichen '|' fehlt",
            code="syntax",
        )
    return line.split("|")


def _require_length(
    parts: list[str], minimum: int, maximum: int, *, line_number: int, tag: str
) -> None:
    if not (minimum <= len(parts) <= maximum):
        raise ParseError(
            f"Zeile {line_number}: Segment {tag} hat {len(parts)} Felder, "
            f"erwartet {minimum} bis {maximum}",
            code="syntax",
            segment=tag,
        )


def parse_v3(text: str, *, source_name: str = "") -> ParseResult:
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    raw_lines = normalized.split("\n")
    lines = [(number, line) for number, line in enumerate(raw_lines, start=1) if line.strip()]
    if not lines:
        raise ParseError("Leere EDI-Nachricht")

    first_number, first_line = lines[0]
    first = _split_line(first_line.strip(), line_number=first_number)
    if first[:2] != ["NLE3", "UNB"]:
        raise ParseError(
            "Interchange beginnt nicht mit NLE3|UNB",
            code="syntax",
            segment="UNB",
        )
    _require_length(first, 6, 6, line_number=first_number, tag="UNB")
    sender, receiver, timestamp_raw, control_number = first[2:6]
    if not sender.strip() or not receiver.strip() or not control_number.strip():
        raise ParseError(
            "UNB enthält leeren Absender, Empfänger oder Kontrollnummer",
            code="syntax",
            segment="UNB",
        )
    occurred = iso_utc(parse_compact_timestamp(timestamp_raw, field="UNB.timestamp"))

    shipment_parts: list[str] | None = None
    adr_lines: list[tuple[int, list[str]]] = []
    end_seen = False
    shipment_line = 0
    raw_message_lines: list[str] = []

    for line_number, line in lines[1:]:
        parts = _split_line(line.strip(), line_number=line_number)
        _require_length(parts, 2, 12, line_number=line_number, tag=parts[1] if len(parts) > 1 else "?")
        if parts[:2] == ["NLE3", "SHP"]:
            if shipment_parts is not None:
                raise ParseError(
                    "NLE3-Interchange enthält mehr als eine Sendung",
                    code="syntax",
                    segment="SHP",
                )
            shipment_parts = parts
            shipment_line = line_number
            raw_message_lines.append(line.strip())
        elif parts[:2] == ["NLE3", "ADR"]:
            _require_length(parts, 4, 6, line_number=line_number, tag="ADR")
            adr_lines.append((line_number, parts))
            raw_message_lines.append(line.strip())
        elif parts[:2] == ["NLE3", "END"]:
            _require_length(parts, 3, 3, line_number=line_number, tag="END")
            if parts[2].strip() != control_number:
                raise ParseError(
                    "END-Kontrollnummer stimmt nicht mit UNB überein",
                    code="syntax",
                    segment="END",
                )
            end_seen = True
            break
        else:
            raise ParseError(
                f"Unbekanntes Segment {parts[1] if len(parts) > 1 else parts!r}",
                code="syntax",
                segment=parts[1] if len(parts) > 1 else None,
            )

    if not end_seen:
        raise ParseError("END-Segment fehlt", code="syntax", segment="END")
    if shipment_parts is None:
        raise ParseError("SHP-Segment fehlt", code="syntax", segment="SHP")

    _require_length(shipment_parts, 11, 12, line_number=shipment_line, tag="SHP")
    (
        shipment_id,
        customer,
        origin,
        destination,
        weight_raw,
        volume_raw,
        ready_raw,
        due_raw,
    ) = shipment_parts[2:10]
    priority_raw = shipment_parts[10] if len(shipment_parts) > 10 else "2"
    status = shipment_parts[11] if len(shipment_parts) > 11 and shipment_parts[11] else "new"

    addresses: list[Address] = []
    for address_line, parts in adr_lines:
        _require_length(parts, 4, 6, line_number=address_line, tag="ADR")
        role = parts[2].strip().upper()
        if role not in {"O", "D"}:
            raise ParseError(
                f"Unbekannte ADR-Rolle {role!r}",
                code="syntax",
                segment="ADR",
            )
        city = parts[3].strip()
        street = parts[4].strip() if len(parts) > 4 else ""
        country = parts[5].strip() if len(parts) > 5 else ""
        if not city:
            raise ParseError("ADR ohne Ort", code="syntax", segment="ADR")
        addresses.append(Address(role=role, city=city, street=street, country=country))

    try:
        shipment = Shipment(
            shipment_id=shipment_id.strip(),
            customer=customer.strip(),
            origin=origin.strip(),
            destination=destination.strip(),
            weight_kg=parse_decimal(weight_raw, field="SHP.weight_kg"),
            volume_m3=parse_decimal(volume_raw, field="SHP.volume_m3"),
            ready_at=normalize_iso_datetime(ready_raw, field="SHP.ready_at"),
            due_at=normalize_iso_datetime(due_raw, field="SHP.due_at"),
            priority=parse_int(priority_raw, field="SHP.priority"),
            status=status.strip(),
            references={},
            addresses=tuple(addresses),
        )
    except ValidationError as exc:
        raise ParseError(
            f"Sendung {shipment_id!r} ist ungültig: {exc}",
            code="validation",
            segment="SHP",
            raw_record="\n".join(raw_message_lines),
        ) from exc

    try:
        shipment.validate()
    except ValidationError as exc:
        raise ParseError(
            f"Sendung {shipment_id!r} ist ungültig: {exc}",
            code="validation",
            segment="SHP",
            raw_record="\n".join(raw_message_lines),
        ) from exc

    return ParseResult(
        format_version="3",
        sender=sender.strip(),
        receiver=receiver.strip(),
        control_number=control_number.strip(),
        occurred_at=occurred,
        messages=(
            ParsedMessage(
                message_number="1",
                shipment=shipment,
                raw="\n".join(raw_message_lines),
                segment_count=len(raw_message_lines) + 2,
            ),
        ),
        source_name=source_name,
    )
