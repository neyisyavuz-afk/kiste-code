# Ticket BILL-231: Bestandsdaten auf Schema-Version 2 normalisieren

## Kontext

Die Rechnungsstelle betreut kleine Betriebe mit lokalen SQLite-Datenbanken. Die
Bestände stammen aus mehreren Generationen des alten Programms. In Schema-
Version 1 stehen Status und Datumsangaben noch so, wie sie exportiert wurden:

- Status: `PAID`, ` bezahlt `, `Paid`, `offen`, `OPEN`, `Storniert`, `ENTWURF`
- Datum: `2023-01-10`, `11.01.2023`, `2023/02/01`
- `due_on` ist teilweise NULL oder ein leerer String.

Das Paket `billingdb` hat einen Migrationsrunner, der bisher nur die neuen
Spalten anhängt. Für den Quartalsabschluss brauchen wir eine echte, geprüfte
Migration auf Version 2 und einen Kundenreport. Bestehende IDs und fachliche
Werte müssen erhalten bleiben; Status und Datumsangaben werden normalisiert.

## Zielbild Schema-Version 2

1. `schema_version` enthält genau eine Zeile mit `2`.
2. `customers` erhält `tier TEXT NOT NULL DEFAULT 'standard'`, erlaubt
   `standard`, `silver`, `gold`.
3. `invoices` erhält `paid_at TEXT`; `status`, `issued_on` und `due_on` werden
   normalisiert.
4. `notes` erhält `category TEXT NOT NULL DEFAULT 'general'`, erlaubt
   `general`, `audit`, `billing`.
5. Index `idx_invoices_customer_status` über `(customer_id, status)`.
6. Constraints in den Tabellen:
   - `amount_cents >= 0`, Status nur `draft`, `open`, `paid`, `void`
   - `issued_on` und gesetztes `due_on` sind gültige ISO-Daten (`YYYY-MM-DD`)
   - `paid_at` ist genau dann gesetzt, wenn `status = 'paid'`
   - `customer_id` verweist auf einen existierenden Kunden; beim Löschen eines
     Kunden werden Rechnungen und Notizen mitgelöscht
   - Rechnungsnummer bleibt eindeutig, Kundenname darf nicht leer sein
   - `tier` und `category` akzeptieren nur die genannten Werte

## Normalisierung der Bestandsdaten

**Status** (trimmen, case-insensitiv):

| Quelle | Ziel |
|---|---|
| `paid`, `bezahlt` | `paid` |
| `open`, `offen`, `unpaid` | `open` |
| `draft`, `entwurf`, `new` | `draft` |
| `void`, `storniert`, `cancelled`, `canceled` | `void` |

Alles andere ist ein Fehler. **Datum**: akzeptiert werden `YYYY-MM-DD`,
`DD.MM.YYYY` und `YYYY/MM/DD`; Ergebnis ist immer `YYYY-MM-DD`. Leeres
`due_on`/NULL bleibt NULL; ein leeres oder ungültiges `issued_on` ist ein
Fehler. `paid_at` wird bei `paid` auf das normalisierte `issued_on` gesetzt,
sonst NULL.

**Kundenstufe** aus der Summe von `amount_cents` aller Rechnungen mit
normalisiertem Status `paid`:

- ab 50.000 Cent: `gold`
- ab 20.000 Cent: `silver`
- sonst: `standard`

**Notizen**: `[AUDIT] ` am Anfang (exakt, Großbuchstaben, mit Leerzeichen)
ergibt `audit` und wird vom Body entfernt; `[BILLING] ` entsprechend
`billing`. Andere Notizen bleiben unverändert und werden `general`.

## Report

`report` liest ausschließlich die migrierte Version 2 und liefert pro Kunde:

- `id`, `name`, `tier`
- `paid_cents`: Summe der Rechnungen mit Status `paid`
- `open_cents`: Summe der Rechnungen mit Status `open`

Dazu `totals` mit denselben Summen über alle Kunden. Sortierung nach `id`
aufsteigend. `draft` und `void` zählen in keine der beiden Summen. Auf einer
Version-1-Datenbank endet der Report mit Fehler/Exit-Code 1.

## Ablauf und Robustheit

- **Idempotent**: zweiter Lauf auf Version 2 ist ein No-Op, Exit-Code 0.
- **Transaktional**: bei Fehlern bleibt die Datenbank vollständig auf Version 1.
  Keine halb migrierten Tabellen, Spalten oder Versionsnummern.
- Folgende Bestandsdaten brechen die Migration ab (Exit 1, Meldung auf stderr,
  Originaldaten unverändert): unbekannter Status, ungültiges Datum, negativer
  Betrag, Rechnung/Notiz ohne Kunden, doppelte Rechnungsnummer, leerer Name.
- Fehlende oder fremde Datenbanken werden mit Exit 1 gemeldet und nicht
  angelegt.
- `billingdb.connect` erzwingt Fremdschlüssel.

## Schnittstelle

```bash
python -m billingdb status --db PFAD
python -m billingdb migrate --db PFAD [--to 2]
python -m billingdb report --db PFAD [--json]
```

Python: `billingdb.current_version`, `billingdb.migrate_database`,
`billingdb.build_report` bleiben bzw. werden verfügbar. `migrate_database`
liefert `from_version`, `to_version`, `applied`; Fehler lösen
`MigrationError` aus.

## Abnahmekriterien

- Schema, Index und Constraints entsprechen dem Zielbild.
- Status/Daten sind normalisiert, `tier`, `paid_at`, `category` korrekt gefüllt.
- Report-Summen und Stufen stimmen.
- Zweiter Lauf ändert nichts; Fehler rollen vollständig zurück.
- Keine Zeile und keine ID geht verloren; nur die geforderten Werte werden
  normalisiert.
