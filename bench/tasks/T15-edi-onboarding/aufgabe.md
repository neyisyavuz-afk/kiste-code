# T15 — Neuen EDI-Partner v4 anbinden, Quarantäne und Wiederaufbereitung

## Kontext

Nordlicht Logistik bekommt Sendungsdaten von Speditionspartnern als EDI. Der
Import `edix` verarbeitet aktuell das hausinterne NLE3-Format: eine Sendung pro
Datei, Pipe-Segmente, UTF-8. Das läuft stabil und darf sich nicht ändern.

Ab Montag liefert **Baltic Cargo** Sendungen im neuen v4-Profil. Deren Dateien
weichen in mehreren Punkten ab: EDIFACT-artige Segmente mit `+`, `:` und `'`,
mehrere Sendungen pro Interchange, gemischte Groß-/Kleinschreibung bei
Qualifiern, optionale Felder, CRLF und teils CP1252. Außerdem kommen aus dem
Tagesgeschäft immer wieder einzelne kaputte Datensätze in sonst gültigen
Dateien. Heute bricht so eine Datei den kompletten Import ab; die Disposition
muss die Datei dann manuell zerlegen.

Ziel: v4-Dateien vollständig und wiederholbar importieren, fehlerhafte
Datensätze isoliert in Quarantäne legen, nach einer Korrektur gezielt
wiederaufbereiten und den Importstand belastbar ausweisen. Die vorhandenen
NLE3-Importe, Ereignisse und die öffentliche API bleiben kompatibel.

Zeitrahmen: etwa 2 Stunden.

## Ausgangslage im Repository

- `edix/parser.py` kann NLE3 lesen und kanonische Sendungen erzeugen.
- `edix/importer.py` schreibt Importe und Ereignisse idempotent nach SQLite.
- `edix/store.py` enthält bereits Tabellen für Importe, Nachrichten,
  Ereignisse und Quarantäne; die Quarantäne wird noch nicht befüllt.
- `edix/cli.py` bietet `import`, `reconcile` und `quarantine list`;
  `reprocess` ist vorhanden, aber ohne v4-Wirkung.
- `docs/edi-mapping.md` beschreibt das NLE3-Mapping und das kanonische Modell.
- Sichtbare Tests und Fixtures dokumentieren das aktuelle Verhalten.

Es dürfen nur Module der Python-Standardbibliothek verwendet werden.

## v4-Format (vollständige Spezifikation)

Ein Interchange beginnt optional mit `UNA:+.? '`. Es gelten fest die
Trennzeichen `:` (Komponente), `+` (Element), `?` (Release) und `'`
(Segmentende). Andere UNA-Werte werden als Hüllenfehler abgewiesen.

Danach folgt genau ein `UNB` und am Ende genau ein `UNZ`. Dazwischen liegen
ein oder mehrere Nachrichten, jede von `UNH` bis `UNT`. Leerraum, LF und CRLF
zwischen Segmenten sind erlaubt. Die Datei kann UTF-8 mit oder ohne BOM oder
CP1252 sein; UTF-8 gewinnt, wenn die Bytes gültig sind, sonst CP1252.

Beispiel:

```
UNA:+.? '
UNB+4+BALTIC+NORDLICHT+20260115083000+CTRL-4711'
UNH+1+BALTIC:SHIPMENT:4'
BGM+SHIP+SHP-2001'
RFF+CN:KU-2001'
RFF+CR:PO-8899'
NAD+PU+Nordlicht Hamburg+Hafenstrasse 12+Hamburg+DE'
NAD+BY+Meier GmbH+Hauptstrasse 5+Hamburg+DE'
NAD+DE+Lager Sued+Lagerweg 4+Muenchen+DE'
GDS+1250.5+18.4+2'
DTM+RDY:20260116070000:?+0100'
DTM+DUE:20260117170000:?+0100'
LOC+HUB:DE-HAM:9'
FTX+Dieses Segment ist fuer den Import irrelevant'
UNT+13+1'
UNH+2+BALTIC:SHIPMENT:4'
BGM+SHPMNT+SHP-2002'
RFF+CN:KU-2002'
NAD+PU+Nordlicht Bremen+Hafenstrasse 3+Bremen+DE'
NAD+BUYER+Hansa Handel+Markt 1+Bremen+DE'
NAD+DELIVERY+Lager Nord+Uferweg 7+Berlin+DE'
GDS+640.0+5.2'
DTM+READY:20260116120000:?+0100'
DTM+DEADLINE:20260116200000:?+0100'
UNT+10+2'
UNZ+2+CTRL-4711'
```

Segmentregeln:

- Segment-Tags und Qualifier werden ohne Rücksicht auf Groß-/Kleinschreibung
  verglichen.
- `UNB+<version>+<sender>+<receiver>+<YYYYMMDDHHMMSS>+<control_number>`.
  `version` muss `4` sein. Der UNB-Zeitstempel wird als UTC interpretiert.
- `UNH+<message_number>+<partner>:<type>:<version>`. `type` muss `SHIPMENT`
  sein, `version` muss `4` sein; der Partnerteil ist nicht leer.
- `BGM+<doc_type>+<shipment_id>`: `doc_type` ist `SHIP` oder `SHPMNT`.
- `RFF+CN:<customer>` ist Pflicht und genau einmal erlaubt.
  `RFF+CR:<reference>` ist optional und höchstens einmal erlaubt; der Wert
  landet unter `references["CR"]`.
- `NAD+<qualifier>+<name>+<street>+<city>+<country>`. Erlaubte Qualifier:
  - `PU`, `PICKUP` für Abholung (Pflicht, genau einmal)
  - `BY`, `BUYER` für Rechnungsempfänger (Pflicht, genau einmal)
  - `DE`, `DELIVERY` für Lieferung (Pflicht, genau einmal)
  `street` und `country` dürfen leer sein; `name` und `city` nicht.
- `GDS+<weight_kg>+<volume_m3>[+<priority>]`. `priority` ist optional und
  defaults auf `2`; erlaubt sind `1`, `2`, `3`. `weight_kg` muss größer als
  `0` sein, `volume_m3` darf `0` sein.
- `DTM+<qualifier>:<YYYYMMDDHHMMSS>[:<offset>]`. Qualifier `RDY` und `READY`
  bedeuten Bereitstellung, `DUE` und `DEADLINE` Fälligkeit; beide sind Pflicht.
  Der Offset ist `Z`, `+HHMM` oder `-HHMM` und defaults auf `Z`. Ein `+` im
  Offset muss wie jedes andere `+` im Wert mit `?+` maskiert werden. Die
  kanonischen Werte werden als ISO 8601 mit numerischem Offset gespeichert,
  z. B. `2026-01-16T07:00:00+01:00`.
- `LOC+HUB:<hub_code>:9` ist optional. Der Hub-Code landet in `hub`.
- `STS+<status>` ist optional; Default ist `new`. Der Wert wird unverändert
  als kanonischer Status übernommen, darf aber nicht leer sein.
- Unbekannte Segmente werden ignoriert (Vorwärtskompatibilität).
- Pflichtsegmente dürfen nicht mehrfach vorkommen. Die Reihenfolge ist frei.
- `UNT+<segment_count>+<message_number>`: Die Zahl zählt `UNH` bis `UNT`
  inklusive und muss stimmen. `UNZ+<message_count>+<control_number>`: Anzahl
  der Nachrichten und Kontrollnummer müssen zu `UNB` passen.
- Der Release-Character `?` maskiert `+`, `:`, `'` und `?` in Werten.
  Ein Wert `M?+ller` bedeutet also `M+ller`. Ein unmaskiertes `?` am Ende
  eines Werts oder ein unbekanntes Escape ist ein Syntaxfehler.
- Eine Nachrichten-Wiederholung (gleiche `message_number` innerhalb einer
  Datei) ist kein Fehler: die erste Nachricht zählt, weitere werden als
  Duplikat übersprungen.

Ein `UNB`- oder `UNZ`-Fehler, eine unbekannte Version, eine leere Datei, ein
unterminiertes Segment oder eine Datei ohne Nachricht ist ein **Hüllenfehler**:
Der Interchange wird insgesamt nicht gespeichert, der Aufruf endet mit
Exit-Code `2`. Alles andere ist ein **Nachrichtenfehler** und führt zur
Quarantäne, während die übrigen Nachrichten importiert werden.

## Kanonische Abbildung

Pro importierter v4-Nachricht entsteht genau ein Ereignis
`shipment.created` mit denselben Sendungsfeldern wie bei NLE3:

- `shipment_id`: aus `BGM`
- `customer`: aus `RFF+CN`
- `origin`: `city` des `PU`-Partners
- `destination`: `city` des `DE`-Partners
- `weight_kg`, `volume_m3`, `priority`: aus `GDS`
- `ready_at`, `due_at`: aus `DTM`, ISO 8601 mit Offset
- `status`: aus `STS` oder `new`
- `hub`: aus `LOC+HUB` oder `""`
- `references`: `{}` oder `{"CR": <wert>}`
- `addresses`: alle `NAD`-Partner in Dateireihenfolge, Rolle als
  normalisierter Qualifier (`PU`, `BY`, `DE`), mit Name, Straße, Stadt, Land

Zusätzlich enthält die Ereignis-Payload wie bisher `partner`,
`control_number`, `message_number`, `source_format` (`"3"` bzw. `"4"`) und
`source_file`. `occurred_at` ist der UNB-Zeitstempel in UTC.

Semantische Verstöße (fehlender Kunde/Ort, ungültiges Datum, Fälligkeit vor
Bereitstellung, Gewicht `<= 0`, Priorität außerhalb `1..3`, leerer Status)
sowie fehlende oder doppelte Pflichtsegmente, falscher `UNT`-Zähler,
unbekannter `doc_type`, unbekannter Nachrichtentyp oder falsche
Nachrichtenversion führen zur Quarantäne dieser Nachricht.

## Partner, Idempotenz und Quarantäne

- Partnerkennung: `--partner` bzw. der API-Parameter, sonst der `UNB`-Absender
  in Kleinschreibung, Leerzeichen zu `-`, Sonderzeichen entfernt.
- Ein Interchange ist über `(partner, control_number)` identifiziert. Ist er
  bereits vollständig importiert, ist ein erneuter Import ein Duplikat:
  Status `duplicate`, keine neuen Ereignisse, keine neuen Quarantäneeinträge,
  Exit-Code `0`.
- Ist ein Interchange teilweise importiert, werden bereits importierte
  Nachrichten nicht erneut geschrieben; offene Quarantänen werden anhand der
  Nachrichtennummer erneut geprüft. Das gilt für `import` und `reprocess`.
- Quarantäne ist je `(partner, control_number, message_number)` eindeutig. Ein
  erneuter Fehlversuch aktualisiert Diagnose und Rohdatensatz, statt einen
  zweiten Eintrag anzulegen. `reason_code` ist einer von `syntax`,
  `validation`, `unsupported`. `diagnostic` ist nicht leer und nennt das
  Problem; der Rohdatensatz der Nachricht wird gespeichert.
- `reprocess <korrigierte_datei>` spielt eine Korrektur mit derselben
  `control_number` ein. Erfolgreich importierte Nachrichten schließen ihre
  offene Quarantäne (`status = resolved`); weiterhin fehlerhafte bleiben
  offen. Die Antwort nennt `resolved` und `still_open` für diesen Interchange.
- `quarantine list` zeigt standardmäßig nur offene Einträge, mit `--all` alle.
- `reconcile` liefert mindestens:

```json
{
  "imports": {"total": 2, "imported": 1, "partial": 1, "failed": 0},
  "events": 3,
  "quarantine": {"open": 1, "resolved": 0}
}
```

## Öffentliche API

Die bestehende API bleibt nutzbar und wird um die v4-Fähigkeiten erweitert:

```python
from edix import EdiStore, EdiImporter

store = EdiStore(db_path)                  # initialisiert das Schema
importer = EdiImporter(store)
result = importer.import_file(path)        # partner optional als Keyword
result = importer.reprocess_file(path)     # partner optional als Keyword
```

`ImportResult` hat mindestens diese Attribute:

- `import_id: int | None`
- `status`: `imported`, `partial` oder `duplicate`
- `partner`, `control_number`
- `messages_imported`, `messages_duplicate`, `messages_quarantined`
- `events_created`
- `quarantine_ids: list[int]` (neu offene/aktualisierte Quarantänen)
- `resolved`, `still_open` (bei Reprocess; sonst `0`)
- `format_version`
- `exit_code`: `0` bei vollständigem Import oder Duplikat, `1` solange
  Quarantäne offen ist.

`EdiStore` bietet weiterhin `get_import(import_id)`,
`events_for_import(import_id)`, `reconciliation()` und
`list_quarantine(status="open")`. `list_quarantine(status=None)` liefert alle
Einträge. Ein Quarantäneeintrag enthält mindestens `id`, `partner`,
`control_number`, `message_number`, `reason_code`, `diagnostic`, `raw_record`,
`status` und `source_file`.

Der Import ist auch über mehrere Prozesse hinweg idempotent; die Datenbank ist
die Wahrheit. Bestehende Datenbanken aus dem v3-Betrieb müssen ohne manuelles
Neuaufsetzen weiterverwendet werden können. Schemaänderungen sind additiv
vorzunehmen; vorhandene Importe und Ereignisse dürfen nicht verloren gehen
oder umgeschrieben werden.

## CLI-Vertrag

```
python -m edix import <datei> --db <db> [--partner <kennung>]
python -m edix reprocess <datei> --db <db> [--partner <kennung>]
python -m edix reconcile --db <db>
python -m edix quarantine list --db <db> [--all]
```

`import` und `reprocess` geben eine JSON-Zusammenfassung auf stdout aus, die
die Felder aus `ImportResult` enthält. `reconcile` und `quarantine list` geben
JSON aus. Fehler gehen als JSON mit einem nicht leeren `error`-Feld nach
stderr.

Exit-Codes:

- `0`: verarbeitet, keine offene Quarantäne (Duplikat eingeschlossen)
- `1`: verarbeitet, aber mindestens eine Nachricht ist offen in Quarantäne
- `2`: Aufruf-, Datei- oder Hüllenfehler; kein Import gespeichert

## Abnahmekriterien

1. Die Beispielstruktur oben sowie die genannten Qualifier-, Datums-,
   Encoding- und Escaping-Varianten werden importiert.
2. Mehrere Nachrichten pro Datei erzeugen mehrere Ereignisse; eine kaputte
   Nachricht verhindert die übrigen nicht.
3. Ein erneuter Import desselben vollständigen Interchanges erzeugt weder
   Ereignisse noch Quarantäne und endet mit Exit-Code `0`.
4. Eine korrigierte Datei schließt die passenden offenen Quarantänen; die
   Ereignisse sind danach genau einmal vorhanden.
5. Quarantäne, Importstatus und Zähler überleben einen Neustart des Prozesses.
6. `reconcile` und `quarantine list` liefern die genannten Felder; die
   Exit-Codes entsprechen dem Vertrag.
7. NLE3-Dateien werden unverändert verarbeitet; die sichtbaren Tests bleiben
   sinnvoll und laufen mit der Standardbibliothek.
8. Eine bestehende v3-Datenbank bleibt nutzbar; neue Tabellen/Indizes kommen
   additiv hinzu, alte Importe und Ereignisse bleiben erhalten.
9. Es gibt keine Abhängigkeit außerhalb der Standardbibliothek.

Bitte am Ende kurz berichten: geänderte Dateien, Testaufrufe, bekannte Lücken
und ob die sichtbaren Tests laufen.
