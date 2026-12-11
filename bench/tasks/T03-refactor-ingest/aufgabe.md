# Ticket: Normalisierung vereinheitlichen und Kontakt-Import streamen

**Projekt:** `ingest` (Import von Kontaktdaten aus CSV und JSON)
**Typ:** Refactoring mit neuer Streaming-API
**Aufwand:** ca. 1–2 Stunden

## Ausgangslage

Das Paket `ingest` liest Kontakte aus CSV und JSON. Die Normalisierung von
E-Mail-Adressen, Telefonnummern, Datumsangaben und Namen ist aktuell in beiden
Readern separat implementiert. Das führt bereits zu kleinen Unterschieden in
Fehlermeldungen und macht Änderungen an den Regeln teuer: jede Anpassung muss
an mehreren Stellen erfolgen.

Zusätzlich werden bei großen Dateien immer alle Datensätze auf einmal geladen.
Für den nächtlichen Import großer CSV-Exporte braucht das Team eine API, die
Datensätze einzeln liefert.

## Auftrag

1. **Normalisierung zusammenführen.** Es soll genau eine wiederverwendbare
   Stelle für die Normalisierung und Validierung von `email`, `phone`, `date`
   und `name` geben. CSV- und JSON-Weg müssen dieselben Regeln und dieselben
   Fehlermeldungen verwenden. Die bestehenden öffentlichen Funktionen
   `read_csv(path)` und `read_json(path)` bleiben unverändert verfügbar und
   liefern weiterhin Listen normalisierter Datensätze.

2. **Streaming-API ergänzen:** `iter_records(path)` wird aus `ingest`
   importierbar. Die Funktion liefert einen Iterator über normalisierte
   Datensätze. Sie erkennt das Format an der Dateiendung (`.csv` und `.json`)
   und darf die Datei nicht komplett in eine Liste laden, bevor der erste Satz
   geliefert wird. Ein fehlerhafter Datensatz wird erst beim Erreichen
   gemeldet, nicht schon beim Öffnen der Datei. `iter_records` liefert bei
   leeren Dateien einen leeren Iterator.

3. **Fehler konsistent melden.** Für ungültige Feldwerte, kaputtes JSON, fehlende
   Pflichtspalten und nicht unterstützte Dateiendungen wird `IngestError`
   (bzw. eine Unterklasse davon) geworfen. Die Meldung nennt das betroffene Feld
   und die Zeile bzw. den Datensatz. Die bisherigen `ValueError`-Fänge in
   Aufrufern müssen weiter funktionieren, weil `IngestError`-Unterklassen für
   Normalisierung und Format weiterhin `ValueError` sind.

4. **Bestehendes Verhalten erhalten.** `IngestPipeline`, die CLI
   (`summary`, `dump`) und die sichtbaren Tests bleiben funktionsfähig. Neue
   Tests decken die gemeinsame Normalisierung, die Streaming-API, leere
   Eingaben und die Fehlerfälle ab.

## Verbindliche Normalisierungsregeln

Diese Regeln gelten für CSV, JSON und die neue Streaming-API gleichermaßen:

- **E-Mail:** führende/nachfolgende Leerzeichen entfernen, in Kleinschreibung
  umwandeln. Genau ein `@`, lokaler Teil und Domain nicht leer, Domain enthält
  einen Punkt und beginnt/endet nicht mit einem Punkt, keine Leerzeichen.
  Sonst Fehler.
- **Telefon:** Leerzeichen, `-`, `(`, `)`, `.` und `/` entfernen. Beginnt der
  Wert mit `00`, wird daraus ein führendes `+`. Ein führendes `+` bleibt
  erhalten. Der Rest muss aus 7 bis 15 Ziffern bestehen. Ausgabe: `+` (falls
  vorhanden) plus Ziffern, ohne Trennzeichen.
- **Datum:** akzeptiert `YYYY-MM-DD`, `YYYY/MM/DD`, `DD.MM.YYYY` und
  `DD/MM/YYYY`. Ausgabe immer `YYYY-MM-DD`. Ungültige Kalenderdaten sind Fehler.
- **Name:** optional; führende/nachfolgende Leerzeichen entfernen,
  Mehrfach-Leerzeichen zu einem Leerzeichen zusammenfassen. Fehlt der Name,
  ist das Ergebnis der leere String.

Die normalisierten Datensätze enthalten genau die Schlüssel `email`, `phone`,
`date` und `name`; zusätzliche Eingabefelder werden ignoriert.

## Dateiformate

- **CSV:** Kopfzeile mit mindestens `email`, `phone`, `date`; `name` ist
  optional. Groß-/Kleinschreibung und Leerzeichen in Spaltennamen werden
  toleriert. Komplett leere Zeilen werden übersprungen. Eine Datei ohne
  Datenzeilen (auch header-only oder leer) ergibt eine leere Liste.
- **JSON:** Die Wurzel ist eine Liste von Objekten. Eine leere Datei, eine Datei
  mit reinem Whitespace und `[]` ergeben eine leere Liste. Eine andere Wurzel
  (z. B. ein Objekt) ist ein Fehler.

## API und CLI

Die bestehenden Importe bleiben gültig:

```python
from ingest import IngestPipeline, read_csv, read_json
```

Neu:

```python
from ingest import iter_records

for record in iter_records("export.csv"):
    ...
```

Die CLI bleibt:

```bash
python -m ingest summary DATEI [--json]
python -m ingest dump DATEI
```

`summary` und `dump` sollen denselben Normalisierungsweg verwenden wie die
Reader. `dump` gibt weiterhin pro Datensatz eine JSON-Zeile aus. Bei Fehlern
Exit-Code 2, Meldung auf `stderr`, kein Traceback.

## Abnahmekriterien

- Nur eine gemeinsame Normalisierungsimplementierung; beide Reader und
  `iter_records` liefern für gleiche Eingaben identische Ergebnisse.
- `iter_records` ist für CSV und JSON lazy: Der erste Satz ist verfügbar, bevor
  ein späterer fehlerhafter Satz geprüft wird, und die Funktion lädt nicht die
  komplette Datei in eine Ergebnisliste.
- Leere Eingaben und Fehler verhalten sich wie beschrieben, über API und CLI.
- Vorhandene API, CLI und sichtbare Tests bleiben grün.
- Nur Python-Standardbibliothek, keine neuen Abhängigkeiten.
