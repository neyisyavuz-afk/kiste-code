# Betriebsnotizen Abrechnung

## Monatsabschluss

1. `legacy-report outstanding` prüfen.
2. Offene Rechnungen mit der Buchhaltung abgleichen.
3. Zahlungseingänge aus dem Banklauf als `legacy-payment add` erfassen.
4. Rechnungen mit Status `paid` nicht mehr ändern.

## Bekannte Eigenheiten

- Stornierte Rechnungen (`void`) bleiben mit ihrem Betrag in der Tabelle,
  zählen aber nicht zum offenen Saldo.
- Die Rechnungsnummer ist führend relevant; die technische ID darf sich bei
  einem Import nicht ändern.
- Es gibt keine echte Fälligkeit. Für Mahnläufe wird ersatzweise das
  Rechnungsdatum verwendet.
- Tarife werden für Angebote genutzt, nicht rückwirkend für Altrechnungen.
