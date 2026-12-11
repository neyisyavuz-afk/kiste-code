# ingest

Importiert Kontaktdatensätze aus CSV- und JSON-Dateien, normalisiert E-Mails,
Telefonnummern und Datumsangaben und fasst sie zu einer kleinen Statistik
zusammen.

## Voraussetzungen

- Python 3.10 oder neuer
- Keine externen Abhängigkeiten
- Für die Tests: `pytest` (im Projekt-venv vorhanden)

## Tests

```bash
python -m pytest -q
```

## Kommandozeile

```bash
python -m ingest summary samples/contacts.csv
python -m ingest summary samples/contacts.csv --json
python -m ingest dump samples/contacts.csv
```

`dump` gibt pro normalisiertem Datensatz eine JSON-Zeile aus. `summary` zeigt
Anzahl, eindeutige E-Mail-Adressen und die Verteilung der Domains.

## Eingabeformate

CSV-Dateien brauchen die Spalten `email`, `phone` und `date`; `name` ist
optional. JSON-Dateien enthalten eine Liste von Objekten mit denselben
Schlüsseln.

Die Normalisierung ist derzeit in `ingest/readers.py` für CSV und JSON getrennt
implementiert:

- E-Mail: trimmen, Kleinschreibung, einfache Syntaxprüfung.
- Telefon: Leerzeichen, Klammern, Punkte, Schrägstriche und Bindestriche
  entfernen; führende `00` werden zu `+`; 7 bis 15 Ziffern.
- Datum: akzeptiert `YYYY-MM-DD`, `YYYY/MM/DD`, `DD.MM.YYYY` und `DD/MM/YYYY`;
  Ausgabe immer `YYYY-MM-DD`.
- Name: trimmen und Mehrfach-Leerzeichen zusammenfassen.

## Paketstruktur

- `ingest/readers.py` – `read_csv(path)` und `read_json(path)`
- `ingest/pipeline.py` – `IngestPipeline` und Zusammenfassung
- `ingest/cli.py` – Kommandozeile
- `ingest/errors.py` – Fehlertypen

## Öffentliche Python-API

```python
from ingest import IngestPipeline, read_csv, read_json

records = read_csv("samples/contacts.csv")
pipeline = IngestPipeline()
pipeline.ingest_file("samples/contacts.json")
print(pipeline.summary())
```
