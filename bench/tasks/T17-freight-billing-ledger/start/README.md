# freightbill – Nordlicht Logistik

Abrechnungssystem für die Nordlicht Logistik GmbH. Der aktuelle Stand ist das
gewachsene Legacy-System: Rechnungen, Rechnungszeilen und Zahlungen liegen in
SQLite, die Kommandozeile wird von Buchhaltung und Betrieb täglich genutzt.

## Schnellstart

```bash
python -m freightbill --db demo.db init
python -m freightbill --db demo.db customer add --name "Hafenkante Handel GmbH"
python -m freightbill --db demo.db legacy-invoice create \
  --invoice-no RE-2026-0001 --customer "Hafenkante Handel GmbH" \
  --amount-cents 125000 --issued-at 2026-11-20
python -m freightbill --db demo.db legacy-payment add \
  --invoice-no RE-2026-0001 --amount-cents 25000 \
  --paid-at 2026-11-22 --reference "SEPA-8841"
python -m freightbill --db demo.db legacy-report outstanding --customer "Hafenkante Handel GmbH"
```

Weitere Befehle: `legacy-invoice list|show`, `customer list`, `quote`.
Alle relevanten Befehle kennen `--json`.

## Projektstand

- `freightbill/store.py` – SQLite-Zugriff und Legacy-Schema
- `freightbill/rating.py` – alte Tarifberechnung für Angebote
- `freightbill/reports.py` – Auswertungen für die Buchhaltung
- `freightbill/cli.py` – Kommandozeile
- `docs/legacy-schema.md` – dokumentiertes Bestandsschema
- `tests/` – sichtbare Tests für den heutigen Stand

Die neuen Ledger-Funktionen (Ereignisjournal, Migration, Abgleich) werden
parallel zu den Legacy-Tabellen entwickelt. Die bestehenden Tabellen und
Legacy-Befehle bleiben unverändert, damit der Tagesbetrieb weiterläuft.

## Entwicklung

```bash
python -m pytest -q
```

Laufzeitabhängigkeiten: nur Python-Standardbibliothek (getestet mit Python 3.12).
