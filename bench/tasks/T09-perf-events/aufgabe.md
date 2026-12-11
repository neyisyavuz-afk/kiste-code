# Ticket OPS-548: Tages-Eventreport über alle Shards beschleunigen

## Kontext

Die Anwendung schreibt ihre Nutzungsereignisse in mehrere JSONL-Shards pro Tag.
Beim Retry können Zeilen mit derselben `event_id` in mehreren Shards landen. Das
Backoffice führt die Shards morgens zu einem Report über die aktivsten Benutzer
und Aktionen zusammen. Mit aktuell rund 100.000 eindeutigen Ereignissen und
6.000 Benutzern dauert der Lauf mehrere Sekunden und blockiert den Morgenlauf;
für die nächsten Monate wird weiteres Wachstum erwartet.

Der vorhandene Code unterstützt Shards und Duplikate bereits fachlich, sammelt
aber alle Ereignisse in einer Liste und zählt für jeden Benutzer und jede Aktion
die Treffer durch wiederholtes Durchsuchen. Bitte optimiere die Verarbeitung,
ohne die Semantik zu ändern.

## Eingabe und Semantik

- Eine Datei enthält eine JSON-Zeile pro Ereignis. Leere Zeilen und reine
  Whitespace-Zeilen werden ignoriert und nicht als malformed gezählt.
- Gültig ist nur ein JSON-**Objekt** mit nicht-leeren String-Feldern
  `event_id`, `user` und `action`. Alle drei werden getrimmt; die getrimmten
  Werte werden verwendet. Weitere Felder werden ignoriert.
- Alles andere ist malformed: kein JSON, Array/String/Zahl, fehlende Felder,
  leere oder nur aus Whitespace bestehende Strings, falsche Typen. Jede solche
  Zeile zählt genau einmal.
- `event_id` wird **über alle Dateien** dedupliziert. Die erste gültige Zeile in
  Dateireihenfolge (dann Zeilenreihenfolge) gewinnt. Jede spätere gültige Zeile
  mit bereits gesehener ID zählt in `duplicates`, nicht als Ereignis und nicht
  als malformed. Die Felder der späteren Zeile werden ignoriert.
- Benutzer- und Aktionsnamen werden nicht case-normalisiert; `Alice` und
  `alice` sind verschieden.

`total_events` ist die Anzahl der eindeutigen gültigen Ereignisse.

## Ranking

- `top_users`: die `top` häufigsten Benutzer, absteigend nach Anzahl.
- `top_actions`: die `top` häufigsten Aktionen, absteigend nach Anzahl.
- Bei gleicher Anzahl aufsteigend nach Name (lexikografisch,
  Unicode-Codepoints), also deterministisch.
- `top` ist standardmäßig 10; kleiner als 1 ergibt `ValueError` (CLI Exit 1).
  Weniger Einträge als `top` -> alle.
- Keine Dateien, leere Dateien: `total_events=0`, `malformed=0`,
  `duplicates=0`, leere Ranglisten.

Das Ergebnis bleibt `Report` mit `total_events`, `malformed`, `duplicates`,
`top_users`, `top_actions`; Einträge sind Paare `(name, anzahl)`.

## Performance-Ziel

Auf dem Referenzrechner (derselbe PC, auf dem die Tests laufen) muss
`aggregate_files` für **100.000 eindeutige Ereignisse, 6.000 unterschiedliche
Benutzer, 5.000 doppelte gültige Zeilen und 50 malformed Zeilen über 3 Shards**
inklusive Dateilesen und JSON-Parsing in weniger als **2,5 Sekunden** fertig
sein.

Zusätzlich:

- Die Laufzeit muss im Wesentlichen linear mit der Anzahl der Zeilen wachsen und
  darf nicht quadratisch von der Anzahl unterschiedlicher Benutzer abhängen.
- Es dürfen nur der aktuelle Zeilenpuffer, die Menge der gesehenen `event_id`s
  für die Deduplizierung und Zähler für unterschiedliche Benutzer/Aktionen
  gehalten werden; keine Liste aller Event-Objekte. Dokumentiere das im
  Projekt-README.
- Die CLI nutzt denselben Code.

Messen:

```bash
python tools/generate_events.py --count 100000 --users 6000 \
    --out /tmp/events-100k.jsonl
time python -m events report /tmp/events-100k.jsonl --top 10
```

## Schnittstelle

```bash
python -m events report DATEI [DATEI ...] [--top N] [--json]
```

`--json` gibt `total_events`, `malformed`, `duplicates`, `top_users` und
`top_actions` aus. Die Textausgabe nennt zusätzlich eindeutige, doppelte und
malformed Zeilen. Nicht lesbare Dateien oder ungültiges `--top`: Exit-Code 1
mit Meldung auf stderr.

Python: `events.aggregate_files(paths, top=10)` (neu),
`events.aggregate_file(path, top=10)` (Wrapper) und `events.Report` bleiben.
Eine fehlende Datei löst in der Python-API `FileNotFoundError` aus, allgemeine
Lesefehler den natürlichen `OSError`. Die CLI übersetzt Lesefehler in Exit-Code
1 mit Meldung auf stderr. Nur Python-Standardbibliothek.

## Abnahmekriterien

- Korrekte Zählung, Deduplizierung über Shards, Malformed-Behandlung und
  deterministisches Tie-Breaking.
- 100.000 Ereignisse / 6.000 Benutzer über 3 Shards in unter 2,5 Sekunden.
- Kein quadratisches Verhalten und keine Liste aller Ereignisse.
- Leere Eingaben, fehlende Dateien, ungültiges `top` und gemischte kaputte
  Zeilen werden sauber behandelt.
- Sichtbare Tests laufen weiter; README dokumentiert Laufzeit/Speicher.
