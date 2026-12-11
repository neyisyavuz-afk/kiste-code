# NLE3-Mapping und kanonisches Modell

## 1. Interchange

Eine Datei enthält genau einen Interchange mit genau einer Sendung. Zeilen sind
mit `|` getrennt, Zeilenenden sind LF oder CRLF. Die Zeichenkodierung ist UTF-8
(optional mit BOM); historische Partner liefern CP1252.

```
NLE3|UNB|<sender>|<receiver>|<YYYYMMDDHHMMSS>|<control_number>
NLE3|SHP|<shipment_id>|<customer>|<origin>|<destination>|<weight_kg>|<volume_m3>|<ready_at>|<due_at>|[priority]|[status]
NLE3|ADR|<O|D>|<city>|[street]|[country]
NLE3|END|<control_number>
```

Regeln:

- `UNB` ist das erste Segment, `END` das letzte. Die Kontrollnummer in `END`
  muss der aus `UNB` entsprechen.
- Genau ein `SHP`-Segment pro Datei. `ADR` darf für Rolle `O` und `D` je einmal
  vorkommen; die Ortsangaben im `SHP` bleiben maßgeblich.
- `priority` ist optional und defaults auf `2`; erlaubt sind `1`, `2`, `3`.
  `status` ist optional und defaults auf `new`.
- `ready_at` und `due_at` sind ISO-8601-Zeitstempel mit Offset. `due_at` darf
  nicht vor `ready_at` liegen.
- `weight_kg` muss größer als `0` sein, `volume_m3` darf `0` sein.
- Der UNB-Zeitstempel wird als UTC interpretiert; daraus entsteht
  `occurred_at` im Format `YYYY-MM-DDTHH:MM:SSZ`.

Fehler in der Hülle (unbekanntes Format, fehlendes `END`, falsche
Kontrollnummer) brechen den Import ab. Die Datei wird nicht gespeichert.

## 2. Kanonisches Ereignis

Pro Sendung entsteht ein Ereignis:

```json
{
  "event_type": "shipment.created",
  "shipment_id": "SHP-1001",
  "occurred_at": "2026-01-15T08:30:00Z",
  "payload": {
    "shipment_id": "SHP-1001",
    "customer": "KU-1001",
    "origin": "Hamburg",
    "destination": "Muenchen",
    "weight_kg": 1250.5,
    "volume_m3": 18.4,
    "ready_at": "2026-01-16T07:00:00+01:00",
    "due_at": "2026-01-17T17:00:00+01:00",
    "priority": 2,
    "status": "new",
    "hub": "",
    "references": {},
    "addresses": [
      {"role": "O", "name": "", "street": "Hafenstrasse 12", "city": "Hamburg", "country": "DE"},
      {"role": "D", "name": "", "street": "Lagerweg 4", "city": "Muenchen", "country": "DE"}
    ],
    "partner": "hansa",
    "control_number": "CTRL-1001",
    "message_number": "1",
    "source_format": "3",
    "source_file": "fixtures/v3_basic.edi"
  }
}
```

## 3. Speicherung

`imports` hält je `(partner, control_number)` genau eine Zeile mit Status
`imported`, `partial`, `duplicate` oder `failed` und den Zählern des
Interchanges. `events` ist die kanonische Ereignisablage; eindeutig je
`(partner, control_number, message_number)`. `quarantine` nimmt Datensätze auf,
die nicht importiert werden konnten, inklusive Rohdatensatz und Diagnose.

## 4. Idempotenz

Ein erneuter Import derselben Kontrollnummer beim selben Partner erzeugt keine
neuen Ereignisse. Der Aufruf endet mit Status `duplicate` und Exit-Code `0`.
Weitere Details stehen im jeweiligen Ticket.
