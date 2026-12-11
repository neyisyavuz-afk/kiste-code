# Nordlicht Dispatch

Interne Desktop-Werkzeuge für die LTL-Disposition der Nordlicht Logistik.
Das Paket liest Stammdaten aus einer lokalen SQLite-Datei und stellt sie der
Tagesdisposition über eine kleine CLI bereit.

## Schnellstart

```bash
python -m dispatch --db dispatch.db init --demo
python -m dispatch --db dispatch.db hubs
python -m dispatch --db dispatch.db routes
python -m dispatch --db dispatch.db shipments --date 2026-12-03
python -m dispatch --db dispatch.db plan --date 2026-12-03 --json
```

Alle Befehle akzeptieren `--json`.  Die Datenbank wird beim ersten Aufruf
angelegt; `init --demo` lädt den Beispielbestand aus `data/seed.json`.

## Domäne

- **Hub** – Umschlagpunkt mit Code, Name und Annahmeschluss (`cutoff`).
- **Route** – planmäßige Abfahrt zwischen zwei Hubs an einem Betriebstag.
  Jede Route hat genau eine Abfahrt pro Tag und eine Gewichts-/Volumenkapazität.
- **Shipment** – LTL-Sendung mit Kunde, Start/Ziel, Gewicht, Volumen,
  Bereitstellung (`ready_at`), Fälligkeit (`due_at`), Priorität (1 = Express,
  2 = Standard, 3 = Economy) und Status.
- **Plan** – Ergebnis der Tagesdisposition.  Der historische Befehl `plan`
  liefert noch die alte Gruppierung nach Zielhub (`groups`/`skipped`) und
  schreibt nichts in die Datenbank.

Zeitangaben sind lokale, naive ISO-8601-Werte (`2026-12-03T08:30`).  Geld spielt
in diesem Werkzeug keine Rolle.

## Import

Ein JSON-Bundle kann Hubs, Routen und Sendungen enthalten:

```json
{
  "hubs": [{"code": "HAM", "name": "Hamburg", "cutoff": "18:00"}],
  "routes": [{"route_id": "R-HAM-BER-1", "origin": "HAM", "destination": "BER",
              "depart_at": "05:30", "duration_min": 210,
              "capacity_kg": 12000, "capacity_m3": 40}],
  "shipments": [{"id": "SHP-1", "customer": "Beispiel", "origin": "HAM",
                 "destination": "BER", "weight_kg": 1200, "volume_m3": 3.5,
                 "ready_at": "2026-12-03T05:00", "due_at": "2026-12-03T16:00",
                 "priority": 2, "status": "ready"}]
}
```

Der Import ist atomar und validiert alle Zeilen vor dem Schreiben.

## Tests

```bash
python -m pytest -q
```

Die Tests decken Modelle, Store, Hub-/Kapazitätslogik, den Legacy-Planer und
die CLI-Grundfunktionen ab.

## Betriebshinweise

- SQLite im WAL-Modus; die Datei darf nicht auf einem Netzlaufwerk liegen.
- `dispatch.db` ist nicht eingecheckt.
- Die Abenddisposition arbeitet derzeit mit dem Legacy-Plan und korrigiert
  Kapazitäts- und Cutoff-Probleme manuell im Dispatch-Board.
