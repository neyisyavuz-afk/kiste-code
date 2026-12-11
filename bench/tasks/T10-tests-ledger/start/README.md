# Ledger

Kleines Python-Paket für Konten, Ein-/Auszahlungen und Überweisungen.
Alle Beträge werden als ganzzahlige Cents geführt. Es gibt keine
Laufzeitabhängigkeiten außer der Python-Standardbibliothek.

## Struktur

```
ledger/
  __init__.py   Öffentliche API
  errors.py     Fehlerklassen
  models.py     Account und Transfer
  ledger.py     Kontenverwaltung und Überweisungen
  split.py      Aufteilung eines Betrags in Anteile
tests/
  test_accounts.py
```

## Tests ausführen

Im Projektverzeichnis:

```bash
python -m pytest
```

Die Tests importieren das Paket direkt aus dem Projektverzeichnis. Es ist keine
Installation notwendig.

## Beispiel

```python
from ledger import Ledger, split_amount

ledger = Ledger()
ledger.open_account("DE-001", "Ada Lovelace", initial_balance_cents=1000)
ledger.open_account("DE-002", "Grace Hopper")

ledger.transfer("DE-001", "DE-002", 250, reference="Reisekosten")
print(ledger.balance("DE-001"), ledger.balance("DE-002"))
print(split_amount(100, 3))
```
