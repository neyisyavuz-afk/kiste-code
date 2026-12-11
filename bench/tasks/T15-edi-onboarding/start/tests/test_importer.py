from __future__ import annotations

from pathlib import Path

from edix import EdiImporter, EdiStore

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "fixtures"


def test_import_persists_event_and_summary(tmp_path: Path) -> None:
    store = EdiStore(tmp_path / "edix.db")
    result = EdiImporter(store).import_file(FIXTURES / "v3_basic.edi")
    assert result.status == "imported"
    assert result.partner == "hansa"
    assert result.messages_imported == 1
    assert result.events_created == 1
    assert result.exit_code == 0

    import_row = store.get_import(result.import_id or 0)
    assert import_row is not None
    assert import_row["control_number"] == "CTRL-1001"
    events = store.events_for_import(result.import_id or 0)
    assert len(events) == 1
    assert events[0]["event_type"] == "shipment.created"
    assert events[0]["payload"]["destination"] == "Muenchen"


def test_second_interchange_is_counted(tmp_path: Path) -> None:
    store = EdiStore(tmp_path / "edix.db")
    importer = EdiImporter(store)
    assert importer.import_file(FIXTURES / "v3_basic.edi").events_created == 1
    assert importer.import_file(FIXTURES / "v3_second.edi").events_created == 1
    summary = store.reconciliation()
    assert summary["imports"]["total"] == 2
    assert summary["imports"]["imported"] == 2
    assert summary["events"] == 2


def test_reimport_is_duplicate_and_keeps_events(tmp_path: Path) -> None:
    store = EdiStore(tmp_path / "edix.db")
    importer = EdiImporter(store)
    first = importer.import_file(FIXTURES / "v3_basic.edi")
    second = importer.import_file(FIXTURES / "v3_basic.edi")
    assert second.status == "duplicate"
    assert second.events_created == 0
    assert second.import_id == first.import_id
    assert store.reconciliation()["events"] == 1
    assert second.exit_code == 0


def test_events_survive_new_store_instance(tmp_path: Path) -> None:
    db_path = tmp_path / "edix.db"
    first = EdiImporter(EdiStore(db_path)).import_file(FIXTURES / "v3_basic.edi")
    reopened = EdiStore(db_path)
    events = reopened.events_for_import(first.import_id or 0)
    assert len(events) == 1
    assert events[0]["shipment_id"] == "SHP-1001"
