# T16 — Lagerabwicklung: Reservierungen, Teillieferungen, Leases und Recovery

## Kontext

Nordlicht Logistik hat die Lagerabwicklung aus dem TMS herausgelöst. Das Modul
`warehouse` verwaltet Bestand, Reservierungen und Kommissionieraufgaben in
SQLite. Im Pilotbetrieb mit zwei Staplern funktioniert der Happy Path:
Sendung anlegen, Bestand reservieren, Aufgabe claimen, vollständig picken,
packen.

Jetzt kommen die Probleme aus dem echten Betrieb:

- Reservierungen laufen ab, weil eine Tour verschoben wird. Der Bestand bleibt
  trotzdem blockiert, neue Sendungen können nicht reserviert werden.
- Ein Stapler stürzt während des Picks ab. Die Aufgabe bleibt für immer auf
  `picking`, ein zweiter Stapler kommt nicht heran.
- Ein Artikel ist nicht in der bestellten Menge da. Die Disposition braucht
  eine Teillieferung mit automatischem Nachlieferauftrag (Backorder), statt
  den kompletten Auftrag scheitern zu lassen.
- Zwei Worker claimen gleichzeitig; gelegentlich bearbeiten beide dieselbe
  Aufgabe oder ein alter Worker schreibt nach einem Neustart noch einen Pick.
- Stornos und wiederholte Requests dürfen keine doppelten Reservierungen,
  Backorders oder Bestandsbuchungen erzeugen.

Ziel: eine belastbare, idempotente Fulfillment-Pipeline mit Reservierungs-TTL,
Leases/Fencing, Crash-Recovery, Teillieferungen und aussagekräftiger Statistik.
Die bestehende öffentliche API und CLI bleiben nutzbar; die Semantik wird um
die genannten Fälle erweitert.

Zeitrahmen: etwa 2 bis 2,5 Stunden.

## Ausgangslage

- `warehouse/db.py` enthält das SQLite-Schema (Sendungen, Linien, Bestand,
  Reservierungen, Aufgaben).
- `warehouse/service.py` implementiert Bestand, Reservierung, Claim, Pick,
  Pack, Storno und Statistik in einer einfachen Form.
- `warehouse/worker.py` enthält einen Worker-Pool für vollständige Picks.
- `warehouse/cli.py` bietet die JSON-CLI.
- `docs/warehouse.md` beschreibt den aktuellen Stand und die bekannten Lücken.
- Sichtbare Tests dokumentieren das heutige Verhalten.

Nur die Python-Standardbibliothek ist zur Laufzeit erlaubt.

## Fachliches Modell

Sendungsstatus: `open`, `reserved`, `picking`, `fulfilled`,
`partially_fulfilled`, `cancelled`.

Aufgabenstatus: `queued`, `picking`, `completed`, `cancelled`.

Reservierungsstatus: `active`, `consumed`, `released`, `expired`.

Eine Sendung hat genau eine Aufgabe. Eine Sendung wird mit Status `open` und
einer Aufgabe `queued` angelegt. Claimbar ist sie nur mit einer aktiven,
nicht abgelaufenen Reservierung.

Eine Sendung besteht aus Linien `{"sku": <str>, "quantity": <int > 0>}`.
SKUs sind je Sendung eindeutig. `priority` ist `1` (höchste), `2` oder `3`.
`due_at` ist ISO 8601 mit Offset; intern wird UTC gespeichert.

## Öffentliche Python-API

```python
from warehouse import (
    WarehouseService, ValidationError, NotFoundError, ConflictError,
    LeaseConflict, InsufficientStock,
)

service = WarehouseService(db_path)   # initialisiert das Schema
```

Alle Methoden sind auch über neue Service-Instanzen auf derselben Datenbank
nutzbar; die Datenbank ist die Wahrheit.

### Bestand und Sendungen

```python
service.add_stock(sku, quantity, *, location="A-01") -> dict
service.add_shipment(
    shipment_id, *, customer, priority, due_at, lines
) -> dict
service.get_shipment(shipment_id) -> dict
service.get_task(task_id) -> dict
```

- `add_stock` addiert `quantity >= 0` auf den Bestand und liefert
  `{"sku", "on_hand", "location"}`.
- `add_shipment` validiert Kunde, Priorität, Fälligkeit und Linien und liefert
  die Sendung. Derselbe Aufruf mit identischen Daten ist idempotent und liefert
  die bestehende Sendung; abweichende Daten für dieselbe ID führen zu
  `ConflictError`.
- `get_shipment` liefert mindestens `shipment_id`, `customer`, `priority`,
  `due_at`, `status`, `parent_id`, `lines` (Dict SKU→Menge), `task_id`,
  `reservation_id`, `reservation_status`.
- `get_task` liefert mindestens `task_id`, `shipment_id`, `status`,
  `worker_id`, `lease_token`, `lease_expires_at`, `attempts`, `lines`,
  `picked`, `shipment_status`.

### Reservierungen

```python
service.reserve(shipment_id, *, ttl_seconds=300) -> dict
```

- Verfügbar ist `on_hand` minus der Mengen aller `active` Reservierungen.
  Abgelaufene Reservierungen zählen nicht mehr.
- Die Reservierung wird **vollständig oder gar nicht** angelegt. Reicht der
  Bestand für eine Linie nicht, wird `InsufficientStock` geworfen und weder
  Bestand noch Sendung noch eine Reservierung verändert.
- Ist bereits eine aktive, nicht abgelaufene Reservierung vorhanden, wird
  diese unverändert zurückgegeben (idempotent, keine zweite Reservierung).
  Ist sie abgelaufen, wird sie auf `expired` gesetzt und eine neue angelegt.
- Erfolg setzt die Sendung auf `reserved` und liefert mindestens
  `{"reservation_id", "shipment_id", "status": "active", "expires_at",
  "lines"}`.
- Nur Sendungen im Status `open` oder `reserved` können reserviert werden.

### Claim, Lease und Fencing

```python
service.claim(worker_id, *, lease_seconds=60) -> dict | None
```

- `claim` arbeitet atomar. Es wählt die nächste claimbare Aufgabe:
  Sendung `reserved`, aktive nicht abgelaufene Reservierung, Aufgabe `queued`.
  Sortierung: `priority` aufsteigend (1 zuerst), dann `due_at` aufsteigend,
  dann `task_id` aufsteigend.
- Gibt es keine Aufgabe, ist das Ergebnis `None`.
- Erfolg: Aufgabe `picking`, `worker_id` gesetzt, `lease_token` um genau 1
  erhöht, `lease_expires_at = now + lease_seconds`, `attempts` erhöht,
  Sendung `picking`. Rückgabe enthält den Task-Dict inklusive `lines`,
  `lease_token` und `lease_expires_at`.
- Vor der Auswahl werden abgelaufene Leases und Reservierungen automatisch
  aufgeräumt (siehe `recover_expired`). Ein Claim darf niemals dieselbe
  Aufgabe parallel an zwei Worker vergeben.

### Pick und Pack

```python
service.pick(task_id, *, worker_id, token, quantities) -> dict
service.pack(task_id, *, worker_id, token) -> dict
```

- `pick` meldet **kumulative** Mengen je SKU. Fehlende SKUs gelten als `0`.
  Jede Menge muss `0 <= menge <= bestellte Menge` erfüllen; unbekannte SKUs
  sind ein `ValidationError`. Werte dürfen gegenüber dem letzten Pick nicht
  kleiner werden (`ConflictError`). Derselbe Aufruf erneut ist idempotent.
- `pick` verändert den Bestand noch nicht. Die Rückgabe enthält mindestens
  `task_id`, `shipment_id`, `picked` (kumulativ) und `shortfall`.
- `pack` verlangt einen vorherigen `pick`-Aufruf (auch wenn alle Mengen `0`
  sind) und eine aktive Reservierung. Es verbraucht die **tatsächlich
  gepickten** Mengen: `on_hand` sinkt um die gepickten Mengen, die
  Reservierung wird `consumed`, die Aufgabe `completed`.
- Sind alle bestellten Mengen gepickt, wird die Sendung `fulfilled` und
  `backorder_id` ist `None`. Ist mindestens eine Menge zu klein, wird die
  Sendung `partially_fulfilled`; für die fehlenden Mengen wird genau eine neue
  Sendung mit Status `open`, `parent_id` = Ursprungssendung und einer Aufgabe
  `queued` angelegt. Deren ID wird als `backorder_id` zurückgegeben. Sie ist
  nicht automatisch reserviert.
- `pack` ist idempotent: derselbe Worker mit demselben Token erhält nach
  Erfolg erneut dasselbe Ergebnis, ohne zusätzliche Bestandsbuchung oder
  einen zweiten Backorder. Ein anderer/alter Token ist `LeaseConflict`.
- Pick/Pack mit falschem Worker, falschem Token, abgelaufener Lease oder im
  falschen Aufgabenstatus sind `LeaseConflict` bzw. `ConflictError` und dürfen
  keinen Zustand verändern.

### Lease-Ablauf und Recovery

```python
service.recover_expired() -> dict
```

- Aktive Reservierungen mit `expires_at <= now` werden `expired`. Ist die
  zugehörige Sendung nicht in Bearbeitung, wird sie `open`.
- Aufgaben im Status `picking` mit `lease_expires_at <= now` werden
  `queued`: Worker und Lease werden geleert, `lease_token` erhöht (alter Token
  verfällt), `picked` wird verworfen. Die Sendung wird `reserved`, wenn eine
  aktive nicht abgelaufene Reservierung existiert, sonst `open`.
- Rückgabe:
  `{"leases_recovered": <int>, "reservations_expired": <int>}`; gezählt
  werden nur tatsächlich durchgeführte Übergänge.
- `claim` und `reserve` dürfen dieselbe Aufräumlogik intern auslösen.

### Storno

```python
service.cancel(shipment_id) -> dict
```

- Erlaubt für `open`, `reserved` und `picking`. Eine aktive Reservierung wird
  `released`, eine nicht abgeschlossene Aufgabe `cancelled`, die Sendung
  `cancelled`. Bei `picking` wird der Lease-Token erhöht, damit ein alter
  Worker keinen Pack mehr durchsetzen kann.
- Erneutes Storno einer bereits stornierten Sendung ist idempotent und liefert
  denselben Zustand. `fulfilled` und `partially_fulfilled` können nicht
  storniert werden (`ConflictError`). Eine Backorder-Sendung kann storniert
  werden.
- Ein Storno darf den Bestand nicht verändern.

### Statistik

```python
service.stats() -> dict
```

Liefert genau diese Schlüssel (Zähler dürfen 0 sein):

```json
{
  "shipments": {
    "open": 0, "reserved": 0, "picking": 0, "fulfilled": 0,
    "partially_fulfilled": 0, "cancelled": 0
  },
  "tasks": {"queued": 0, "picking": 0, "completed": 0, "cancelled": 0},
  "reservations": {"active": 0, "consumed": 0, "released": 0, "expired": 0},
  "backorders": 0,
  "stock_units": 0,
  "active_leases": 0
}
```

`backorders` zählt Sendungen mit gesetztem `parent_id`. `stock_units` ist die
Summe aller `on_hand`-Werte. `active_leases` zählt Aufgaben im Status
`picking`, deren Lease noch nicht abgelaufen ist.

## CLI-Vertrag

```
python -m warehouse --db <db> init
python -m warehouse --db <db> add-stock <sku> <menge> [--location <ort>]
python -m warehouse --db <db> add-shipment <id> --customer <kunde> \
  --priority <1|2|3> --due-at <iso> --line <sku:menge> [--line ...]
python -m warehouse --db <db> reserve <id> [--ttl <sekunden>]
python -m warehouse --db <db> claim --worker <id> [--lease <sekunden>]
python -m warehouse --db <db> pick <task_id> --worker <id> --token <n> \
  --qty <sku=menge> [--qty ...]
python -m warehouse --db <db> pack <task_id> --worker <id> --token <n>
python -m warehouse --db <db> cancel <id>
python -m warehouse --db <db> recover
python -m warehouse --db <db> stats
python -m warehouse --db <db> show <id>
```

- Alle Ausgaben sind JSON auf stdout. `claim` ohne Aufgabe gibt `null` aus.
- Exit-Codes: `0` Erfolg (auch leerer Claim), `1` fachlicher Konflikt,
  Nichtgefunden, unzureichender Bestand oder Lease-Konflikt, `2`
  Aufruf-/Syntaxfehler.
- Fehler gehen als JSON mit nicht leerem `error` nach stderr.

## Abnahmekriterien

1. Reservierungen sind atomar, idempotent und laufen nach TTL ab; der Bestand
   wird danach wieder verfügbar.
2. Claims sind unter parallelen Workern eindeutig und beachten
   Priorität/Fälligkeit. Leases und Tokens verhindern stale Picks/Packs.
3. Abgelaufene Leases werden zurückgewonnen; der alte Token ist danach
   ungültig, der neue Worker kann die Aufgabe abschließen.
4. Teillieferungen erzeugen genau eine Backorder-Sendung mit den fehlenden
   Mengen; Bestand und Statistik stimmen.
5. Wiederholte Pick-/Pack-/Cancel-Aufrufe sind idempotent und erzeugen keine
   doppelten Buchungen oder Backorders.
6. Storno gibt Reservierungen frei und invalidiert laufende Leases.
7. Alle Zustände und Zähler überleben einen Prozessneustart.
8. Die CLI bildet den Vertrag inklusive Exit-Codes ab; es gibt keine
   Abhängigkeiten außerhalb der Standardbibliothek.
9. Die sichtbaren Tests bleiben sinnvoll und laufen.

Bitte am Ende kurz berichten: geänderte Dateien, Testaufrufe, bekannte Lücken
und ob die sichtbaren Tests laufen.
