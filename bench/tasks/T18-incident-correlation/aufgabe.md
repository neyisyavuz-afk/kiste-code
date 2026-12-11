# T18 – IncidentLens: Störungen aus Logs, Alarmen und Statusmeldungen korrelieren

**Bereich:** Betrieb / Leitstelle · **Aufwand:** ca. 2–2,5 Stunden · **Stand:** 28.11.2026

## Kontext

Die Nordlicht Logistik GmbH betreibt sechs Hubs zwischen Hamburg und Hannover.
Die Leitstelle arbeitet heute mit drei getrennten Quellen:

- Sendungslogs aus dem TMS als JSONL,
- Alarmmeldungen der Telematik als JSON,
- Status-Updates aus der Sendungsverfolgung als JSON,
- dazu CSV-Exporte einzelner Hubs.

Bei einer Störung – etwa einer Fahrzeugpanne auf der A1 – liegen die
Informationen verstreut: Der Alarm kommt aus der Telematik, der Fahrer loggt
eine Panne, der Status der Sendung springt auf „delayed“, und am Ende kommt
die Zustellung. Der Schichtleiter kopiert diese Meldungen derzeit in eine
Excel-Tabelle und schätzt die Ursache. Bei der Übergabe zwischen Früh- und
Spätschicht gehen dadurch regelmäßig Zusammenhänge verloren. Besonders
ärgerlich waren im Oktober zwei Fälle, in denen ein Zollstau als
„Scanproblem“ und eine Hub-Sperrung als „Fahrzeugpanne“ klassifiziert wurde.

Wir brauchen ein kleines, nachvollziehbares Werkzeug, das die vorhandenen
Exporte einliest, Dubletten entfernt, zusammengehörige Meldungen zu einem
Vorfall mit Timeline bündelt und die wahrscheinliche Ursache transparent
kennzeichnet. Die Schichtleitung soll den Vorfall suchen, ansehen und für die
Übergabe als Markdown oder JSON exportieren können. Ein kleines
Schichtcockpit liest die Vorfälle später über HTTP.

## Auftrag

Baue das Python-Paket `incidentlens` als CLI und read-only HTTP-Dienst. Der
Start enthält nur das Scaffold; die Implementierung ist vollständig neu zu
schreiben.

### Rahmenbedingungen

- Python ≥ 3.11, ausschließlich Standardbibliothek.
- Persistenz in einer lokalen SQLite-Datei.
- Keine externen Dienste, keine Netzabhängigkeit außer dem lokalen HTTP-Server.
- Keine Authentifizierung, keine Schreib-API, kein Live-Tailing.
- Keine UI, daher auch keine `data-testid`s.
- Alle Zeitstempel werden als ISO-8601 akzeptiert (mit `Z`, Offset oder ohne
  Zeitzone = UTC) und intern auf UTC mit Sekundengenauigkeit und `Z`
  normalisiert.
- Beträge, Sendungs-IDs und dergleichen sind Freitext; es gibt keine
  Validierung gegen ein Stammdatensystem.

## CLI-Vertrag

```bash
python -m incidentlens init --store <pfad> [--json]
python -m incidentlens import --store <pfad> \
  [--logs <jsonl>]... [--alerts <json>]... [--status <json>]... [--csv <csv>]... \
  [--window-minutes <n>] [--strict] [--json]
python -m incidentlens incidents list --store <pfad> \
  [--severity <wert>] [--status <open|resolved>] [--shipment <id>] \
  [--route <id>] [--q <text>] [--json]
python -m incidentlens incidents show <incident-id> --store <pfad> [--json]
python -m incidentlens export --store <pfad> --format json|markdown --out <pfad|->
python -m incidentlens serve --store <pfad> [--host <host>] [--port <port>]
```

- `init` legt die SQLite-Struktur an und ist idempotent. Alle anderen Befehle
  verlangen eine initialisierte Datenbank (sonst Exit 2).
- `import` benötigt mindestens eine Eingabedatei (sonst Exit 2). Mehrere
  Dateien desselben Typs sind erlaubt.
- `--window-minutes` ist die Korrelationsfenstergröße in Minuten, Default 90,
  muss positiv sein. Wird sie bei einem späteren Import geändert, werden alle
  gespeicherten Events mit dem neuen Fenster neu korreliert.
- `--json` gibt genau ein JSON-Objekt auf stdout aus. Fehlermeldungen dürfen
  auf stderr stehen; ihr Wortlaut ist nicht Vertrag.
- Exit-Codes:
  - `0` Erfolg,
  - `2` ungültige Aufrufe, unlesbare/strukturell kaputte Dateien, nicht
    initialisierter Store, ungültige Filter, Strict-Abbruch,
  - `3` unbekannter Vorfall bei `incidents show`,
  - `1` unerwarteter interner Fehler.

## Eingabeformate

Jeder Datensatz wird zu einem normalisierten Event. Pflicht ist ein gültiger
Zeitstempel und mindestens eine Kennung aus `shipment_id`, `route_id` oder
`hub`; sonst ist der Datensatz ungültig.

### Logs (JSONL)

Eine JSON-Zeile pro Objekt, z. B.:

```json
{"ts":"2026-11-20T10:05:00Z","level":"ERROR","shipment_id":"SHP-1001","route_id":"R-17","hub":"Bremen","event":"breakdown","message":"Fahrzeugpanne auf der A1"}
```

Unterstützte Felder/Aliase:

- Zeit: `ts`, `timestamp`, `time`
- Schwere: `level`, `severity`
- Kennung: `shipment_id`, `shipment`; `route_id`, `route`; `hub`, `location`
- Art: `event`, `kind`, `type`
- Nachricht: `message`, `msg`, `description`, `text`
- optionale ID: `event_id`, `id`

Eine kaputte JSON-Zeile oder ein Objekt, das die Pflichtfelder nicht erfüllt,
wird als ungültig gezählt und übersprungen. Die Datei als Ganzes bleibt
lesbar; der Import läuft weiter, sofern nicht `--strict` gesetzt ist.

### Alarme (JSON)

Entweder ein Array oder ein Objekt mit `{"alerts": [...]}`:

```json
{"alerts":[
  {"id":"AL-1","ts":"2026-11-20T10:00:00Z","severity":"high",
   "alert_type":"vehicle_breakdown","shipment_id":"SHP-1001",
   "route_id":"R-17","hub":"Bremen","message":"LKW 17 liegengeblieben"}
]}
```

Unterstützte Aliase wie bei Logs; die Alarmart kommt aus `alert_type`,
`type`, `event` oder `kind`. Fehlt `severity`, gilt `medium`.

### Status (JSON)

Entweder ein Array oder ein Objekt mit `{"shipments": [...]}` (alternativ
`updates`):

```json
{"shipments":[
  {"shipment_id":"SHP-1001","route_id":"R-17","status":"delayed",
   "updated_at":"2026-11-20T10:20:00Z","hub":"Bremen",
   "message":"Verspätung +90 min"}
]}
```

`status` ist verpflichtend. Die Art des Events ist immer `status`. Die
Schwere ergibt sich aus dem Status (siehe unten), kann aber durch ein
explizites `severity`/`level` nur angehoben werden.

### CSV

Eine Kopfzeile mit mindestens `timestamp`. Unterstützte Spalten:
`timestamp,shipment_id,route_id,hub,kind,message,severity,status,event_id`.
Leere optionale Felder sind zulässig. Fehlt die Spalte `timestamp`, ist die
Datei strukturell ungültig (Exit 2). Einzelne Zeilen ohne gültigen Zeitstempel
oder ohne Kennung zählen als ungültig.

### Schwere-Normalisierung

Akzeptiert werden `critical/severe/fatal`, `high/error`, `medium/warning/warn`,
`low`, `info/notice/debug` (Groß-/Kleinschreibung egal). Ausgabe ist immer
einer von `info`, `low`, `medium`, `high`, `critical`. Fehlt bei Logs oder CSV
eine Angabe, gilt `info`; bei Alarmen `medium`, sofern nicht anders angegeben.

Für Statusmeldungen gilt zusätzlich:

| Status | abgeleitete Schwere |
|---|---|
| `failed` | `critical` |
| `delayed`, `exception`, `blocked` | `high` |
| `delivered`, `recovered`, `closed`, `resolved`, `ok` | `info` |
| alles andere | `low` |

## Dedupe

Jedes Event bekommt einen Fingerprint aus genau diesen Feldern:

```
timestamp | shipment_id | route_id | hub | kind | status | message
```

Die Quelle und eine mitgelieferte Event-ID gehören **nicht** zum Fingerprint.
Ein Event ist eine Dublette, wenn entweder sein Fingerprint oder seine
Event-ID bereits im Store existiert. Dubletten werden nicht eingefügt und im
Importzähler `duplicates` gemeldet. Dadurch kann derselbe Alarm aus zwei
Exporten oder derselbe Vorfall aus Log und CSV nur einmal ankommen.

Fehlt eine Event-ID, wird eine stabile ID aus dem Fingerprint erzeugt. Eine
mitgelieferte ID (`id`, `event_id`, `alert_id`) wird unverändert übernommen.
Bei der Timeline-Ausgabe ist `event_id` immer gesetzt.

## Import-Ergebnis

`import --json` liefert:

```json
{
  "imported": 9,
  "duplicates": 0,
  "invalid": 0,
  "events": 9,
  "window_minutes": 90
}
```

- `imported`: in diesem Lauf neu gespeicherte Events.
- `duplicates`: übersprungene Dubletten.
- `invalid`: Zeilen/Datensätze, die nicht normalisiert werden konnten,
  inklusive kaputter JSONL-Zeilen und strukturell ungültiger Einzelobjekte.
- `events`: Gesamtzahl der Events im Store nach dem Import.
- `window_minutes`: verwendetes Fenster.

Der Import ist atomar: Strukturell kaputte Dateien (kein gültiges JSON, falsche
Top-Level-Form, CSV ohne `timestamp`-Spalte) führen zu Exit 2 und **keiner**
Änderung. Einzelne ungültige Datensätze werden ohne `--strict` übersprungen und
gezählt; der Rest wird importiert. Mit `--strict` führt bereits ein ungültiger
Datensatz zu Exit 2 und keiner Änderung.

## Korrelation

Events werden nach folgendem Schlüssel gruppiert:

1. `shipment:<shipment_id>`, falls vorhanden,
2. sonst `route:<route_id>`,
3. sonst `hub:<hub>`.

**Seeds** eröffnen Vorfälle:

- Alarm (`alerts`) ab Schwere `medium`,
- Status (`status`) mit `delayed`, `failed`, `exception` oder `blocked`,
- Log oder CSV ab Schwere `high`.

Ein Vorfall ohne Seed wird nicht erzeugt.

Für jeden Schlüssel:

1. Events werden nach Zeitstempel, dann Event-ID sortiert.
2. Der erste Seed eröffnet einen Vorfall mit diesem Zeitstempel als Anker.
3. Ein weiterer Seed desselben Schlüssels gehört noch zum selben Vorfall,
   wenn sein Zeitstempel höchstens `window_minutes` nach dem Anker liegt.
   Sonst eröffnet er einen neuen Vorfall.
4. Jedes Nicht-Seed-Event gehört zu dem Vorfall seines Schlüssels, dessen
   Anker zeitlich am nächsten liegt, sofern der Abstand höchstens
   `window_minutes` beträgt. Sonst gehört es zu keinem Vorfall.
5. Seeds gehören immer zu ihrem eröffneten Vorfall.
6. Die Timeline enthält alle zugeordneten Events, aufsteigend nach Zeitstempel
   und Event-ID.

Ein Vorfall ist `resolved`, wenn in seiner Timeline ab dem Anker ein Event
mit Status `delivered`, `recovered`, `closed`, `resolved` oder `ok` liegt.
Sonst ist er `open`.

Incident-IDs haben die Form `INC-0001`, `INC-0002`, … und werden nach
`first_seen` aufsteigend vergeben. Sie bleiben bei einem erneuten Import
derselben Daten und nach einem Neustart stabil. `incidents list` sortiert
neueste zuerst (`first_seen` absteigend, dann ID).

## Ursachenklassifikation

Die Ursache wird aus `kind`, `message` und `status` aller Timeline-Events
ermittelt (case-insensitive Teilstring-Suche). Es gilt die erste passende
Regel in dieser Reihenfolge:

| Priorität | `root_cause` | Schlüsselwörter |
|---|---|---|
| 1 | `vehicle_breakdown` | `vehicle_breakdown`, `breakdown`, `panne`, `motorschaden`, `engine_failure`, `truck_defect` |
| 2 | `weather` | `weather`, `unwetter`, `sturm`, `storm`, `schnee`, `snow`, `hochwasser`, `flood`, `glatteis`, `fog`, `nebel` |
| 3 | `hub_disruption` | `hub_closed`, `hub_closure`, `hub_blocked`, `hub gesperrt`, `hub geschlossen`, `blocked hub`, `ramp_closed` |
| 4 | `customs_delay` | `customs`, `zoll`, `customs_hold`, `zollpruefung`, `zollprüfung` |
| 5 | `capacity_shortage` | `no_driver`, `driver_missing`, `fahrermangel`, `capacity`, `no_vehicle`, `kein fahrer`, `kein fahrzeug` |
| 6 | `customer_issue` | `customer_not_available`, `refused`, `annahme verweigert`, `address`, `adresse`, `nicht angetroffen`, `empfaenger nicht`, `empfänger nicht` |
| 7 | `scan_gap` | `scan_missing`, `missing_scan`, `no_scan`, `scan fehlt`, `scan gap`, `kein scan` |
| 8 | `unknown` | – |

Die Severity eines Vorfalls ist die höchste Event-Severity in seiner Timeline,
mit folgenden Mindestwerten:

- `vehicle_breakdown` mindestens `high`,
- `hub_disruption` mindestens `high`,
- `weather` mindestens `medium`.

## Vorfall-JSON

`incidents list --json` liefert `{"incidents": [ ... ]}`. Jeder Eintrag:

```json
{
  "incident_id": "INC-0003",
  "status": "resolved",
  "severity": "high",
  "root_cause": "vehicle_breakdown",
  "shipment_id": "SHP-1001",
  "route_id": "R-17",
  "hub": "Bremen",
  "first_seen": "2026-11-20T10:00:00Z",
  "last_seen": "2026-11-20T10:50:00Z",
  "event_count": 4,
  "title": "SHP-1001: vehicle_breakdown"
}
```

`incidents show` liefert dasselbe Objekt plus `timeline`. Jedes Timeline-Event:

```json
{
  "event_id": "AL-1",
  "source": "alerts",
  "timestamp": "2026-11-20T10:00:00Z",
  "kind": "vehicle_breakdown",
  "shipment_id": "SHP-1001",
  "route_id": "R-17",
  "hub": "Bremen",
  "severity": "high",
  "status": null,
  "message": "LKW 17 liegengeblieben"
}
```

`shipment_id`, `route_id`, `hub` und `status` dürfen `null` sein. `source` ist
einer von `logs`, `alerts`, `status`, `csv`.

### Filter und Suche

- `--severity` und `--status` filtern exakt; ungültige Werte sind Exit 2
  (bei der HTTP-API 400).
- `--shipment` und `--route` filtern exakt auf die Kopffelder.
- `--q` sucht case-insensitiv als Teilstring in Incident-ID, Titel, Ursache,
  Sendung, Route, Hub, Severity, Status sowie in `message`, `kind`, `source`
  und `status` aller Timeline-Events.
- Filter sind kombinierbar.

## Export

- `--format json` schreibt `{"incidents": [ ... ]}` mit vollständigen
  Incidents inklusive Timeline.
- `--format markdown` schreibt für jeden Vorfall eine Überschrift mit ID und
  Titel, die Metadaten Status, Severity, Root Cause, Shipment, Route, Hub,
  First/Last Seen, Eventanzahl und eine Timeline mit Zeitstempel, Quelle,
  Art, Schwere und Nachricht. Die genaue Formatierung ist frei, diese Inhalte
  müssen aber enthalten sein.
- `--out <datei>` schreibt die Datei und gibt auf stdout ein JSON-Objekt
  `{"exported": <n>, "format": "...", "path": "..."}` aus.
- `--out -` schreibt den Export direkt auf stdout (ohne Zusammenfassung).

## HTTP-API

`serve` startet einen read-only HTTP-Server auf `--host`/`--port` (Default
`127.0.0.1:8123`). Alle Antworten sind JSON mit
`Content-Type: application/json`.

| Methode/Pfad | Antwort |
|---|---|
| `GET /health` | `200 {"status":"ok"}` |
| `GET /api/incidents` | `200 {"incidents":[...]}` wie `incidents list` |
| `GET /api/incidents?severity=critical&status=open&shipment=...&route=...&q=...` | gefilterte Liste |
| `GET /api/incidents/<id>` | `200` vollständiger Incident inkl. Timeline |
| `GET /api/incidents/<id>/timeline` | `200 {"incident_id":"...","timeline":[...]}` |
| unbekannter Pfad oder unbekannte ID | `404 {"error":...}` |
| ungültiger `severity`/`status`-Filter | `400 {"error":...}` |
| andere Methoden als GET | `405 {"error":...}` |

Die API liest denselben Store wie die CLI. Ein Neustart des Servers darf keine
Daten verlieren.

## Abnahmekriterien

- `init` ist idempotent; `import` liest alle vier Quellen, normalisiert
  Zeitstempel und Schwere und liefert die oben genannten Zähler.
- Wiederholter Import derselben oder überlappender Daten erzeugt keine
  doppelten Events und keine doppelten Timeline-Einträge.
- Events desselben Shipments/Route/Hubs werden im Zeitfenster zu genau einem
  Vorfall mit sortierter Timeline gebündelt; Seeds außerhalb des Fensters
  erzeugen einen neuen Vorfall.
- Ursache und Severity folgen den transparenten Regeln; die Priorität ist
  korrekt (z. B. Panne vor Scanproblem).
- Status `delivered`/`recovered`/… markiert einen Vorfall als `resolved`.
- Suche und Filter liefern die erwarteten Vorfälle, auch über Nachrichten in
  der Timeline.
- JSON- und Markdown-Export enthalten die vollständigen Vorfälle; `--out -`
  gibt den Export auf stdout aus.
- Die HTTP-Endpunkte liefern die oben genannten Statuscodes und Daten.
- Persistenz: Ein neuer Prozess auf demselben Store sieht dieselben Vorfälle
  und IDs.
- Ungültige Einzelzeilen werden gezählt und übersprungen; strukturell kaputte
  Dateien und `--strict` lassen den Store unverändert.
- Die Implementierung nutzt nur die Python-Standardbibliothek und ist mit
  Python 3.11+ lauffähig; eigene Tests sind vorhanden.
