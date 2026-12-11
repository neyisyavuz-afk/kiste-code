# Ticket: Tagesdisposition verdichtet LTL-Sendungen zu belastbaren Touren

**Projekt:** `dispatch` (Nordlicht Logistik, LTL-Disposition)
**Typ:** Feature + Persistenz + CLI
**Aufwand:** ca. 1,5–2,5 Stunden

## Hintergrund

Die Abenddisposition plant die LTL-Sendungen für den nächsten Betriebstag
derzeit mit dem alten `plan`-Befehl. Der gruppiert Sendungen nur nach Zielhub
und hängt sie an die erste Abfahrt. Kapazität, Annahmeschluss am Zielhub und
die Bereitstellungszeit der Sendung werden nicht geprüft. Die Disponenten
korrigieren das Ergebnis jeden Abend von Hand im Dispatch-Board; dabei kommt es
regelmäßig zu überladenen Touren und zu Sendungen, die am Zielhub nach
Annahmeschluss eintreffen. Außerdem geht die manuelle Korrektur bei einem
Neustart verloren, weil der alte Plan nicht gespeichert wird.

Wir brauchen für den Tageslauf eine deterministische Verdichtung, die alle
Sendungen entweder einer Tour zuordnet oder mit einer nachvollziehbaren
Begründung offen lässt. Der Plan muss im SQLite-Bestand liegen bleiben und über
die CLI erklärbar sein. Die Stammdaten und die vorhandenen Befehle bleiben
erhalten; die bestehenden sichtbaren Tests sollen weiterlaufen.

## Verbindliche Dispositionsregel

Geplant wird für einen Betriebstag `D` (Format `YYYY-MM-DD`). Eine Sendung ist
**planbar**, wenn ihr Status `ready` ist und ihr `ready_at` auf `D` fällt.
Andere Status und andere Tage werden weder zugeordnet noch als offen gemeldet.

Jede Route ist eine planmäßige Tagesabfahrt zwischen zwei Hubs. Für eine
Sendung kommen nur Routen mit passendem `origin` und `destination` infrage. Eine
Route ist für die Sendung nur zulässig, wenn **alle** Bedingungen erfüllt sind:

1. Die Abfahrt liegt am oder nach `ready_at` (gleiche Minute ist zulässig).
2. Die Ankunft (`depart_at + duration_min`) liegt am oder vor `due_at`.
3. Die Ankunft liegt am oder vor dem `cutoff` des Zielhubs. Maßgeblich ist der
   Kalendertag der Ankunft.
4. Nach der Zuordnung bleiben sowohl Gewichts- als auch Volumenkapazität der
   Tour eingehalten. Beide Grenzen gelten gleichzeitig.

Die Sendungen werden in dieser Reihenfolge verarbeitet:

1. `priority` aufsteigend (1 = Express, 2 = Standard, 3 = Economy),
2. `due_at` aufsteigend,
3. `id` aufsteigend.

Jede Sendung wird der **frühesten zulässigen Abfahrt** ihrer Lane zugeordnet,
die noch genug Restkapazität hat. Gibt es mehrere Routen mit derselben
Abfahrtszeit, entscheidet `route_id` lexikografisch. Eine spätere Abfahrt darf
gewählt werden, wenn die frühere wegen Kapazität nicht mehr passt.

Es entstehen nur Touren mit mindestens einer Sendung. Die Tour-ID ist stabil
und lautet `T-<YYYYMMDD>-<route_id>`, zum Beispiel
`T-20261203-R-HAM-BER-1`. Eine Tour übernimmt `depart_at`, `arrive_at`,
`origin`, `destination` und die Kapazitäten ihrer Route; `weight_kg` und
`volume_m3` sind die Summen der zugeordneten Sendungen.

Kann eine Sendung nicht zugeordnet werden, bekommt sie **genau einen** dieser
Gründe. Bei mehreren zutreffenden Gründen gilt diese Reihenfolge:

- `no_route` – keine Route auf der Lane,
- `not_ready` – keine Route fährt nach `ready_at` ab,
- `hub_cutoff` – keine rechtzeitige Abfahrt erreicht den Zielhub vor Cutoff,
- `due_at` – keine dieser Abfahrten erreicht die Sendung rechtzeitig,
- `capacity` – eine zulässige Abfahrt existiert, aber keine Tour hat mehr
  genug Gewichts- oder Volumenkapazität.

Die Disposition darf die Sendungsdaten nicht verändern. Insbesondere bleiben
`status`, Gewicht, Volumen und alle anderen Felder der Stammdaten unverändert;
die Zuordnung lebt ausschließlich im Plan.

## Öffentliche Python-API

Die vorhandenen Modelle und `DispatchStore` bleiben kompatibel. Ergänzt werden:

- `dispatch.build_plan(store, plan_date) -> Plan` (auch als
  `from dispatch import build_plan`). `plan_date` ist ein `datetime.date` oder
  ein ISO-String. Die Funktion berechnet den Plan, schreibt ihn aber noch nicht.
- `Plan` mit `date`, `tours`, `unassigned`, `to_dict()` und
  `assigned_shipment_ids()`.
- `PlannedTour` mit `tour_id`, `route_id`, `origin`, `destination`,
  `depart_at`, `arrive_at`, `capacity_kg`, `capacity_m3`, `weight_kg`,
  `volume_m3`, `shipment_ids`.
- `UnassignedShipment` mit `shipment_id` und `reason`.
- `DispatchStore.save_plan(plan)`, `load_plan(plan_date) -> Plan | None`,
  `load_tour(tour_id) -> PlannedTour | None` und
  `plan_counts(plan_date) -> {"plans", "tours", "assignments"}`.
  `plans` ist die Anzahl der gespeicherten Tagesplan-Einträge, `tours` die Zahl
  der Touren und `assignments` die Zahl **aller** Sendungszeilen des Plans –
  zugeordnete und offene Sendungen zusammengezählt.

`save_plan` speichert den Tagesplan atomar. Erneutes Speichern desselben Plans
für denselben Tag darf keine doppelten Pläne, Touren oder Zuordnungen erzeugen.
Wird für denselben Tag ein neuer Plan gespeichert, ersetzt er den alten
vollständig; `plan_counts` zählt danach nur noch den neuen Stand (genau ein
Plan-Eintrag pro Tag). Die Sendungs-Stammdaten bleiben unberührt.

`Plan.to_dict()` liefert genau diese Form:

```json
{
  "date": "2026-12-03",
  "tours": [
    {
      "tour_id": "T-20261203-R-HAM-BER-1",
      "route_id": "R-HAM-BER-1",
      "origin": "HAM",
      "destination": "BER",
      "depart_at": "2026-12-03T05:30",
      "arrive_at": "2026-12-03T09:00",
      "capacity_kg": 12000,
      "capacity_m3": 40.0,
      "weight_kg": 3250,
      "volume_m3": 11.7,
      "shipment_ids": ["SHP-260302", "SHP-260301"]
    }
  ],
  "unassigned": [
    {"shipment_id": "SHP-260315", "reason": "no_route"}
  ]
}
```

`shipment_ids` steht in Zuweisungsreihenfolge, `tours` ist nach Abfahrt und
Tour-ID sortiert, `unassigned` nach Sendungs-ID.

## CLI

Der globale Schalter `--db PATH` bleibt vor dem Unterbefehl. Neu bzw. geändert:

```bash
python -m dispatch --db dispatch.db plan --date 2026-12-03 --json
python -m dispatch --db dispatch.db explain T-20261203-R-HAM-BER-1 --json
python -m dispatch --db dispatch.db unassigned --date 2026-12-03 --json
```

- `plan` berechnet den Plan **und speichert ihn**, bevor die JSON-Ausgabe
  erfolgt. Die Ausgabe entspricht `Plan.to_dict()`.
- `explain TOUR` liest die gespeicherte Tour und liefert
  `{"tour": {...}, "shipments": [...]}`. Jeder Eintrag in `shipments` enthält
  `shipment_id`, `customer`, `origin`, `destination`, `weight_kg`,
  `volume_m3`, `priority`, `ready_at`, `due_at` und `reason` mit dem Wert
  `assigned`. Die Reihenfolge entspricht `shipment_ids` der Tour.
- `unassigned --date` liest den gespeicherten Plan und liefert
  `{"date": "...", "unassigned": [{"shipment_id": "...", "reason": "..."}]}`.
- Ein ungültiges Datum, eine unbekannte Tour, ein fehlender gespeicherter Plan
  sowie ungültige Importdaten führen zu Exit-Code 2 und einer Meldung auf
  `stderr`. Fachliche JSON-Fehlerausgaben sind nicht vorgeschrieben.
- Der vorhandene `import`-Befehl bleibt atomar: Ungültige Daten dürfen keinen
  Teilimport hinterlassen.

## Validierung

Die vorhandenen Modellprüfungen gelten weiter: IDs und Kunden sind nicht leer,
Gewicht und Volumen sind positiv, `priority` ist 1–3, `status` ist einer der
bekannten Werte, `due_at` liegt nach `ready_at`. Verstöße lösen
`dispatch.ValidationError` aus. Beim Import wird zuerst das gesamte Bundle
validiert; erst danach wird geschrieben.

## Abnahmekriterien

- Die Dispositionsregel gilt für mehrere Lanes, mehrere Abfahrten pro Lane und
  gemischte Prioritäten; Gewichts- und Volumengrenzen werden nie überschritten.
- Bereitstellungszeit, Fälligkeit und Hub-Cutoff werden pro Route geprüft; die
  Grenzwerte sind inklusiv.
- Jede planbare Sendung ist genau einmal entweder einer Tour zugeordnet oder
  mit einem der fünf Gründe offen; die Reihenfolge ist deterministisch.
- Der Plan ist idempotent speicherbar, über Neustarts lesbar und ersetzt bei
  einer Neuplanung den alten Tagesplan.
- Die Sendungs-Stammdaten bleiben unverändert; `explain` und `unassigned`
  liefern die gespeicherten Begründungen.
- Die CLI-Fehlerpfade liefern Exit-Code 2; ungültige Daten werden abgelehnt.
- Nur Python-Standardbibliothek, keine neuen Laufzeitabhängigkeiten. Die
  sichtbaren Tests bleiben grün; neue Tests decken die Dispositionsregel ab.
