# T17 – Ereignisjournal für die Frachtrechnung und Migration der Altrechnungen

**Bereich:** Finanzen / Abrechnung · **Aufwand:** ca. 2 Stunden · **Stand:** 28.11.2026

## Kontext

Die Nordlicht Logistik GmbH rechnet pro Woche rund 4.000 Sendungen ab. Die
Rechnungsstellung läuft noch über das alte `freightbill`-Tool: Die Buchhaltung
legt Rechnungen mit `legacy-invoice` an, erfasst Zahlungen mit
`legacy-payment` und prüft offene Posten mit `legacy-report outstanding`.
Das funktioniert im Tagesgeschäft, ist aber für die aktuelle Größe nicht mehr
tragfähig:

- Bei Timeouts im Buchhaltungs-Import werden Zahlungen doppelt gebucht. Es
  gibt keine Möglichkeit, einen Vorgang anhand einer externen Vorgangsnummer
  gefahrlos zu wiederholen.
- Korrekturen und Gutschriften werden derzeit direkt in der Rechnungstabelle
  verrechnet. Dabei geht verloren, wer wann welchen Betrag geändert hat. Bei
  einer Betriebsprüfung im Oktober konnten wir eine strittige Gutschrift über
  1.240 EUR nicht mehr nachvollziehen.
- Die Migration der Altrechnungen in das neue Abrechnungssystem ist zweimal
  abgebrochen. Beim zweiten Versuch waren bereits Rechnungen angelegt, aber
  die zugehörigen Zahlungen fehlten. Die Buchhaltung musste den Monatsabschluss
  manuell nachziehen.
- Der Abgleich mit den Kundensalden läuft noch über eine Excel-Liste. Für
  jedes Kundenkonto brauchen wir eine belastbare, reproduzierbare Summe.

Die Geschäftsführung hat entschieden, dass die Abrechnung künftig
ereignisbasiert läuft. Das alte Tool bleibt während der Umstellung in Betrieb.
Die bestehenden Legacy-Tabellen und Legacy-Befehle dürfen sich nicht ändern.

## Auftrag

Ergänze das bestehende `freightbill`-Projekt um ein **append-only
Ereignisjournal** mit einer daraus abgeleiteten Rechnungsprojektion. Die neuen
Funktionen laufen parallel zu den Legacy-Tabellen; die alten Befehle bleiben
unverändert nutzbar.

Zusätzlich ist eine **einmalige, wiederholbare Migration** der bestehenden
Rechnungen und Zahlungen umzusetzen. Die Migration muss entweder vollständig
gelingen oder die Datenbank unverändert lassen. Rechnungsnummern und alte
technische IDs dürfen nicht verloren gehen.

### Nicht im Scope

- Keine UI, keine echte Buchhaltungs- oder DATEV-Anbindung.
- Keine Steuerberechnung, keine Fremdwährungen (alles EUR).
- Keine Änderung an den Legacy-Tabellen `invoices`, `invoice_lines`,
  `payments` und keinen Breaking Changes an den Legacy-Befehlen.
- Keine externen Laufzeitabhängigkeiten; nur Python-Standardbibliothek und
  SQLite.

## Öffentliche Schnittstelle

Alle neuen Befehle werden über die vorhandene CLI aufgerufen:

```bash
python -m freightbill --db <pfad> <befehl> ...
```

`--db` bleibt die globale Option. Ausgaben mit `--json` gehen als ein
JSON-Objekt auf stdout; Fehlermeldungen dürfen auf stderr stehen. Die
JSON-Schlüssel und die unten beschriebenen Semantiken sind Vertrag.

### `init`

Legt das bestehende Schema an bzw. aktualisiert es und ist idempotent. Nach
`init` müssen sowohl die Legacy-Befehle als auch die neuen Befehle auf der
Datenbank arbeiten können.

### `post`

```bash
python -m freightbill --db <pfad> post \
  --event-id <id> --type <typ> --invoice <rechnungs-id> \
  --customer <kunde> --occurred-at <ISO-8601> [weitere Optionen] --json
```

`--type` ist einer von `shipment`, `charge`, `correction`, `credit`,
`payment`, `void`. `--event-id`, `--invoice`, `--customer` und
`--occurred-at` sind immer erforderlich.

| Typ | Zusätzliche Optionen | Wirkung |
|---|---|---|
| `shipment` | `--shipment-id`, `--weight-kg`, `--distance-km`, `--rate-card <datei>`, optional mehrfach `--accessorial <code>` | berechnet den Betrag aus der Tarifkarte und bucht ihn als Forderung |
| `charge` | `--amount-cents <positiv>` | bucht eine Forderung |
| `correction` | `--amount-cents <vorzeichenbehaftet, ≠ 0>`, `--reason`, `--corrects <event-id>` | Korrektur einer früheren Forderung; negativ mindert, positiv erhöht |
| `credit` | `--amount-cents <positiv>`, `--reason` | Gutschrift; mindert den Rechnungsbetrag |
| `payment` | `--amount-cents <positiv>`, optional `--reference` | Zahlungseingang |
| `void` | `--reason` (empfohlen) | storniert die Rechnung; kein Betrag |

`--description` ist bei allen Typen optional. Die Antwort enthält mindestens:

```json
{
  "event_id": "evt-100",
  "event_type": "charge",
  "invoice_id": "INV-100",
  "customer": "Hafenkante Handel GmbH",
  "amount_cents": 10000,
  "occurred_at": "2026-11-20T10:00:00Z",
  "duplicate": false,
  "invoice": { "...": "aktueller Stand wie bei `invoice show`" }
}
```

Bei `shipment` kommt zusätzlich ein Objekt `rating` mit den Bestandteilen
`rate_card`, `base_cents`, `weight_cents`, `distance_cents`,
`accessorial_cents`, `fuel_cents`, `minimum_adjustment_cents`, `total_cents`
und `accessorials` hinzu. `amount_cents` und `rating.total_cents` sind gleich.

Regeln:

- `event_id` ist der Idempotenzschlüssel. Wird derselbe Event mit identischem
  Inhalt erneut gepostet, ist das ein Erfolg mit `"duplicate": true`; es darf
  kein zweiter Event entstehen und die Rechnung darf sich nicht ändern.
  Wird dieselbe `event_id` mit abweichendem Inhalt verwendet, ist das ein
  Konflikt (Exit 3) und es darf nichts geschrieben werden.
- Die erste Buchung vom Typ `shipment` oder `charge` legt die Rechnung an.
  Weitere Buchungen müssen zur vorhandenen Rechnung und zum selben Kunden
  gehören; ein Kundenkonflikt ist Exit 3.
- `correction` und `credit` dürfen den Rechnungsbetrag nicht negativ machen
  und nicht unter die bereits gebuchten Zahlungen drücken. Ein Verstoß ist
  Exit 3. `correction` darf nur auf einen vorhandenen Event vom Typ
  `shipment`, `charge` oder `migration_charge` derselben Rechnung verweisen.
  `reason` ist bei `correction` und `credit` Pflicht (Exit 2, wenn leer).
- `payment` darf den offenen Saldo nicht überschreiten (Exit 3).
- `void` ist nur zulässig, wenn noch keine Zahlung gebucht wurde. Das Storno
  löscht keine Events; der Rechnungsbetrag bleibt zur Nachvollziehbarkeit
  erhalten, der Saldo wird 0. Weitere Buchungen auf einer stornierten
  Rechnung sind Exit 3.
- Zeitstempel werden als ISO-8601 akzeptiert (auch mit Offset) und in der
  Ausgabe auf UTC mit `Z` normalisiert, z. B.
  `2026-11-20T10:30:00+02:00` → `2026-11-20T08:30:00Z`.
- Das Journal ist append-only: Es gibt keinen Befehl und keinen Pfad, der
  einen bestehenden Event aktualisiert oder löscht. Storno, Korrektur und
  Gutschrift sind neue Events.

### Rechnungszustand

Die Projektion wird ausschließlich aus den Events berechnet:

- `total_cents` = Summe der Forderungen (`shipment`, `charge`,
  `migration_charge`), plus vorzeichenbehaftete `correction`, minus `credit`.
- `paid_cents` = Summe der Zahlungen (`payment`, `migration_payment`).
- `balance_cents` = `total_cents - paid_cents`, bei `void` immer 0.
- Status:
  - `open`, wenn noch keine Zahlung und `total_cents > 0`,
  - `partial`, wenn `0 < paid_cents < total_cents`,
  - `paid`, wenn `paid_cents == total_cents` (auch bei `total_cents == 0`
    nach einer vollständigen Gutschrift),
  - `void`, wenn ein Storno-Event existiert.
- Es gibt keine Statuswerte außer `open`, `partial`, `paid`, `void`.

### `invoice show` / `invoice list`

```bash
python -m freightbill --db <pfad> invoice show <rechnungs-id> --json
python -m freightbill --db <pfad> invoice list [--customer <kunde>] [--status <status>] --json
```

`invoice show` liefert:

```json
{
  "invoice_id": "INV-100",
  "customer": "Hafenkante Handel GmbH",
  "currency": "EUR",
  "status": "partial",
  "total_cents": 10000,
  "paid_cents": 4000,
  "balance_cents": 6000,
  "legacy_id": null,
  "created_at": "2026-11-20T10:00:00Z",
  "updated_at": "2026-11-21T10:00:00Z",
  "events": [
    {
      "seq": 1,
      "event_id": "evt-100",
      "event_type": "charge",
      "amount_cents": 10000,
      "occurred_at": "2026-11-20T10:00:00Z",
      "recorded_at": "2026-11-20T10:00:01Z",
      "description": "Transport Hamburg–Bremen",
      "reason": null,
      "corrects_event_id": null,
      "payload": {}
    }
  ]
}
```

- `events` ist aufsteigend nach Buchungsreihenfolge (`seq`) sortiert und
  enthält auch die Events einer stornierten Rechnung.
- `legacy_id` ist bei migrierten Rechnungen die alte technische ID aus
  `invoices.id`, sonst `null`.
- `invoice list` liefert `{"invoices": [...]}` mit denselben Kopffeldern wie
  `invoice show`, ohne `events`, aufsteigend nach `invoice_id` sortiert.
  `--status` akzeptiert nur die vier genannten Statuswerte; alles andere ist
  Exit 2. Eine unbekannte Rechnungs-ID bei `show` ist Exit 3.

### `reconcile`

```bash
python -m freightbill --db <pfad> reconcile --customer <kunde> --json
```

Liefert den Kundenabgleich:

```json
{
  "customer": "Hafenkante Handel GmbH",
  "currency": "EUR",
  "invoice_count": 2,
  "total_cents": 10000,
  "paid_cents": 4000,
  "balance_cents": 6000,
  "status_counts": {"open": 0, "partial": 1, "paid": 0, "void": 1},
  "invoices": [ { "...": "Kopfdaten wie bei invoice list" } ]
}
```

- `invoice_count` zählt alle Rechnungen des Kunden, auch stornierte.
- `total_cents`, `paid_cents` und `balance_cents` summieren nur Rechnungen,
  die nicht `void` sind.
- `status_counts` enthält immer alle vier Schlüssel, auch wenn der Wert 0 ist.
- Ein unbekannter Kunde ist kein Fehler, sondern liefert einen leeren Abgleich
  mit Nullen und Exit 0.

## Tarifkarten

`--rate-card` verweist auf eine JSON-Datei:

```json
{
  "name": "nord-2026",
  "currency": "EUR",
  "base_cents": 1000,
  "per_kg_cents": 10,
  "per_km_cents": 20,
  "fuel_pct": 10,
  "minimum_cents": 5000,
  "accessorials": {"liftgate": 2500, "hazardous": 6000}
}
```

Berechnung in ganzen Cent, kaufmännisch (halbe Cent aufrunden):

1. `base_cents`
2. `weight_kg * per_kg_cents`, auf Cent gerundet
3. `distance_km * per_km_cents`, auf Cent gerundet
4. Summe der gewählten Accessorials
5. `fuel_pct` Prozent auf die Summe aus 1–4, auf Cent gerundet
6. `max(minimum_cents, summe + fuel)`

`weight_kg` und `distance_km` müssen positiv sein. Ein unbekannter
Accessorial-Code, eine unlesbare oder ungültige Tarifkarte sowie fehlende
Pflichtfelder sind Exit 2. Die Tarifkarte wird als Snapshot im Event-Payload
mitgespeichert, damit spätere Preisänderungen die Historie nicht verändern.
Nur EUR ist zulässig.

## Migration der Altdaten

Das Legacy-Schema ist in `docs/legacy-schema.md` dokumentiert und bleibt
unverändert. `migrate` importiert `invoices` und `payments` in das Journal.

```bash
python -m freightbill --db <pfad> migrate [--dry-run] --json
```

Antwort:

```json
{
  "dry_run": false,
  "legacy_invoices": 2,
  "legacy_payments": 1,
  "invoices": 2,
  "payments": 1,
  "voids": 0,
  "skipped": 0,
  "migrated": 3
}
```

- `legacy_invoices` / `legacy_payments` zählen die gelesenen Altdatensätze.
- `invoices` / `payments` / `voids` zählen die in diesem Lauf **neu
  eingefügten** Events.
- `skipped` zählt bereits vorhandene, inhaltlich identische Events.
- `migrated` ist `invoices + payments + voids`.
- `--dry-run` validiert und liefert die Zähler, schreibt aber nichts.
- Ein zweiter Lauf ist idempotent: `invoices`, `payments`, `voids` sind 0,
  `skipped` entspricht der Anzahl der bereits vorhandenen Migrations-Events,
  die Rechnungssummen bleiben unverändert.

Zuordnung und Events:

- `invoices.invoice_no` wird unverändert die `invoice_id` im Journal.
- `invoices.id` wird als `legacy_id` in der Rechnungsprojektion erhalten.
- Pro Altrechnung entsteht ein Event `legacy-invoice-<invoices.id>` vom Typ
  `migration_charge` mit `amount_cents = invoices.amount_cents` und
  `occurred_at = invoices.issued_at`.
- Pro Altzahlung entsteht ein Event `legacy-payment-<payments.id>` vom Typ
  `migration_payment` mit dem Zahlungsbetrag und `paid_at`.
- Für eine Altrechnung mit Status `void` entsteht zusätzlich ein Event
  `legacy-void-<invoices.id>` vom Typ `void`. Die Rechnung erscheint danach
  mit Status `void`, Saldo 0 und beiden Events.
- Reihenfolge je Altrechnung: zuerst das Rechnungs-Event, dann die Zahlungen
  aufsteigend nach `payments.id`, bei `void` zuletzt das Storno-Event.
- Es werden keine Legacy-Zeilen gelöscht oder verändert.

Validierung und Atomarität:

- `invoice_no` und `customer` dürfen nicht leer sein.
- `status` muss `open`, `partial`, `paid` oder `void` sein.
- `amount_cents` muss bei nicht-stornierten Rechnungen positiv sein.
- `paid_cents` muss exakt der Summe der zugehörigen `payments`-Zeilen
  entsprechen. `open` verlangt 0, `partial` verlangt einen Betrag zwischen 0
  und `amount_cents`, `paid` verlangt den vollen Betrag, `void` verlangt 0.
- Jede Zahlung muss auf eine vorhandene Rechnung verweisen.
- Zeitstempel müssen gültige ISO-8601-Werte sein.
- Ist auch nur eine Zeile inkonsistent, endet `migrate` mit Exit 4. Es darf
  dann **kein** Event und keine migrierte Rechnung zurückbleiben; die
  Legacy-Tabellen bleiben unverändert. Nach Reparatur der Altdaten muss ein
  erneuter Lauf die komplette Charge einfügen (`skipped` = 0).
- Die Migration läuft in einer Transaktion; ein Abbruch darf keine halben
  Chargen hinterlassen.

## Fehlercodes

| Code | Bedeutung |
|---|---|
| 0 | Erfolg |
| 1 | unerwarteter interner Fehler |
| 2 | ungültige Eingabe, fehlende Pflichtoption, ungültige Tarifkarte, unbekannter Accessorial |
| 3 | fachlicher Konflikt: unbekannte Rechnung, Kundenkonflikt, Überzahlung, unzulässige Korrektur/Gutschrift/Storno, Event-ID-Konflikt |
| 4 | Migration wegen inkonsistenter Altdaten abgebrochen (vollständig zurückgerollt) |

## Abnahmekriterien

- `init` legt die neuen Strukturen idempotent an; alle bisherigen sichtbaren
  Tests und Legacy-Befehle bleiben grün.
- Ein Charge-Event erzeugt eine offene Rechnung mit den oben genannten
  JSON-Feldern; `invoice show` gibt den Eventverlauf vollständig zurück.
- Zweimaliges Posten derselben `event_id` erzeugt keinen zweiten Event; ein
  abweichender Inhalt mit derselben ID wird mit Exit 3 abgelehnt.
- Tarifkarten berechnen Gewicht, Distanz, Fuel, Accessorials und Minimum
  gemäß Formel; Shipment-Posts enthalten die Rating-Aufschlüsselung.
- Zahlungen führen zu `partial` bzw. `paid`; Überzahlung, Korrektur unter
  gezahlte Beträge und unzulässige Stornos werden abgelehnt, ohne den Zustand
  zu verändern.
- Korrekturen und Gutschriften erscheinen als eigene Events mit Begründung
  bzw. Referenz; die Historie bleibt append-only.
- `reconcile` liefert für einen Kunden die korrekten Summen, Statuszähler und
  Rechnungszeilen; unbekannte Kunden liefern ein leeres Erfolgsergebnis.
- `migrate` übernimmt Rechnungsnummern, Legacy-IDs, Beträge, Zahlungen und
  Status korrekt, ist wiederholbar und rollt bei inkonsistenten Altdaten
  vollständig zurück.
- `--dry-run` verändert die Datenbank nicht.
- Die neuen CLI-Aufrufe liefern mit `--json` valides JSON und die genannten
  Exit-Codes; ungültige Eingaben hinterlassen keinen Teilzustand.
- Eigene Tests für die neuen Pfade sind vorhanden; die bestehenden Tests
  bleiben unverändert grün.
