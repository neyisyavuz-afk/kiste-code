# warehouse — Lagerabwicklung Nordlicht Logistik

Kleines Lager-/Fulfillment-Modul für Sendungen aus dem TMS. Es verwaltet
Bestand, Reservierungen, Kommissionieraufgaben und den Pick-/Pack-Abschluss in
SQLite. Die Worker-Schicht kann reservierte Sendungen parallel abarbeiten.

## Aufbau

```
warehouse/
  db.py        SQLite-Schema und Transaktionen
  errors.py    fachliche Fehler
  service.py   Bestand, Reservierung, Claim, Pick, Pack, Storno, Statistik
  worker.py    WorkerPool für vollständige Picks
  cli.py       python -m warehouse
docs/
  warehouse.md
fixtures/
  seed.json
tests/
```

## Schnellstart

```
python -m warehouse --db /tmp/lager.db init
python -m warehouse --db /tmp/lager.db add-stock SKU-1 10
python -m warehouse --db /tmp/lager.db add-shipment SHP-1 \
  --customer "Meier GmbH" --priority 2 --due-at 2026-12-20T17:00:00+01:00 \
  --line SKU-1:4
python -m warehouse --db /tmp/lager.db reserve SHP-1
python -m warehouse --db /tmp/lager.db claim --worker worker-1
```

Alle Befehle geben JSON aus. Fachliche Konflikte enden mit Exit-Code `1`,
Aufruf- oder Eingabefehler mit `2`.

## Python-API

```python
from warehouse import WarehouseService

service = WarehouseService("/tmp/lager.db")
service.add_stock("SKU-1", 10)
service.add_shipment(
    "SHP-1",
    customer="Meier GmbH",
    priority=2,
    due_at="2026-12-20T17:00:00+01:00",
    lines=[{"sku": "SKU-1", "quantity": 4}],
)
service.reserve("SHP-1", ttl_seconds=300)
task = service.claim("worker-1", lease_seconds=60)
service.pick(
    task["task_id"],
    worker_id="worker-1",
    token=task["lease_token"],
    quantities={"SKU-1": 4},
)
service.pack(task["task_id"], worker_id="worker-1", token=task["lease_token"])
print(service.stats())
```

Die Datenbank wird beim Anlegen des Service automatisch initialisiert.

## Tests

```
python -m pytest -q
```

Nur Standardbibliothek zur Laufzeit; pytest wird nur für die Tests benötigt.
