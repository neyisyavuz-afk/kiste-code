from __future__ import annotations

from pathlib import Path

from edix import EdiImporter, EdiStore

ROOT = Path(__file__).resolve().parents[1]


def test_cp1252_customer_name_is_read(tmp_path: Path) -> None:
    text = (
        "NLE3|UNB|HANSA|NORDLICHT|20260115083000|CTRL-CP1\n"
        "NLE3|SHP|SHP-CP1|Müller GmbH|Hamburg|Köln|12.5|0.4|"
        "2026-01-16T07:00:00+01:00|2026-01-17T17:00:00+01:00|2|new\n"
        "NLE3|END|CTRL-CP1\n"
    )
    edi_path = tmp_path / "cp1252.edi"
    edi_path.write_bytes(text.encode("cp1252"))

    store = EdiStore(tmp_path / "edix.db")
    result = EdiImporter(store).import_file(edi_path)
    events = store.events_for_import(result.import_id or 0)
    assert events[0]["payload"]["customer"] == "Müller GmbH"
