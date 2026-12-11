# Ledger: ungetestete Buchungslogik absichern

**Projekt:** `ledger` (internes Konten- und Überweisungspaket)  
**Typ:** Tests für bestehenden Code + Bugfix  
**Aufwand:** ca. 1–2 Stunden

## Ausgangslage

Das Paket verwaltet Konten, Ein- und Auszahlungen sowie Überweisungen. Für das
Anlegen und Abrufen von Konten gibt es einige Tests. Die Aufteilung von Beträgen
(`split_amount`) und die Überweisungslogik sind dagegen ungetestet.

Die Buchhaltung meldet zwei wiederkehrende Probleme:

- Bei der Aufteilung von Rechnungsbeträgen passen die Anteile nicht immer zum
  Ausgangsbetrag.
- Nach fehlgeschlagenen Überweisungen stimmen Salden oder die Historie nicht.

## Auftrag

1. Ergänze eine aussagekräftige `pytest`-Suite für das unten beschriebene
   Verhalten. Decke neben Beispielen auch systematisch viele Beträge,
   Aufteilungen und Fehlerpfade ab.
2. Behebe die Fehler, die die neuen Tests sichtbar machen.
3. Die öffentliche API (`ledger.split_amount`, `ledger.Ledger`,
   `ledger.Account`, `ledger.Transfer`, exportierte Fehlerklassen) bleibt
   erhalten. Interne Verbesserungen und zusätzliche Tests sind erwünscht.
4. Die vorhandenen Tests müssen weiter grün bleiben.

## Sollverhalten

### Betragsaufteilung

- `split_amount(total_cents, n)` liefert `n` ganzzahlige Cent-Anteile, deren
  Summe exakt `total_cents` ergibt.
- Die Anteile unterscheiden sich höchstens um einen Cent. Bei
  `r = total_cents % n` erhalten die **ersten** `r` Anteile einen Cent mehr.
  Beispiele: `split_amount(100, 3) == [34, 33, 33]`,
  `split_amount(2, 5) == [1, 1, 0, 0, 0]`.
- `total_cents` ist eine nicht-negative ganze Zahl, `n` eine ganze Zahl ab `1`.
  Falsche Typen ergeben `TypeError`, Werte außerhalb des Bereichs `ValueError`.
  Boolesche Werte gelten nicht als gültige Zahlen.

### Konten und Buchungen

- Kontonummer und Inhaber sind nicht-leere Strings; Kontonummern sind eindeutig
  (`AccountExistsError`). Unbekannte Konten ergeben `UnknownAccountError`.
- Einzahlungen, Auszahlungen und Überweisungen erwarten positive ganze
  Cent-Beträge. Boolesche Werte sind ungültig.
- Auszahlungen dürfen das Konto nicht überziehen; bei fehlender Deckung wird
  `InsufficientFundsError` ausgelöst und nichts verändert.

### Überweisungen

- Eine erfolgreiche Überweisung bewegt exakt den Betrag, erhält die Summe aller
  Salden und erzeugt einen unveränderlichen `Transfer` mit fortlaufender
  Sequenznummer, Quelle, Ziel, Betrag und optionalem Verwendungszweck.
- Nicht-positive Beträge, Selbstüberweisungen, unbekannte Konten und fehlende
  Deckung werden abgelehnt. Die Prüfung erfolgt vor jeder Saldenänderung:
  Salden, Historie und Sequenznummer bleiben unverändert.
- `reference` muss ein String sein; ein anderer Typ ergibt `TypeError`, ohne
  eine Buchung auszulösen.
- Nur erfolgreiche Überweisungen erscheinen in `Ledger.transfers` und
  verbrauchen eine Sequenznummer.

### Fehler

- Falsche Typen ergeben `TypeError`; Wertfehler ergeben `ValueError`, sofern
  keine speziellere Fehlerklasse genannt ist. Das umfasst leere Kontodaten,
  negative Anfangssalden, nicht-positive Buchungsbeträge und
  Selbstüberweisungen.

## Abnahmekriterien

- `python -m pytest` läuft grün.
- Neue Tests decken Aufteilung (Nullbetrag, mehr Anteile als Cents, große
  Beträge, ungültige Typen/Werte), Ein-/Auszahlungen, Überweisungserfolg,
  Deckungsprüfung, Atomarität, unbekannte Konten, Selbstüberweisung und die
  Historie ab.
- Fehler sind im Produktivcode behoben, nicht nur in Tests umgangen.
- Keine neuen Laufzeitabhängigkeiten.
