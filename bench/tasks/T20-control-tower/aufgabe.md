# T20 — Control Tower: Sendungen, Ausnahmen und Leitstellen-UI

## Kontext

Die Leitstelle von Nordlicht Logistik arbeitet heute mit drei getrennten
Listen: einem CSV-Export aus dem TMS, einer Excel-Ausnahmeliste und einer
manuell gepflegten Statusübersicht. Im Morgenmeeting stehen deshalb
unterschiedliche Zahlen; Ausnahmen bleiben liegen, weil niemand sieht, wer
sie schon quittiert hat. Die Disposition braucht eine einzige, verlässliche
Sicht auf den Schreibtisch.

Das Repository enthält bisher nur den Produktbrief im `README.md`, ein
minimales `pyproject.toml` und das leere Paket `controltower/`. Baue daraus
den ersten lauffähigen Control Tower: Persistenz, CSV-Import, HTTP-API, CLI
und eine schlanke Web-Oberfläche. Es gibt keine Altlasten und keine
vorgegebenen internen Strukturen.

## Rahmenbedingungen

- Python 3.11+, ausschließlich Standardbibliothek; keine Laufzeit-
  abhängigkeiten, kein Build-Schritt, kein `npm`.
- Ein Prozess, eine lokale SQLite-Datei. Der Pfad kommt immer über `--db`.
  Die Anwendung legt Schema und Datei bei Bedarf an.
- Die Oberfläche wird von demselben Prozess unter `/` ausgeliefert. Die
  API liegt unter `/api/...`. Kein Login, keine externen Dienste.
- CSV-Dateien sind UTF-8, optional mit BOM, Komma-getrennt, mit
  Kopfzeile. Zeitstempel sind ISO 8601; ein abschließendes `Z` ist erlaubt.
- Alle Daten müssen einen Neustart des Prozesses überleben.
- `README.md` und `pyproject.toml` dürfen ergänzt werden. Die Anwendung muss
  aus dem Projektwurzelverzeichnis ohne Installation startbar sein.

## CLI-Vertrag

```text
python -m controltower serve --db PATH [--host 127.0.0.1] [--port 8080]
python -m controltower import --db PATH [--shipments FILE] [--exceptions FILE]
python -m controltower export --db PATH --what shipments|exceptions \
       --format json|csv [--output FILE]
```

### `import`

- Mindestens eine der beiden Dateien muss angegeben sein. Sendungen werden
  vor Ausnahmen verarbeitet, auch wenn die Optionen anders stehen.
- Ausgabe: **genau eine** JSON-Zeile auf stdout, danach nichts weiter:

```json
{
  "shipments": {"imported": 23, "updated": 0, "skipped": 0, "errors": []},
  "exceptions": {"imported": 4, "updated": 0, "skipped": 0, "errors": []}
}
```

  Beide Schlüssel sind immer vorhanden; für eine nicht angegebene Datei
  stehen dort Nullen. `errors` ist eine Liste aus `{"line": <int>,
  "reason": "<text>"}`. Der Wortlaut der Gründe ist frei.
- `imported` zählt neu angelegte, `updated` bereits vorhandene IDs
  (Upsert). Ein erneuter Import derselben Datei erzeugt keine Duplikate.
- Ungültige Zeilen werden übersprungen, gezählt und in `errors` genannt;
  gültige Zeilen derselben Datei werden trotzdem importiert. Exit-Code 0.
- Fehlende Datei, fehlende Pflichtspalte oder eine nicht lesbare Kopfzeile:
  Exit-Code 2, keine Erfolgsausgabe auf stdout.
- Ohne `--shipments`/`--exceptions`: Exit-Code 2.

Pflichtspalten und Reihenfolge der Export-Kopfzeilen:

```text
shipments:  id,customer,origin,destination,weight_kg,volume_m3,ready_at,due_at,priority,status
exceptions: id,shipment_id,kind,severity,message,created_at,status
```

Beim Import dürfen die Pflichtspalten in beliebiger Reihenfolge stehen;
zusätzliche Spalten werden ignoriert. Es fehlt keine Pflichtspalte.

Validierung je Zeile:

- `id`, `customer`, `origin`, `destination` nicht leer.
- `weight_kg`, `volume_m3`: endliche, nicht negative Dezimalzahlen.
- `ready_at`, `due_at`, `created_at`: gültige ISO-8601-Zeitstempel.
- `priority`: `low`, `normal`, `high`, `critical`.
- Sendungs-`status`: `planned`, `in_transit`, `delayed`, `delivered`.
- Ausnahme-`severity`: `low`, `medium`, `high`, `critical`.
- Ausnahme-`status`: `open`, `acknowledged`, `resolved`.
- `shipment_id` einer Ausnahme muss existieren (auch direkt nach dem
  Sendungsimport derselben Transaktion); sonst wird die Zeile übersprungen.
- `kind` und `message` einer Ausnahme sind nicht leer.

Beim Anlegen einer Sendung entsteht ein Timeline-Event mit `kind =
"imported"`, beim Anlegen einer Ausnahme eines mit `kind =
"exception_imported"`. Weitere Events beim Update sind erlaubt.

### `export`

- `--output` schreibt die Datei und lässt stdout leer. Ohne `--output` geht
  der Inhalt nach stdout.
- JSON: `{"items": [...]}` mit allen Datensätzen, sortiert nach `id`.
- CSV: exakt die obigen Kopfzeilen, UTF-8, Zeilen mit `\n`.
- `--what` und `--format` werden über die CLI-Optionen validiert.

## HTTP-API

Alle Antworten sind UTF-8-JSON, sofern nicht CSV. Fehler haben die Form
`{"error": "<text>"}` mit passendem Statuscode; der Wortlaut ist frei.

### `GET /api/health`

`200 {"status": "ok"}`.

### `GET /api/shipments`

Query-Parameter:

| Parameter | Default | Bedeutung |
| --- | --- | --- |
| `q` | leer | case-insensitive Teilstring in `id`, `customer`, `origin`, `destination` |
| `status` | alle | exakt ein Sendungsstatus |
| `priority` | alle | exakt eine Priorität |
| `page` | `1` | 1-basiert, muss ≥ 1 sein |
| `page_size` | `20` | 1–100 |
| `sort` | `due_at` | `due_at`, `weight_kg` oder `id` |
| `order` | `asc` | `asc` oder `desc` |

Antwort:

```json
{"items": [<shipment>], "total": 23, "page": 1, "page_size": 20}
```

- Ein `<shipment>` enthält genau die zehn Sendungsfelder aus der
  CSV-Kopfzeile; `weight_kg` und `volume_m3` sind JSON-Zahlen, der Rest
  Strings.
- `total` ist die Trefferzahl vor der Pagination. Eine Seite hinter dem Ende
  liefert `items: []` und den unveränderten `total`.
- Unbekannter `status`/`priority`, `page < 1`, `page_size` außerhalb 1–100,
  unbekanntes `sort` oder `order`: `400`.
- Sortierung ist deterministisch; bei Gleichstand wird nach `id` aufsteigend
  sortiert.

### `GET /api/shipments/<id>`

`200` mit allen Sendungsfeldern und zusätzlich `"exceptions"`: eine Liste
der Ausnahmen dieser Sendung. Unbekannte ID: `404`.

### `GET /api/shipments/<id>/timeline`

`200 {"items": [<event>]}` in aufsteigender Event-Reihenfolge. Ein Event hat
`id` (Integer), `shipment_id`, `kind`, `message`, `created_at`. Unbekannte
Sendung: `404`.

### `GET /api/kpis`

```json
{
  "total_shipments": 23,
  "shipments_by_status": {
    "planned": 9, "in_transit": 7, "delayed": 3, "delivered": 4
  },
  "delayed_shipments": 3,
  "total_weight_kg": 40123.5,
  "open_exceptions": 2,
  "critical_open_exceptions": 1
}
```

- `shipments_by_status` enthält immer alle vier Status, auch mit 0.
- `delayed_shipments` ist die Anzahl mit Status `delayed`.
- `total_weight_kg` ist die Summe aller `weight_kg`, auf zwei Nachkommastellen
  gerundet.
- `open_exceptions` zählt ausschließlich Ausnahmen mit Status `open`
  (quittierte gelten nicht mehr als offen).
- `critical_open_exceptions` zählt Ausnahmen mit `severity = "critical"` und
  Status `open`.

### `GET /api/exceptions`

Filter `status`, `severity`, `shipment_id` (jeweils optional, exakt).
Antwort `{"items": [<exception>], "total": N}`. Ein `<exception>` enthält
genau die sieben Felder aus der Ausnahme-Kopfzeile. Unbekannter Status oder
unbekannte Severity: `400`.

### `POST /api/exceptions/<id>/acknowledge`

- Status `open` → `acknowledged`; Antwort `200 {"item": <exception>}`.
- Bereits `acknowledged` oder `resolved`: unverändert, ebenfalls `200`.
  Der Aufruf ist idempotent und erzeugt keinen zweiten Übergang.
- Beim Übergang entsteht ein Timeline-Event `exception_acknowledged`.
- Unbekannte ID: `404`.

### `POST /api/exceptions/bulk`

Body:

```json
{"action": "acknowledge", "ids": ["EXC-1", "EXC-2"]}
```

oder `"action": "resolve"`.

- `acknowledge` setzt `open` → `acknowledged`.
- `resolve` setzt `open` oder `acknowledged` → `resolved`.
- Antwort `200 {"updated": N, "items": [<exception>, ...]}`. `updated`
  zählt nur tatsächliche Statuswechsel. `items` enthält die gefundenen
  Ausnahmen in der Reihenfolge der Anfrage; Duplikate und unbekannte IDs
  werden ignoriert.
- Pro Wechsel entsteht `exception_acknowledged` bzw.
  `exception_resolved` in der Timeline der zugehörigen Sendung.
- Leere `ids`, falsches `action` oder ein Nicht-Array: `400`.

### Export

`GET /api/export/shipments?format=json|csv` und
`GET /api/export/exceptions?format=json|csv`.

- `format` ist optional und defaultet auf `json`.
- JSON: `{"items": [...]}` wie beim CLI-Export.
- CSV: exakte Kopfzeile wie oben, Content-Type `text/csv`.
- Anderes Format: `400`.

## Web-Oberfläche

`GET /` liefert die Anwendung. Sie lädt ihre Daten über die API. Die
folgenden `data-testid`-Werte und Interaktionen sind Vertrag:

| Test-ID | Bedeutung |
| --- | --- |
| `kpi-total` | Zahl der Sendungen |
| `kpi-delayed` | Zahl der verzögerten Sendungen |
| `kpi-open-exceptions` | Zahl offener Ausnahmen |
| `kpi-critical-exceptions` | Zahl kritisch offener Ausnahmen |
| `shipment-search` | Suchfeld |
| `filter-status` | Select mit den vier Statuswerten |
| `filter-priority` | Select mit den vier Prioritäten |
| `filter-apply` | wendet Suche und Filter an, springt auf Seite 1 |
| `shipments-table` | Tabelle der Sendungen |
| `shipment-row` | jede Tabellenzeile; zusätzlich `data-shipment-id="<id>"` |
| `pagination-prev` / `pagination-next` | Blättern |
| `shipment-detail` | Detail-Drawer; initial unsichtbar |
| `detail-id`, `detail-customer`, `detail-origin`, `detail-destination`, `detail-weight`, `detail-due-at`, `detail-priority`, `detail-status` | Detailfelder |
| `detail-timeline` | Timeline im Drawer; Einträge mit `timeline-event` |
| `detail-close` | schließt den Drawer |
| `exception-list` | Liste aller Ausnahmen |
| `exception-item` | Ausnahme-Eintrag; zusätzlich `data-exception-id="<id>"` |
| `exception-status` | Text ist der API-Status (`open`, `acknowledged`, `resolved`) |
| `exception-ack` | Quittieren-Button, nur bei `open`; zusätzlich `data-exception-id` |
| `empty-state` | sichtbar, wenn die Sendungsabfrage 0 Treffer hat |
| `error-state` | sichtbar mit nicht-leerem Text, wenn die Sendungsabfrage fehlschlägt |

Verhalten:

- Startansicht: alle Sendungen, Seitengröße 20, KPIs und Ausnahmen geladen.
- `filter-apply` übernimmt Suchtext, Status und Priorität und lädt die
  Sendungsliste neu (serverseitig oder clientseitig, frei).
- Klick auf eine Sendungszeile öffnet den Drawer und zeigt die Sendungsfelder
  sowie mindestens die Timeline-Einträge.
- `detail-close` blendet den Drawer aus.
- Klick auf `exception-ack` quittiert die Ausnahme und aktualisiert
  Ausnahmenliste und KPI, ohne die Seite neu zu laden.
- `pagination-next` zeigt die nächste Seite der aktuellen Trefferliste.
- `empty-state` und `error-state` sind im Normalzustand unsichtbar.
- Die Oberfläche muss ohne externe CDNs, Build-Schritt oder `npm` laufen.

## Persistenz

- Schema und Daten liegen in der übergebenen SQLite-Datei.
- Ein Neustart mit derselben Datei liefert dieselben Sendungen, Ausnahmen,
  Timeline-Events und Statusänderungen.
- Zwei Prozesse auf derselben Datei müssen nicht parallel schreiben können;
  ein laufender Server und ein CLI-Import nacheinander genügen.

## Abnahmekriterien

- Frisches Projekt startet mit `python -m controltower serve --db ...` und
  liefert die UI unter `/`.
- CSV-Import verarbeitet gültige Dateien, überspringt ungültige Zeilen,
  ist idempotent und meldet die Zusammenfassung wie oben.
- API filtert, sucht, paginiert, sortiert, liefert KPIs, Details, Timeline,
  quittiert einzeln und im Bulk und exportiert JSON/CSV.
- Fehlerfälle liefern die genannten Statuscodes und JSON-Fehlerobjekte.
- Die UI erfüllt die `data-testid`- und Interaktionsliste; leere und
  fehlerhafte Zustände sind sichtbar.
- Ein Neustart behält alle Daten und Statusänderungen.
- `README.md` beschreibt Start, Import und Export.

Geschätzter Aufwand: 1,5–2,5 Stunden.
