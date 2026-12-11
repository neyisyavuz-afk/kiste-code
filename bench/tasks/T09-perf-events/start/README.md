# events

Report-Generator für JSONL-Ereignisprotokolle der Web-Anwendung. Die Anwendung
schreibt pro Tag mehrere Shards; Wiederholungen beim Retry können dieselbe
`event_id` in mehreren Dateien erzeugen. Jede gültige Zeile ist ein JSON-Objekt
mit `event_id`, `user` und `action`; weitere Felder wie `ts` oder
`duration_ms` werden ignoriert.

## Aufbau

```
events/
  aggregate.py   Report, aggregate_file() und aggregate_files()
  cli.py         Kommandozeile
fixtures/
  sample_events.jsonl   kleine Beispieldatei mit Duplikat und kaputten Zeilen
tests/
  test_report.py        sichtbare Korrektheitstests
tools/
  generate_events.py    erzeugt große synthetische Dateien
```

## Ausführen

Nur Python-Standardbibliothek (3.11+), keine Installation nötig.

```bash
python -m events report fixtures/sample_events.jsonl
python -m events report fixtures/sample_events.jsonl --top 5 --json
python -m events report shard-1.jsonl shard-2.jsonl shard-3.jsonl --json
```

Die JSON-Ausgabe enthält `total_events`, `malformed`, `duplicates`,
`top_users` und `top_actions`. Ein Eintrag ist ein Paar `[name, anzahl]`. Bei
einem Lesefehler oder ungültigem `--top` gibt es eine Meldung auf stderr und
Exit-Code 1.

Python:

```python
from events import aggregate_files

report = aggregate_files(["a.jsonl", "b.jsonl"], top=5)
print(report.top_users)
```

## Tests

```bash
python -m unittest discover -s tests -v
```

## Große Dateien

```bash
python tools/generate_events.py --count 100000 --users 6000 \
    --out /tmp/events-100k.jsonl
time python -m events report /tmp/events-100k.jsonl
```

Der aktuelle Stand sammelt alle eindeutigen Ereignisse in einer Liste und zählt
pro Benutzer und Aktion durch wiederholtes Durchlaufen. Für die Tages-Shards ist
das zu langsam; die Optimierung ist noch offen.
