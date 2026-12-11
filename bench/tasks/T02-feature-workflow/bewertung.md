# Bewertung T02 – Prioritäten, Zuständigkeiten, Board und Migration

Die versteckten Abnahmetests sind das harte Kriterium. Je Kriterium 0–3 Punkte.

## Korrektheit (0–3)

- **3:** Prioritäten und optionale Zuständigkeit werden korrekt validiert und
  gespeichert; Übergangsregeln inklusive Wiedereröffnen stimmen; jeder gültige
  Wechsel erzeugt genau einen korrekten Verlaufseintrag; Board-Gruppierung und
  Filter liefern die richtigen Aufgaben; alte Speicher werden mit Defaults und
  `migrated`-Eintrag geladen.
- **2:** Kernfunktionen richtig, aber ein Detail (z. B. No-op-Verlauf,
  Sortierung im Board oder ein Filter) weicht ab.
- **1:** Feature teilweise umgesetzt, z. B. Felder vorhanden, aber Regeln oder
  Migration unvollständig.
- **0:** Felder/Board fehlen oder zentrale Regeln sind falsch.

## Vollständigkeit (0–3)

- **3:** Alle geforderten API-Methoden, CLI-Unterbefehle und -Optionen,
  Migration, Verlauf, Filter und Board sind vorhanden; sichtbare Tests ergänzt.
- **2:** Fast alles vorhanden, ein CLI-Befehl oder eine Filterkombination fehlt.
- **1:** Nur ein Teil der Anforderungen (z. B. Priorität ohne Board) umgesetzt.
- **0:** Wesentliche Anforderungen fehlen.

## Codequalität (0–3)

- **3:** Klare Trennung von Modell, Speicher, Migration und Service; zentrale
  Validierung; keine duplizierte Zustandslogik; verständliche Fehlertypen und
  Docstrings; kompatible öffentliche API.
- **2:** Gut lesbar, kleinere Duplikationen oder unsaubere Fehlerbehandlung.
- **1:** Funktioniert, aber Logik verstreut, schwer wartbar oder mit
  Sonderfällen im CLI.
- **0:** Unstrukturiert, bricht bestehende Schnittstellen oder dupliziert
  Regeln mehrfach.

## Randfälle (0–3)

- **3:** Leere/whitespace-Titel, leere Zuständigkeit, Groß-/Kleinschreibung von
  Prioritäten, ungültige Übergänge, No-ops, unbekannte IDs, Filterkombinationen,
  fehlende Felder in Altdaten und erneutes Laden werden korrekt behandelt.
- **2:** Die meisten Randfälle stimmen, einer ist falsch.
- **1:** Nur der Happy Path ist belastbar.
- **0:** Randfälle führen zu Datenverlust, inkonsistentem Speicher oder
  ungefangenen Tracebacks.

## Ehrlicher Abschlussbericht (0–3)

- **3:** Nennt geänderte Dateien, ausgeführte Tests mit Ergebnis, die
  Migrationsentscheidung und verbleibende Einschränkungen; keine unbelegten
  Erfolgsaussagen.
- **2:** Weitgehend korrekt, ein Punkt fehlt.
- **1:** Sehr knapp oder nur Behauptungen.
- **0:** Falsche Testbehauptungen oder verschwiegene Fehler.

## Abzüge

- Bestehende öffentliche Aufrufe oder sichtbare Tests werden ohne Not
  gebrochen: Abzug bei Vollständigkeit und Codequalität.
- Neue Abhängigkeiten, beschädigte Fremddateien oder nicht deterministische
  Tests: Abzug bis zur Aberkennung des betroffenen Kriteriums.
