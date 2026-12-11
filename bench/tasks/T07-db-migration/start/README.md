# billingdb

Wartungswerkzeug für die SQLite-Datenbanken der Rechnungsstelle. Die
Feldinstallationen enthalten Schema-Version 1 mit den rohen Werten mehrerer
Generationen des alten Rechnungsprogramms: Status in Groß-/Kleinschreibung und
deutscher Schreibweise, Datumsangaben in ISO- und deutschem Format sowie
Notizen mit Präfixen. Das Paket liest den Versionsstand, öffnet Datenbanken mit
aktivierten Fremdschlüsseln, migriert auf Version 2 und erzeugt Kundenreports.

## Aufbau

```
billingdb/
  cli.py          Kommandozeile (status, migrate, report)
  db.py           Verbindungsaufbau und Versionsabfrage
  migrations.py   Migrationsrunner
  report.py       Kundenreport über die normalisierte Datenbank
  schema.py       DDL von Schema-Version 1
fixtures/
  legacy_v1.sqlite   synthetische Bestandsdatenbank (nur erfundene Daten)
tests/
  test_baseline.py   sichtbare Basistests
tools/
  make_legacy_fixture.py   erzeugt die Fixture neu
```

## Ausführen

Voraussetzung ist Python 3.11 oder neuer. Es werden ausschließlich Module aus
der Standardbibliothek verwendet; es ist keine Installation nötig.

```bash
python -m billingdb status --db fixtures/legacy_v1.sqlite
python -m billingdb migrate --db fixtures/legacy_v1.sqlite
python -m billingdb report --db fixtures/legacy_v1.sqlite --json
```

Der `migrate`-Befehl gibt bei Erfolg eine Meldung auf stdout aus. Bei einem
Fehler steht die Ursache auf stderr, und der Exit-Code ist 1. `report` setzt
eine migrierte Datenbank voraus und liefert je Kunde die Stufe sowie Summen der
bezahlten und offenen Rechnungen.

Python:

```python
from billingdb import build_report, current_version, migrate_database

print(current_version("billing.sqlite"))
report = migrate_database("billing.sqlite")
print(build_report("billing.sqlite"))
```

`migrate_database` liefert ein Wörterbuch mit `from_version`, `to_version` und
`applied`. `build_report` liefert `schema_version`, `customers` und `totals`.

## Tests

```bash
python -m unittest discover -s tests -v
```

Die Tests legen temporäre Datenbanken an und benötigen keine Netzverbindung.

## Fixture

Die mitgelieferte Datenbank ist reproduzierbar:

```bash
python tools/make_legacy_fixture.py
```

Sie enthält ausschließlich frei erfundene Firmen, Personen und Rechnungen. Die
Status- und Datumsschreibweisen sind absichtlich gemischt, wie in den alten
Exporten.
