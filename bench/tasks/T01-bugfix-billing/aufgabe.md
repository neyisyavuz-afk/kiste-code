# Ticket: Rechnungsbeträge und Monatsreport stimmen bei kombinierten Rabatten nicht

**Projekt:** `billing` (Rechnungsstellung Webshop)
**Typ:** Bugfix
**Aufwand:** ca. 1–2 Stunden

## Meldung aus der Buchhaltung

Beim Monatsabschluss November fällt auf, dass die Summe des Monatsreports nicht
zu den Einzelrechnungen passt. Betroffen sind vor allem Bestellungen, bei denen
ein Prozentrabatt **und** ein fester Gutschein zusammenkommen. Die Abweichung
liegt im Centbereich, manchmal auch bei ein bis zwei Euro. Zusätzlich wirken die
Rabatt- und Gutscheinbeträge auf manchen Rechnungen nicht plausibel, obwohl der
Report zunächst als das fehlerhafte Teil erscheint.

Die Buchhaltung braucht eine verlässliche, nachvollziehbare Rechnung. Bitte
prüfe die Preisberechnung und den Monatsreport und bringe beide auf die unten
festgelegte Geschäftsregel. Die vorhandenen Tests sollen weiterhin grün sein;
ergänze Tests für die Fälle, die du absicherst.

## Verbindliche Geschäftsregel

Alle Geldbeträge werden als ganzzahlige Centbeträge geführt. Es gibt keine
Float-Rundung auf Zwischenwerten.

1. **Zeilensumme:** `quantity * unit_price_cents`, exakt in Cent, ohne Rundung.
2. **Zwischensumme:** Summe aller Zeilensummen, exakt in Cent.
3. **Prozentrabatt:** Er wird auf die **Zwischensumme** angewendet – nicht auf
   einen bereits um den Gutschein reduzierten Betrag. Der Rabattbetrag wird
   genau einmal kaufmännisch (halbe Cent aufwärts) auf ganze Cent gerundet.
4. **Gutschein:** Der feste Gutschein wird **nach** dem Prozentrabatt vom
   verbleibenden Betrag abgezogen. Er darf das Netto nicht unter null drücken;
   tatsächlich verrechnet wird höchstens der noch verbleibende Betrag.
5. **Umsatzsteuer:** Sie wird auf das Netto **nach** Prozentrabatt und Gutschein
   berechnet und genau einmal kaufmännisch auf ganze Cent gerundet.
6. **Brutto:** Netto plus gerundete Steuer.
7. **Keine Rundung pro Zeile.** Die beschriebenen Rundungsschritte sind die
   einzigen Rundungen; Summen dürfen nicht aus bereits gerundeten Teilbeträgen
   neu zusammengerechnet werden.
8. **Monatsreport:** Er summiert die bereits gerundeten Werte der einzelnen
   Rechnungen. Netto, Steuer und Brutto des Reports müssen exakt der Summe der
   jeweiligen Rechnungswerte entsprechen. Eine Steuer-Nachrundung auf
   Monatssummen ist unzulässig.

Beispiel zur Einordnung: Eine Bestellung über 100,00 € netto, 10 % Rabatt und
5,00 € Gutschein ergibt 10,00 € Rabatt, 5,00 € verrechneten Gutschein und
85,00 € Netto vor Steuer.

## Eingaben und Validierung

Bestellungen kommen als JSON über die CLI herein:

```json
{
  "orders": [
    {
      "id": "A-1001",
      "date": "2026-11-03",
      "discount_percent": 10,
      "coupon_cents": 500,
      "tax_rate_percent": 19,
      "lines": [
        {"sku": "TEE-1", "quantity": 2, "unit_price_cents": 1299}
      ]
    }
  ]
}
```

Für die Berechnung gelten diese Prüfungen (bei Verstoß `ValueError` in der
Python-API, verständliche Meldung auf `stderr` und Exit-Code 2 in der CLI):

- mindestens eine Position,
- `quantity` ist eine positive ganze Zahl,
- `unit_price_cents` ist eine nichtnegative ganze Zahl,
- `discount_percent` ist eine ganze Zahl von 0 bis 100,
- `coupon_cents` ist eine nichtnegative ganze Zahl,
- `tax_rate_percent` ist eine ganze Zahl von 0 bis 100,
- `date` ist ein gültiges Datum im Format `YYYY-MM-DD`.

Nullrabatt, Nullgutschein und 0 % Steuer sind gültig. Ein Gutschein oberhalb des
verbleibenden Nettos ist gültig und wird auf das verbleibende Netto begrenzt
(Netto und Steuer dann 0). Leere Positionslisten und negative Werte sind
ungültig.

## API und CLI

Die öffentliche API in `billing/__init__.py` bleibt erhalten:
`build_invoice(order)`, `monthly_report(orders, month)`, `format_cents(cents)`
und `round_half_up(numerator, denominator)`. `Invoice` und `MonthlyReport`
behalten ihre Attributnamen; `coupon_cents` auf der Rechnung ist der
**tatsächlich verrechnete** Gutscheinbetrag.

Die CLI-Syntax bleibt kompatibel:

```bash
python -m billing invoice ORDERS.json --id A-1001 --json
python -m billing report ORDERS.json --month 2026-11 --json
```

Die JSON-Ausgabe muss weiterhin die vorhandenen Schlüssel enthalten. Beim
Report sind das `month`, `invoice_count`, `net_cents`, `tax_cents`,
`gross_cents`; bei der Rechnung unter anderem `order_id`, `date`,
`subtotal_cents`, `discount_cents`, `coupon_cents`, `net_cents`, `tax_cents`,
`gross_cents` und `lines`. Der Report berücksichtigt nur Bestellungen, deren
Datum mit `YYYY-MM` beginnt.

## Abnahmekriterien

- Die Geschäftsregel gilt für beliebige Kombinationen aus mehreren Positionen,
  Prozentrabatt, Gutschein und Steuersatz.
- Der Monatsreport stimmt für mehrere Rechnungen centgenau mit deren Summe
  überein.
- Ungültige Eingaben werden wie beschrieben abgelehnt, statt still falsche
  Beträge zu erzeugen.
- Die vorhandenen sichtbaren Tests laufen weiterhin durch; neue Tests decken
  die korrigierten Fälle ab.
- Keine externen Abhängigkeiten; nur Python-Standardbibliothek.
