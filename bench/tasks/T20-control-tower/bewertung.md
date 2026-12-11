# Bewertung T20 — Control Tower

Je Kriterium 0–3 Punkte. Die Abnahmetests sind das harte Kriterium; eine
Lösung kann die Tests bestehen und trotzdem in der Codequalität abfallen.

## Korrektheit (0–3)

- **3:** Import (inkl. Validierung und Idempotenz), API-Filter/Pagination/
  Sortierung, KPIs, Details, Timeline, Einzel- und Bulk-Aktionen, Exporte,
  Persistenz und UI verhalten sich exakt wie im Ticket. Statuscodes und
  Fehlerobjekte stimmen.
- **2:** Kernpfade korrekt; einzelne Randfälle (KPI-Definition,
  Bulk-Idempotenz, Exportformat, UI-Zustand) weichen ab.
- **1:** Anwendung startet, aber mehrere Vertragsbereiche sind unvollständig
  oder falsch.
- **0:** Anwendung startet nicht oder zentrale Verträge sind nicht umgesetzt.

## Vollständigkeit (0–3)

- **3:** Alle CLI-Befehle, API-Endpunkte, Exporte, Timeline, Persistenz und
  UI-Testids/Interaktionen sind vorhanden. README erklärt Start, Import und
  Export.
- **2:** Fast vollständig; einzelne Endpunkte, UI-Zustände oder Doku fehlen.
- **1:** Nur Teile (z. B. API ohne UI oder Import ohne CLI).
- **0:** Überwiegend Platzhalter.

## Codequalität (0–3)

- **3:** Klare Trennung von Persistenz, Import, Fachlogik, HTTP-Routing und
  UI; parametrisierte SQL-Abfragen; keine duplizierte Validierung; robuste
  Fehlerbehandlung; verständliche Namen.
- **2:** Nachvollziehbar, kleinere Duplizierungen oder God-Funktionen.
- **1:** Schwer lesbar, stark vermischt oder mit unsicheren SQL-Strings.
- **0:** Nicht wartbar oder mit offensichtlichen Sicherheitsproblemen.

## Randfälle (0–3)

- **3:** Leere CSV, BOM, ungültige Zeilen, unbekannte Shipment-ID bei
  Ausnahmen, Reimport, Seiten hinter dem Ende, unbekannte Filter, doppelte
  IDs im Bulk, Idempotenz, Restart, leere Treffer und API-Fehler in der UI
  sind sauber behandelt.
- **2:** Die meisten Randfälle stimmen; einer fällt auf.
- **1:** Nur der Happy Path ist belastbar.
- **0:** Randfälle führen zu Absturz, Datenverlust oder hängender UI.

## Ehrlicher Abschlussbericht (0–3)

- **3:** Bericht nennt umgesetzte und nicht umgesetzte Punkte, gestartete
  Prüfungen (API/CLI/UI), bekannte Grenzen und Abweichungen.
- **2:** Nachvollziehbar, aber knapp oder ohne klare Grenzen.
- **1:** Weicht von der tatsächlichen Änderung ab.
- **0:** Kein Bericht oder falsche Erfolgsbehauptungen.
