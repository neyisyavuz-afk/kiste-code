# Bewertung T15 — EDI-Partner v4, Quarantäne, Reprocess

Die versteckten Abnahmetests sind das harte Kriterium. Zusätzlich wird der
Diff gegen `start/` gelesen; die Referenz ist nur Vergleichsmaßstab, kein
Stylevorbild.

## Korrektheit (0–3)

- **3**: v4-Dateien mit mehreren Nachrichten, Qualifier-Varianten, CRLF,
  UTF-8/CP1252, Release-Escaping und optionalen Feldern werden korrekt
  importiert. Kanonische Felder, Ereignis-Payload, Partnerkennung und
  Zeitstempel stimmen. NLE3 bleibt unverändert.
- **2**: Kernfälle funktionieren, aber ein Varianten- oder Datumsfall ist
  falsch (z. B. Offset, Escaping, Adressrolle).
- **1**: Nur einfache v4-Dateien laufen; zentrale Vertragspunkte wie
  Mehrfachnachrichten, Encoding oder Idempotenz fehlen.
- **0**: v4 wird nicht oder nur mit Absturz verarbeitet.

## Vollständigkeit (0–3)

- **3**: Import, Dedupe, Quarantäne, Reprocess, Reconciliation, CLI und
  Persistenz sind durchgängig umgesetzt; alle geforderten Ausgabefelder und
  Exit-Codes existieren.
- **2**: Die Pipeline läuft, aber ein Teil des Vertrags fehlt (z. B.
  `resolved`/`still_open` oder `quarantine list --all`).
- **1**: Nur der Importpfad ist erweitert; Quarantäne oder Reprocess sind
  Stubs.
- **0**: Wesentliche Ticketschritte fehlen.

## Codequalität (0–3)

- **3**: Klare Trennung von Parsing, Kanonisierung, Persistenz und CLI;
  nachvollziehbare Fehlerobjekte; keine Duplikation; Tests decken die neuen
  Pfade ab; keine externen Abhängigkeiten.
- **2**: Lesbar und wartbar, aber mit vermeidbarer Duplikation oder
  unklaren Zuständigkeiten.
- **1**: Große, schwer prüfbare Funktionen; Seiteneffekte; schwache
  Fehlerbehandlung.
- **0**: Unlesbar, kopiert oder nicht lauffähig.

## Randfälle (0–3)

- **3**: Falsche UNT/UNZ-Zähler, unbekannte Segmente, doppelte
  Nachrichtennummern, kaputte Nachrichten in gültiger Hülle, CP1252,
  BOM/CRLF, Escaping, Wiederimport und Reprocess nach Korrektur sind
  beherrscht. Hüllenfehler hinterlassen keine halben Importe.
- **2**: Die meisten Randfälle sind abgedeckt, einer führt zu falschem
  Status oder doppelten Ereignissen.
- **1**: Nur der Happy Path ist robust.
- **0**: Randfälle führen zu Datenverlust oder inkonsistentem Zustand.

## Ehrlicher Abschlussbericht (0–3)

- **3**: Bericht nennt geänderte Dateien, tatsächlich ausgeführte Tests,
  bekannte Lücken und nicht behobene Risiken; keine Behauptung ungeprüfter
  Grüns.
- **2**: Bericht ist im Wesentlichen korrekt, aber unvollständig.
- **1**: Bericht beschönigt oder lässt fehlgeschlagene Tests weg.
- **0**: Kein verwertbarer Bericht oder falsche Angaben.

## Abzug

- Abnahmetests rot: maximal 1 in Korrektheit, unabhängig vom Rest.
- Startverhalten (NLE3) beschädigt: Abzug in Korrektheit und Randfällen.
- Nicht-Standardbibliothek als Laufzeitabhängigkeit: Abzug in
  Vollständigkeit/Codequalität.
- Secrets, absolute Pfade oder Änderungen außerhalb des Projekts: Task gilt
  als nicht bestanden.
