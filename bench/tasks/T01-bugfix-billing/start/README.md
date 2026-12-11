# billing

Kleine Rechnungs- und Monatsreport-Bibliothek für einen Webshop. Alle Geldbeträge
werden als ganzzahlige Centbeträge geführt, damit keine Binärkommazahlen in die
Buchhaltung geraten.

## Voraussetzungen

- Python 3.10 oder neuer
- Keine externen Abhängigkeiten
- Für die Tests: `pytest` (im Projekt-venv vorhanden)

## Tests

```bash
python -m pytest -q
```

## Kommandozeile

```bash
# Eine Rechnung als JSON ausgeben
python -m billing invoice examples/orders.json --id A-1001 --json

# Eine Rechnung als Text ausgeben
python -m billing invoice examples/orders.json --id A-1001

# Monatsreport als JSON
python -m billing report examples/orders.json --month 2026-11 --json

# Monatsreport als Text
python -m billing report examples/orders.json --month 2026-11
```

Die Befehle lesen eine JSON-Datei mit einem Objekt `{"orders": [...]}`. Jede
Bestellung hat `id`, `date` (`YYYY-MM-DD`), `discount_percent`, `coupon_cents`,
`tax_rate_percent` und `lines`. Eine Zeile besteht aus `sku`, `quantity` und
`unit_price_cents`.

## Paketstruktur

- `billing/money.py` – Centformatierung und kaufmännisches Runden
- `billing/pricing.py` – Summen, Rabatte, Gutschein und Umsatzsteuer
- `billing/invoice.py` – Rechnungsdatensätze und `build_invoice(order)`
- `billing/report.py` – Monatsauswertung über mehrere Rechnungen
- `billing/cli.py` – Kommandozeile

## Öffentliche Python-API

```python
from billing import build_invoice, monthly_report, format_cents, round_half_up

invoice = build_invoice(order)
invoice.gross_cents
report = monthly_report(orders, "2026-11")
report.gross_cents
```

`build_invoice` und `monthly_report` akzeptieren die rohen Bestell-Dictionaries
aus der JSON-Datei. `Invoice.as_dict()` und `MonthlyReport.as_dict()` liefern die
Strukturen, die auch die CLI mit `--json` ausgibt.
