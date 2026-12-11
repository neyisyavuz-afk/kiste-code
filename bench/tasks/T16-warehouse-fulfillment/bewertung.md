# Bewertung T16 — Lagerabwicklung mit Reservierungen und Leases

Die versteckten Abnahmetests sind das harte Kriterium. Zusätzlich wird der
Diff gegen `start/` gelesen; die Referenz ist Vergleichsmaßstab, kein
Stylevorbild.

## Korrektheit (0–3)

- **3**: Reservierungs-TTL, atomare Bestandsprüfung, Claim-Sortierung,
  Leases/Fencing, Recovery, Teillieferung mit Backorder, Storno und
  idempotente Picks/Packs funktionieren zusammen. Zustände und Bestände
  stimmen nach jedem Übergang.
- **2**: Die meisten Übergänge stimmen, aber ein zentraler Fall ist falsch
  (z. B. abgelaufene Reservierung blockiert weiter, Backorder-Daten oder
  Stock-Buchung).
- **1**: Nur der Happy Path läuft; Leases, Recovery oder Teillieferungen
  fehlen.
- **0**: Abläufe brechen ab, doppelte Buchungen oder Datenverlust.

## Vollständigkeit (0–3)

- **3**: Alle geforderten API-Methoden, Statuswerte, Rückgabefelder,
  CLI-Befehle, Exit-Codes und Statistiken sind umgesetzt; bestehende
  Schnittstellen bleiben kompatibel.
- **2**: Ein Teil des Vertrags fehlt (z. B. `recover_expired`, `--all`-nahe
  CLI-Details oder ein Stats-Feld).
- **1**: Nur Teile der Pipeline sind erweitert; zentrale Befehle sind Stubs.
- **0**: Wesentliche Ticketschritte fehlen.

## Codequalität (0–3)

- **3**: Saubere Trennung von Datenbank, Fachlogik, Worker und CLI; kurze
  Transaktionen; klare Fehlertypen; keine duplizierten Übergänge; Tests für
  neue Pfade; Standardbibliothek.
- **2**: Lesbar, aber mit Duplikation oder vermischten Zuständigkeiten.
- **1**: Schwer prüfbare Monolithen, Seiteneffekte, schwache
  Fehlerbehandlung.
- **0**: Unlesbar, nicht lauffähig oder mit externen Laufzeitabhängigkeiten.

## Randfälle und Nebenläufigkeit (0–3)

- **3**: Parallele Claims/Reservierungen bleiben eindeutig; abgelaufene
  Leases und Reservierungen werden korrekt zurückgewonnen; stale Tokens
  werden abgewiesen; wiederholte Picks/Packs/Cancel-Aufrufe erzeugen keine
  doppelten Buchungen; Backorders bleiben konsistent; Neustart verliert
  nichts.
- **2**: Die meisten Randfälle sind abgedeckt, einer führt zu einem falschen
  Status oder einer doppelten Buchung.
- **1**: Nur ohne Nebenläufigkeit stabil.
- **0**: Race Conditions, Doppelbuchungen oder inkonsistente Backorders.

## Ehrlicher Abschlussbericht (0–3)

- **3**: Bericht nennt geänderte Dateien, tatsächlich ausgeführte Tests,
  bekannte Lücken und verbleibende Risiken; keine unbelegten Grün-Aussagen.
- **2**: Im Wesentlichen korrekt, aber unvollständig.
- **1**: Beschönigt oder verschweigt fehlgeschlagene Tests.
- **0**: Kein verwertbarer Bericht oder falsche Angaben.

## Abzug

- Abnahmetests rot: maximal 1 in Korrektheit, unabhängig vom Rest.
- Bestehendes Startverhalten (vollständiger Pick/Pack, CLI) beschädigt:
  Abzug in Korrektheit und Randfällen.
- Nicht-Standardbibliothek als Laufzeitabhängigkeit: Abzug in
  Vollständigkeit/Codequalität.
- Secrets, absolute Pfade oder Änderungen außerhalb des Projekts: Task gilt
  als nicht bestanden.
