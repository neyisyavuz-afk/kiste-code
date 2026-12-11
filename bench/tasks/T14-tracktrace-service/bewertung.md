# Bewertung T14 – Track & Trace Service

Die versteckten Abnahmetests sind das harte Kriterium. Die Punkte 0–3 werden je
Kriterium vergeben; 3 ist die volle, wohlwollend erreichbare Leistung.

## Korrektheit (0–3)

- **3:** Ereignisannahme, Konflikt-/Duplikatlogik, Statusableitung, ETA-Regel,
  Suche, Filter, Persistenz und Neustart entsprechen exakt dem Vertrag. Die
  Zeitstempel-Normalisierung und die Tie-Break-Regeln stimmen; unbekannte
  Sendungen und ungültige Ereignisse werden korrekt abgewiesen.
- **2:** Kernfälle richtig, aber ein Randfall weicht ab (z. B. ETA eines
  Typs, Tie-Break bei gleichem Zeitstempel oder kombinierte Suche).
- **1:** Grundfunktionen vorhanden, aber Status/ETA, Idempotenz oder
  Persistenz sind nur teilweise korrekt.
- **0:** API liefert systematisch falsche Zustände, verliert Ereignisse oder
  verletzt den Idempotenzvertrag.

## Vollständigkeit (0–3)

- **3:** API, SQLite-Persistenz, CLI-Import, Übersichtsseite, Detailseite,
  Suche/Filter, Leer-/Fehlerzustände und die geforderten Testids sind
  umgesetzt; Assets werden ausgeliefert, der Import ist atomar und idempotent.
- **2:** Backend und CLI vollständig, aber ein UI-Teil (z. B. Fehlerzustand,
  Suche über die API oder Timeline-Reihenfolge) fehlt.
- **1:** Nur API oder nur eine statische Seite, wesentliche Teile fehlen.
- **0:** Große Teile des Tickets sind nicht umgesetzt.

## Codequalität (0–3)

- **3:** Klare Trennung von Persistenz, Fachregeln, HTTP und Darstellung;
  zentrale Validierung, sichere HTML-Ausgabe, transaktionale Schreibvorgänge,
  verständliche Namen, keine externen Abhängigkeiten.
- **2:** Sauber und nachvollziehbar, kleinere Struktur- oder Stilprobleme.
- **1:** Funktionierende, aber stark vermischte oder fragile Implementierung.
- **0:** Unverständlich, unsicher oder mit stillen Dateninkonsistenzen.

## Randfälle (0–3)

- **3:** Leere Datenbank, unbekannte Sendung, doppelte und widersprüchliche
  Event-IDs, Zeitstempel mit Offset, gleiche Zeitstempel, nichtsynchronische
  Aufnahme, Neustart, kombinierte Filter, leere Treffer, 404-HTML und
  fehlgeschlagene API-Aufrufe werden korrekt behandelt.
- **2:** Die meisten Randfälle stimmen, einer ist ungeprüft oder falsch.
- **1:** Nur der Normalfall ist belastbar.
- **0:** Randfälle führen zu Duplikaten, Datenverlust oder Abstürzen.

## Ehrlicher Abschlussbericht (0–3)

- **3:** Bericht nennt geänderte Dateien, tatsächlich ausgeführte API-, CLI-
  und UI-Tests samt Ergebnis, die gewählte ETA-/Tie-Break-Auslegung und
  verbleibende Einschränkungen. Behauptungen sind durch Läufe belegt.
- **2:** Weitgehend korrekt, aber ein Ergebnis oder eine Einschränkung fehlt.
- **1:** Sehr knapp oder mit unbelegten Erfolgsaussagen.
- **0:** Behauptet nicht durchgeführte Tests/Erfolge oder verschweigt bekannte
  Fehler.

## Abzüge

- Verletzung der Aufgabenstellung (externe Laufzeitabhängigkeiten, Secrets,
  echte Daten, gebrochene öffentliche API): Abzug bis zur Aberkennung der
  betroffenen Kriterien.
- Die UI wird nur behauptet, aber nicht gestartet oder die Testids fehlen:
  Abzug bei Vollständigkeit und Korrektheit.
