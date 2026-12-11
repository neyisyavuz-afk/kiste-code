# contacts

Importwerkzeug für Kontaktlisten aus verschiedenen Alt-Systemen. Die Dateien
kommen als CSV, Semikolon-Export oder TSV, häufig mit BOM, CRLF, Windows-1252,
Excel-Kopfzeilen und inkonsistenten Feldwerten. Das Paket liest eine oder
mehrere Dateien ein und liefert normalisierte Kontakte sowie Diagnosen für
übersprungene Zeilen.

## Aufbau

```
contacts/
  model.py    Contact, RowIssue, ParseResult, MergeResult, FileSummary
  parser.py   parse_file(), parse_text() und parse_files()
  cli.py      Kommandozeile
fixtures/
  dirty_contacts.csv    synthetische UTF-8-Datei mit Störungen
  cp1252_contacts.csv   synthetische Windows-1252-Datei
tests/
  test_baseline.py      sichtbare Tests für saubere Eingaben
tools/
  make_fixtures.py      erzeugt die Fixtures neu
```

## Ausführen

Es wird nur die Python-Standardbibliothek benötigt (Python 3.11+).

```bash
python -m contacts parse fixtures/dirty_contacts.csv
python -m contacts parse fixtures/dirty_contacts.csv --json
python -m contacts merge fixtures/dirty_contacts.csv fixtures/cp1252_contacts.csv --json
```

Die JSON-Ausgabe enthält `contacts`, `skipped`, `warnings`, `encoding`,
`delimiter` und `source`; beim Merge zusätzlich `files` mit den Zählern pro
Datei. Bei einem Lesefehler steht die Ursache auf stderr, der Exit-Code ist 1.

Python:

```python
from contacts import parse_file, parse_files

result = parse_file("kontakte.csv")
merged = parse_files(["alt.csv", "neu.csv"])
for contact in merged.contacts:
    print(contact.source, contact.name, contact.email)
```

## Tests

```bash
python -m unittest discover -s tests -v
```

Die Fixtures enthalten ausschließlich erfundene Personendaten.
