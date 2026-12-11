# Ticket: Track & Trace Service für Nordlicht Logistik

**Projekt:** `tracktrace` (Greenfield, Kundenservice + Disposition)
**Typ:** Backend + Frontend + CLI
**Aufwand:** ca. 1,5–2,5 Stunden

## Hintergrund

Der Kundenservice bekommt täglich Fragen der Form „Wo ist meine Sendung?“.
Bisher ruft das Team dafür die Disposition an, die im Dispatch-Board nach dem
letzten Scan sucht. Das kostet beide Seiten Zeit und führt zu widersprüchlichen
Aussagen, weil Scans aus verschiedenen Hub-Systemen kommen.

Wir bauen deshalb einen kleinen internen Track-&-Trace-Dienst. Ereignisse
werden über eine HTTP-API eingespeist, in einer lokalen SQLite-Datei
persistiert und im Browser als Timeline dargestellt. Ein CLI-Import holt
nachgeladene JSONL-Ereignisse aus den Hub-Systemen nach. Der Dienst muss ohne
externe Laufzeitabhängigkeiten auskommen; erlaubt ist nur die
Python-Standardbibliothek (pytest und Playwright sind nur Testwerkzeuge).

Das Repository enthält bisher nur den Produktbrief, `pyproject.toml` und das
leere Paket `tracktrace/`. Die vollständige Implementierung ist Teil des
Auftrags.

## Betrieb

```bash
python -m tracktrace --host 127.0.0.1 --port 8080 --data tracktrace.db
```

`--data` ist der Pfad zur SQLite-Datei; sie wird bei Bedarf angelegt. Der
Dienst muss nach einem Neustart mit derselben Datei alle Sendungen und
Ereignisse unverändert lesen. Die HTML-Seiten und die API laufen auf demselben
Port. Die Assets werden unter `/static/app.css` und `/static/app.js`
ausgeliefert.

## Ereignisse und Status

Ein Ereignis hat folgende Felder:

```json
{
  "event_id": "evt-1001",
  "shipment_id": "SHP-2026-0001",
  "type": "picked_up",
  "timestamp": "2026-12-02T07:40:00Z",
  "hub": "HAM",
  "note": "Abholung erfolgt"
}
```

`event_id`, `shipment_id`, `type` und `timestamp` sind Pflicht und nicht leer.
`hub` und `note` sind optional; wenn sie angegeben werden, müssen sie Strings
sein. Fehlende Werte werden als `null` geführt.
Zeitstempel sind ISO 8601 **mit Zeitzone** (`Z` oder Offset) und werden auf UTC
normalisiert. Erlaubte Typen und der daraus abgeleitete Status:

| `type` | Status |
| --- | --- |
| `registered` | `registered` |
| `picked_up` | `picked_up` |
| `departed` | `in_transit` |
| `arrived` | `at_hub` |
| `out_for_delivery` | `out_for_delivery` |
| `delivered` | `delivered` |
| `delayed` | `delayed` |
| `exception` | `exception` |

Der aktuelle Status ist der Status des **jüngsten Ereignisses nach
`timestamp`**. Bei identischem Zeitstempel gewinnt das zuletzt aufgenommene
Ereignis. Die Historie wird nach `timestamp` aufsteigend sortiert, bei
Gleichstand nach Aufnahmezeit.

Die ETA wird aus dem jüngsten Ereignis berechnet:

| jüngstes Ereignis | ETA |
| --- | --- |
| `delivered` | Zeitstempel des Ereignisses |
| `out_for_delivery` | Zeitstempel + 2 Stunden |
| `arrived` | Zeitstempel + 24 Stunden |
| `picked_up`, `departed` | Zeitstempel + 48 Stunden |
| `registered`, `delayed`, `exception` | Zeitstempel + 72 Stunden |

Die Ausgabe ist UTC im Format `YYYY-MM-DDTHH:MM:SSZ`.

## HTTP-API

### `POST /api/events`

- Erstes gültiges Ereignis: **201** und
  `{"event_id": "...", "shipment_id": "...", "duplicate": false}`.
- `registered` legt die Sendung an, falls sie noch nicht existiert; ein
  weiteres `registered` für dieselbe Sendung ist ein normales Ereignis.
- Ein Ereignis eines anderen Typs für eine unbekannte Sendung wird mit **404**
  und `{"error": "unknown_shipment"}` abgelehnt.
- Derselbe `event_id` mit **identischem** fachlichem Inhalt (nach
  UTC-Normalisierung des Zeitstempels) liefert **200** und
  `{"duplicate": true}`; es wird kein zweites Ereignis gespeichert.
- Derselbe `event_id` mit abweichendem Inhalt liefert **409** und
  `{"error": "event_id_conflict"}`; das ursprüngliche Ereignis bleibt erhalten.
- Ungültiges JSON, fehlende Pflichtfelder, unbekannte Typen oder Zeitstempel
  ohne Zeitzone liefern **400** und `{"error": "invalid_event"}`. Ein
  zusätzliches `detail` ist erlaubt.

### `GET /api/shipments/<id>`

Liefert **200** mit:

```json
{
  "shipment_id": "SHP-2026-0001",
  "status": "in_transit",
  "eta": "2026-12-04T07:40:00Z",
  "last_event": {"event_id": "...", "shipment_id": "...", "type": "...",
                 "timestamp": "...", "hub": "HAM", "note": null},
  "events": [
    {"event_id": "...", "shipment_id": "...", "type": "registered",
     "timestamp": "...", "hub": "HAM", "note": null}
  ]
}
```

`events` ist die vollständige Historie in der oben definierten Reihenfolge;
`last_event` ist ihr letzter Eintrag. `hub` und `note` sind immer vorhanden,
bei fehlenden Werten `null`. Unbekannte Sendungen liefern **404** und
`{"error": "unknown_shipment"}`.

### `GET /api/shipments?status=&q=`

- `status` filtert exakt auf den aktuellen Status. Ohne Parameter oder mit
  leerem Wert werden alle Sendungen geliefert; ein unbekannter Status liefert
  **400** und `{"error": "invalid_status"}`.
- `q` sucht ohne Beachtung der Groß-/Kleinschreibung als Teilstring in der
  `shipment_id` und in den `hub`-Codes aller Ereignisse der Sendung. Beide
  Filter sind kombinierbar.
- Antwort: `{"shipments": [...], "count": N}`. Jeder Eintrag enthält
  `shipment_id`, `status`, `eta` und `last_event` (wie oben, ohne `events`).
  Sortierung nach `shipment_id` aufsteigend. Leere Trefferlisten sind gültig.

## Weboberfläche

### Übersicht `/`

Die Seite zeigt alle Sendungen und hat diese `data-testid`s:

- `search-input` – Suchfeld für `q`,
- `status-filter` – Auswahlfeld mit allen Statuswerten plus leerem „alle“,
- `search-button` – löst die Suche aus (Enter im Suchfeld ebenfalls),
- `shipment-list` – Container der Treffer,
- `shipment-row` – je Sendung ein Link auf `/track/<id>` mit
  `data-shipment-id`,
- `status-badge` – je Zeile der Statuscode als Text,
- `empty-state` – sichtbar, wenn die Suche keine Treffer liefert,
- `error-state` – vorhanden und normalerweise verborgen; bei einem
  fehlgeschlagenen API-Aufruf sichtbar.

Die Suche arbeitet ohne vollständigen Seitenwechsel über die API; die
Ergebnisliste wird im Browser aktualisiert. Ein Klick auf eine Zeile öffnet die
Detailseite.

### Detail `/track/<id>`

Server- oder clientseitig gerendert, aber mit diesen `data-testid`s:

- `track-page` – Container der Seite,
- `shipment-id` – Sendungsnummer,
- `status-badge` – aktueller Statuscode als Text,
- `eta` – ETA im oben definierten Format,
- `timeline` – Container der Ereignisse,
- `event-item` – je Ereignis, **neuestes zuerst**,
- `event-type`, `event-time`, `event-hub` – Typ, Zeitstempel und Hub des
  jeweiligen Ereignisses (`event-hub` darf bei fehlendem Hub leer sein).

Für unbekannte Sendungen liefert `/track/<id>` **404** und eine HTML-Seite mit
`data-testid="not-found"` (kein Stacktrace). Die Übersichtsseite muss auch bei
leerer Datenbank laden und dann `empty-state` sichtbar zeigen.

## CLI-Import

```bash
python -m tracktrace import FILE.jsonl --data tracktrace.db
```

Jede nicht-leere Zeile ist ein Ereignisobjekt im oben definierten Format. Die
Zeilen werden in Dateireihenfolge verarbeitet; eine Sendung muss also vor
ihren Folgeereignissen registriert werden. Importiert wird atomar: Ist eine
Zeile ungültig, eine Sendung unbekannt oder ein `event_id` widersprüchlich,
wird nichts geschrieben, der Exit-Code ist 2 und `stderr` enthält eine Meldung.

Bei Erfolg gibt der Befehl genau diese JSON-Zusammenfassung auf stdout aus:

```json
{"imported": 3, "duplicates": 0, "errors": 0}
```

Ein erneuter Import derselben Datei ist idempotent: identische Ereignisse
zählen als `duplicates` und werden nicht doppelt gespeichert. Der Exit-Code ist
dann 0. Die importierten Ereignisse müssen sofort über API und UI sichtbar
sein, wenn beide auf dieselbe `--data`-Datei zeigen.

## Abnahmekriterien

- API, Persistenz und Neustart, Idempotenz, Konflikt- und Fehlerfälle
  entsprechen dem Vertrag.
- Statusableitung und ETA-Regel stimmen für alle Ereignistypen, auch bei
  nichtsynchroner Aufnahme-Reihenfolge.
- Suche und Statusfilter funktionieren einzeln und kombiniert.
- Die Übersichts- und Detailseiten enthalten die vereinbarten Testids,
  Zustände und die Ereignis-Timeline; die Assets werden ausgeliefert.
- Der JSONL-Import ist atomar, idempotent und liefert die vereinbarte
  Zusammenfassung.
- Nur Python-Standardbibliothek zur Laufzeit; keine externen Pakete, keine
  Secrets, keine echten Kundendaten.
