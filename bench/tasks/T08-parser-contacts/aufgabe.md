# Ticket CRM-104: Kontaktimporte zusammenführen und bereinigen

## Kontext

Die Kundenpflege erhält Kontaktlisten aus mehreren Altsystemen. Beim Umzug
werden pro Kunde mehrere Exporte geliefert, die sich überschneiden. Die Dateien
sind selten sauber: BOM, CRLF, Semikolon oder Tab, Excel-Zeile `sep=;`,
Windows-1252, Anführungszeichen mit eingebetteten Zeilenumbrüchen, fehlende
Spalten, ungültige E-Mail-Adressen und doppelte Kontakte. Der bisherige
Importer liest nur eine UTF-8-Datei mit `csv.DictReader` und kann weder
zusammenführen noch Diagnosen liefern.

Bitte erweitere das Paket `contacts` um einen robusten Einzel- und
Mehrdatei-Import. Schnittstellen wie `parse_file` bleiben erhalten; neu sind
`parse_files` und die Merge-CLI. Nur Python-Standardbibliothek.

## Eingabeformat

- Die erste nicht-leere logische Zeile ist die Kopfzeile. Eine davor stehende
  Zeile `sep=,`, `sep=;` oder `sep=<TAB>` (nach dem BOM, exakt diese Form) legt
  das Trennzeichen fest und ist selbst keine Kopfzeile.
- Spaltennamen werden getrimmt, case-insensitiv verglichen; `-`, Leerzeichen
  und `_` gelten als gleich. Erkannt werden:
  - Name: `name`, `full_name`, `fullname`, `kontakt`, `contact`
  - E-Mail: `email`, `e_mail`, `mail`, `email_address`
  - Telefon: `phone`, `telefon`, `telephone`, `tel`, `phone_number`, `mobil`
  - Firma: `company`, `firma`, `organisation`, `organization`, `unternehmen`
  - Unbekannte Spalten werden ignoriert; bei mehrfachen Zielspalten gewinnt die
    erste.
- Trennzeichen sind Komma, Semikolon und Tab. Die Kopfzeile bestimmt die
  Vorgabe; einzelne Datensätze dürfen aus Teil-Exporten ein anderes dieser drei
  Zeichen verwenden. Es wird pro logischem Datensatz anhand der nicht gequoteten
  Vorkommen bestimmt. Felder mit Trennzeichen müssen gequotet sein.
- Felder können in `"` stehen, eingebettete Trennzeichen, LF/CRLF und
  verdoppelte Anführungszeichen (`""`) enthalten. Ein nicht geschlossenes
  Anführungszeichen in einer Datenzeile ergibt `malformed_row`; in der Kopfzeile
  ist es ein `ContactsParseError`.
- Bytefolge: zuerst UTF-8 mit optionalem BOM, dann Windows-1252, dann Latin-1.
  `encoding` ist `"utf-8"`, `"cp1252"` oder `"latin-1"`.
- Fehlende Zellen am Zeilenende sind leer; überzählige Zellen werden ignoriert.
  Leere Zeilen sowie Zeilen, die nur aus Whitespace bestehen, werden
  übersprungen und weder als Kontakt noch als Fehler gezählt.
- Eine leere Eingabe (leer, nur BOM oder nur Whitespace) liefert keine Kontakte
  und keine Diagnosen; `encoding` ist `"utf-8"`, `delimiter` ist `","`.
- `line` ist die physische 1-basierte Startzeile des Datensatzes (Kopfzeile und
  `sep=`-Zeile zählen mit). `source` ist der beim Aufruf übergebene Pfad als
  String; `parse_text` verwendet standardmäßig `"<text>"`.

## Normalisierung

- **Name/Firma:** alle Whitespace-Folgen zu einem Leerzeichen, außen trimmen.
  Leere Firma wird `None`.
- **E-Mail:** trimmen, führendes `mailto:` (case-insensitiv) und umschließende
  spitze Klammern entfernen, Kleinschreibung. Gültig ist genau eine Adresse mit
  einem `@`, mindestens einem Punkt in der Domain und ohne Leerraum.
- **Telefon:** `(0)` entfernen, dann Leerzeichen, Tabs, `-`, `.`, `/`, `(`,
  `)` entfernen. Führende `00` werden `+`. Erlaubt ist optional `+` plus 7–15
  Ziffern. Leer -> `None` ohne Warnung. Nicht leer, aber ungültig -> Kontakt
  wird aufgenommen, `phone=None`, Warnung `invalid_phone`.

## Überspringen, Warnungen, Duplikate

`skipped` enthält `RowIssue(line, reason, raw, source)` in Dateireihenfolge.
`warnings` enthält `invalid_phone` für aufgenommene Kontakte. Gründe in dieser
Priorität:

1. `malformed_row` – Zeile kann nicht zerlegt werden, insbesondere
   nicht geschlossenes Quoting.
2. `missing_name` – normalisierter Name leer.
3. `missing_email` – E-Mail-Zelle leer.
4. `invalid_email` – nicht-leere E-Mail ungültig.
5. `duplicate_email` – normalisierte E-Mail kam schon in einer früheren
   akzeptierten Zeile vor, auch in einer früheren Datei.

Duplikate werden ausschließlich über die normalisierte E-Mail erkannt. Die
erste akzeptierte Zeile gewinnt; das gilt auch über Dateigrenzen hinweg. Eine
Datei mit unbekannten oder fehlenden Spalten führt zum Überspringen ihrer
Datenzeilen nach denselben Regeln, nicht zum Absturz.

## Mehrdatei-Import

`parse_files(paths)` verarbeitet die Pfade in der übergebenen Reihenfolge und
verwendet einen gemeinsamen Duplikatbestand. `MergeResult` enthält:

- `contacts`, `skipped`, `warnings` über alle Dateien
- `files`: je Datei ein `FileSummary` mit `source`, `encoding`, `delimiter`,
  `contacts`, `skipped`, `warnings`.

`parse_file(path)` liefert weiterhin `ParseResult` mit `contacts`, `skipped`,
`warnings`, `encoding`, `delimiter`, `source`. Eine leere Pfadliste liefert ein
leeres MergeResult. Nicht lesbare Dateien lösen `ContactsParseError` aus.

## CLI

```bash
python -m contacts parse DATEI [--json]
python -m contacts merge DATEI [DATEI ...] [--json]
```

`--json` gibt das vollständige Ergebnis aus (UTF-8, nicht ASCII-escaped). Die
Textausgabe nennt mindestens Kontakte, übersprungene Zeilen und Warnungen; bei
`merge` zusätzlich die Dateien. Lesefehler: Exit-Code 1, Meldung auf stderr.

## Abnahmekriterien

- Alle bisherigen Normalisierungs- und Diagnoseregeln gelten weiter.
- UTF-8/BOM, Windows-1252, Latin-1-Fallback, CRLF, gemischte Trennzeichen und
  `sep=`-Kopfzeilen funktionieren.
- Quoting inklusive `""`, eingebetteter Umbrüche und nicht geschlossener
  Datenzeilen wird korrekt behandelt.
- Mehrdatei-Merge dedupliziert deterministisch über Dateigrenzen und liefert
  korrekte `source`-/`files`-Angaben.
- Leere Eingaben, fehlende Spalten und kaputte Zeilen führen nicht zum Absturz.
- Sichtbare Tests laufen weiter; nur Standardbibliothek.
