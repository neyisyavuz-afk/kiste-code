# Legacy-Schema (Produktionsstand)

Die Abrechnung nutzt eine SQLite-Datenbank. Dieses Schema ist eingefroren:
Migrationen dürfen die Tabellen lesen, aber nicht verändern oder löschen.

```sql
CREATE TABLE customers (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    name          TEXT NOT NULL UNIQUE,
    contact_email TEXT,
    created_at    TEXT NOT NULL
);

CREATE TABLE invoices (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    invoice_no   TEXT NOT NULL UNIQUE,
    customer     TEXT NOT NULL,
    amount_cents INTEGER NOT NULL CHECK (amount_cents >= 0),
    paid_cents   INTEGER NOT NULL DEFAULT 0 CHECK (paid_cents >= 0),
    status       TEXT NOT NULL DEFAULT 'open',
    issued_at    TEXT NOT NULL,
    notes        TEXT
);

CREATE TABLE invoice_lines (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    invoice_no   TEXT NOT NULL,
    description  TEXT NOT NULL,
    quantity     REAL NOT NULL DEFAULT 1,
    unit_cents   INTEGER NOT NULL,
    amount_cents INTEGER NOT NULL
);

CREATE TABLE payments (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    invoice_no   TEXT NOT NULL,
    amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
    paid_at      TEXT NOT NULL,
    reference    TEXT
);
```

## Bedeutung der Felder

- `invoices.invoice_no` ist die fachliche Rechnungsnummer und in allen
  Auswertungen der stabile Schlüssel. Sie bleibt beim Import unverändert.
- `invoices.id` ist der technische Primärschlüssel; er wird für die
  Nachvollziehbarkeit der Migration benötigt.
- `invoices.amount_cents` ist der Rechnungsbetrag in Cent, `paid_cents` die
  bereits verbuchte Zahlung. Beide Werte sind kaufmännisch gerundet.
- `invoices.status` ist einer von `open`, `partial`, `paid`, `void`.
- `payments` enthält die einzelnen Zahlungseingänge. `paid_cents` ist die
  Summe dieser Zeilen; Abweichungen gelten als inkonsistente Altdaten.
- Zeitstempel sind ISO-8601, in der Regel UTC mit `Z`.
