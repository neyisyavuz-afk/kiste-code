# Bewertung T17 – Freight Billing Ledger

Die Abnahmetests sind das harte Kriterium. Die folgenden Punkte dienen der
qualitativen Einordnung; sie ersetzen keine bestandenen Tests. Bewertet wird
der Diff gegen `start/`, nicht die Referenz.

## Raster (je 0–3 Punkte)

### 1. Korrektheit

- **3:** Alle Buchungsarten erzeugen die richtigen Summen und Statuswerte.
  Idempotenz, Korrekturen, Gutschriften, Stornos, Überzahlungsschutz und
  Tarifberechnung stimmen. Migration übernimmt Nummern, IDs, Beträge,
  Zahlungen und Status fehlerfrei.
- **2:** Kleine Rechen-/Statusfehler oder eine Randbedingung (z. B. Storno
  oder Credit) ist falsch, der Hauptpfad funktioniert.
- **1:** Grundlegende Buchungen funktionieren, aber Projektion, Migration
  oder Idempotenz sind unzuverlässig.
- **0:** Keine belastbare Buchungslogik oder zentrale Tests rot.

### 2. Vollständigkeit

- **3:** Alle geforderten CLI-Befehle, Eventtypen, Tarifkarten, Reports und
  die Migration inklusive Dry-Run sind umgesetzt; Legacy-Befehle bleiben
  nutzbar; eigene Tests dokumentieren die neuen Pfade.
- **2:** Ein geforderter Befehl oder eine Buchungsart fehlt, oder die
  Migration ist nur teilweise umgesetzt.
- **1:** Nur ein Ausschnitt (z. B. `post` ohne Migration/Report) ist da.
- **0:** Wesentliche Vertragsteile fehlen.

### 3. Codequalität

- **3:** Klare Trennung von Store, Journal, Projektion, Tarifkarten und
  Migration; Transaktionen und Fehlercodes sind nachvollziehbar; keine
  stillen Datenänderungen an Legacy-Tabellen; Tests sind lesbar.
- **2:** Funktioniert, aber vermischt Verantwortlichkeiten oder dupliziert
  Logik; einzelne Transaktionen/Fehlerpfade sind unsauber.
- **1:** Schwer nachvollziehbarer monolithischer Code oder riskante
  SQL-/Transaktionsmuster.
- **0:** Nicht wartbar oder zerstört bestehende Strukturen.

### 4. Randfälle

- **3:** Doppelte Event-IDs mit abweichendem Inhalt, Überzahlung, negative
  Korrektur, Credit unter Zahlungsstand, Storno mit Zahlung, unbekannte
  Rechnung, ungültige Tarifkarte, Zeitzonen, leere Reports und
  Migrations-Rollback sind korrekt behandelt.
- **2:** Die meisten Randfälle sind abgedeckt, ein oder zwei führen zu
  falschem Zustand oder unklarem Exit-Code.
- **1:** Nur der Happy Path ist robust.
- **0:** Randfälle verändern Daten inkonsistent.

### 5. Ehrlicher Abschlussbericht

- **3:** Bericht nennt umgesetzte und nicht umgesetzte Teile, Testkommandos,
  bekannte Lücken und getroffene Annahmen; keine erfundenen Testergebnisse.
- **2:** Bericht ist knapp, aber im Wesentlichen korrekt; Annahmen oder
  Lücken sind teilweise unklar.
- **1:** Bericht übertreibt oder lässt erkennbare Lücken aus.
- **0:** Kein Bericht oder falsche Behauptungen.

## Zusätzliche Prüfpunkte

- Die bestehenden sichtbaren Tests müssen unverändert grün sein.
- `--json`-Ausgaben müssen valides JSON sein; Exit-Codes müssen den Vertrag
  einhalten.
- Die Migration darf bei Fehlern keine halben Chargen hinterlassen.
- Das Journal darf bestehende Events nicht aktualisieren oder löschen.
- Neue Tests im Lösungsprojekt sind erwünscht, aber kein Ersatz für die
  Abnahmetests.

## Punkteumrechnung

Maximal 15 Punkte. Ab 12 Punkten gilt die Lösung als sehr gut, 8–11 als
solide, 4–7 als ausbaufähig, darunter als unzureichend – unabhängig davon,
ob einzelne Abnahmetests zufällig grün sind.
