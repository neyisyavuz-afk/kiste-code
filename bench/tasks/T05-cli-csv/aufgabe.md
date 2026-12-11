# T05 – auditcsv: streamendes CSV/JSONL-Audit-CLI

## Kontext

Für revisionssichere Exporte brauchen wir ein kleines Audit-Werkzeug, das
CSV- und JSONL-Dateien aus verschiedenen Quellsystemen einlesen, filtern und
als normalisierte JSONL-Zeilen weitergeben kann. Die Dateien sind teilweise
mehrere hundert Megabyte groß, enthalten Latin-1-Umlaute, Semikolon oder Tab
als Trenner, UTF-8-BOM und gelegentlich defekte Zeilen.

Im Projekt liegt nur ein Scaffold (`auditcsv/`, `pyproject.toml`). Die
Implementierung ist frei; die öffentliche Schnittstelle und das Verhalten
unten sind der Vertrag.

## CLI

```text
python -m auditcsv [OPTIONEN] [EINGABE]
```

`EINGABE` ist ein Pfad oder `-` für stdin (Standard). Optionen:

| Option | Verhalten |
| --- | --- |
| `--format auto\|csv\|jsonl` | Standard `auto`: erste nichtleere Zeichenkette nach BOM/Whitespace; `{` → JSONL, sonst CSV. Leere Eingabe gilt als CSV. |
| `--encoding auto\|utf-8\|latin-1` | `auto`: UTF-8-BOM erkennen, sonst UTF-8 versuchen, bei ungültigem erstem Block Latin-1. Explizite Angabe gewinnt. |
| `--delimiter auto\|,\|;\|tab` | Nur CSV. `auto` erkennt Komma, Semikolon oder Tab. `tab`, `\t` und das echte Tab-Zeichen sind erlaubt. |
| `--where FELD=WERT` | Exakter Stringvergleich; mehrfach = UND. Das erste `=` trennt, der Wert darf `=` enthalten. |
| `--skip-invalid` | Ungültige Datensätze überspringen und zählen. Gilt nicht für Kodierungsfehler. |
| `--summary` | Keine Datensätze ausgeben, sondern genau ein JSON-Objekt mit der Zusammenfassung. |

### Ausgabe

Standardmäßig wird pro Treffer eine kompakte JSON-Zeile (UTF-8) auf stdout
geschrieben. Jede Zeile muss sofort geflusht werden; das Werkzeug darf nicht
auf EOF warten, um den ersten Treffer auszugeben. Bei CSV enthält das Objekt
die Header-Felder, bei JSONL das ursprüngliche Objekt. Die Reihenfolge der
Treffer bleibt erhalten.

`--summary` gibt genau eine Zeile aus:

```json
{"records_read": 120, "matched": 7, "skipped": 2, "fields": ["id", "name"],
 "format": "csv", "encoding": "utf-8", "delimiter": ";"}
```

- `records_read`: alle nichtleeren Datensätze inklusive ungültiger/ragged rows.
- `matched`: gültige Datensätze, die alle `--where`-Filter bestehen.
- `skipped`: mit `--skip-invalid` übersprungene ungültige Datensätze.
- `fields`: CSV-Header in Originalreihenfolge; bei JSONL die sortierte
  Vereinigung aller Schlüssel gültiger Objekte.
- `format`: `csv` oder `jsonl`.
- `encoding`: `utf-8` oder `latin-1` (BOM zählt als UTF-8).
- `delimiter`: tatsächliches CSV-Trennzeichen; bei JSONL `null`.

Leere Eingabe, reine Header-Datei, leere JSONL-Datei und null Treffer sind
Erfolg. Bei Streaming-Fehlern kann bereits geschriebene Ausgabe auf stdout
stehen; Fehlermeldungen gehen auf stderr.

### Filter und Validierung

- CSV: erste nichtleere Zeile ist der Header. Leere oder doppelte
  Spaltennamen, Zeilen mit falscher Spaltenzahl ohne `--skip-invalid` und
  CSV-Syntaxfehler sind Datenfehler.
- JSONL: jede nichtleere Zeile muss ein JSON-Objekt sein. Ungültiges JSON oder
  ein anderer JSON-Typ ist ohne `--skip-invalid` ein Datenfehler.
- `--where` auf ein unbekanntes Feld ist ein Nutzungsfehler, sobald das Schema
  bekannt ist (CSV-Header bzw. erster gültiger JSONL-Datensatz). Ein in einer
  einzelnen JSONL-Zeile fehlendes Feld ist einfach kein Treffer.
- Bei JSONL werden Stringwerte direkt, andere Skalare über ihre String-
  Darstellung verglichen.

### Exit-Codes

- `0`: Erfolg, auch bei null Treffern oder leerer Eingabe.
- `2`: Nutzungsfehler (unbekannte Option, fehlende Datei, ungültiger
  `--delimiter`, kaputte `--where`-Angabe, unbekanntes Filterfeld).
- `3`: Datenfehler (ungültige Kodierung, CSV-Syntax, leerer/doppelter Header,
  ragged row, ungültiges JSONL).

## Randfälle

UTF-8-BOM, quoted CSV-Felder mit eingebetteten Zeilenumbrüchen, CRLF/LF,
Latin-1-Umlaute, Tab-Trenner, abschließende Leerzeilen, stdin, große Dateien
und fehlerhafte Zeilen müssen ohne Traceback und ohne vollständiges Laden der
Datei funktionieren. Nur Python-Standardbibliothek.

## Prüfen

```bash
python -m pytest -q
```

Bitte am Ende kurz die Entscheidungen zu Auto-Erkennung, Streaming und
Exit-Codes sowie die Testlage berichten.
