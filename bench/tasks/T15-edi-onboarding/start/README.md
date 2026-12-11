# edix — EDI-Import Nordlicht Logistik

`edix` liest Sendungsdaten von Speditionspartnern, bildet sie auf das
kanonische Ereignismodell ab und speichert sie in SQLite. Der Import ist die
Grundlage für die Sendungsakte im TMS und für die Abrechnung.

## Aufbau

```
edix/
  encoding.py   Dateien lesen, UTF-8/CP1252 erkennen
  errors.py     strukturierte Fehler
  model.py      Shipment, Address, CanonicalEvent, ParseResult
  parser.py     NLE3-Parser
  store.py      SQLite-Schema und Abfragen
  importer.py   Import-Pipeline, Idempotenz
  cli.py        python -m edix
docs/
  edi-mapping.md
fixtures/
  v3_basic.edi, v3_second.edi
tests/
```

## Schnellstart

```
python -m edix import fixtures/v3_basic.edi --db /tmp/edix.db
python -m edix reconcile --db /tmp/edix.db
```

Der Import gibt eine JSON-Zusammenfassung aus. Exit-Codes:

- `0` Import vollständig oder Duplikat
- `1` Import teilweise, mindestens ein Datensatz in Quarantäne
- `2` Datei, Envelope oder Aufruf nicht verarbeitbar

## Python-API

```python
from edix import EdiStore, EdiImporter

store = EdiStore("/tmp/edix.db")
result = EdiImporter(store).import_file("fixtures/v3_basic.edi")
print(result.status, result.events_created)
print(store.reconciliation())
```

Die Datenbank wird beim Anlegen des `EdiStore` automatisch initialisiert.
Ereignisse sind je `(partner, control_number, message_number)` eindeutig.

## Tests

```
python -m pytest -q
```

Es werden nur Module der Standardbibliothek benötigt. pytest ist nur für die
Tests erforderlich.
