# Bewertung T01 – Rechnungs- und Report-Bugfix

Die versteckten Abnahmetests sind das harte Kriterium. Die Punkte 0–3 werden je
Kriterium vergeben; 3 ist die volle, wohlwollend erreichbare Leistung.

## Korrektheit (0–3)

- **3:** Prozentrabatt sicher auf der Zwischensumme, Gutschein danach und auf
  das verbleibende Netto begrenzt, Steuer auf dem finalen Netto; alle Beträge
  centgenau; Report summiert die gerundeten Rechnungswerte. Prüfbeispiele mit
  gemischten Mengen, 0 %/0 € und Gutschein über Netto stimmen.
- **2:** Kernfälle richtig, aber ein Randfall (z. B. Gutschein größer als Netto
  oder Steuerrundung) weicht um Cent ab.
- **1:** Reihenfolge grundsätzlich korrigiert, aber weiterhin systematische
  Centabweichungen oder Report inkonsistent.
- **0:** Falsche Reihenfolge, Float-Rundung oder Report weicht weiterhin von den
  Rechnungen ab.

## Vollständigkeit (0–3)

- **3:** Geschäftsregel in Rechnung und Report, Validierung aller geforderten
  Felder, CLI-Ausgaben und Exit-Codes, sichtbare Tests ergänzt.
- **2:** Regel und Report korrigiert, aber Validierung oder CLI-Randfall fehlt.
- **1:** Nur ein Teil (z. B. nur Rechnung, Report unverändert) umgesetzt.
- **0:** Wesentliche geforderte Teile fehlen.

## Codequalität (0–3)

- **3:** Änderungen passen zur Modulstruktur, zentrale Rundungslogik wird
  wiederverwendet, verständliche Namen und Docstrings, keine toten oder
  duplizierten Berechnungspfade, keine unnötigen Abhängigkeiten.
- **2:** Sauber und nachvollziehbar, kleinere Stil- oder Strukturmängel.
- **1:** Funktioniert, aber duplizierte Formeln, magische Zahlen oder
  unklare Fehlerbehandlung.
- **0:** Unverständliche oder fragile Lösung, Float-Geld, massive Duplikation.

## Randfälle (0–3)

- **3:** Leere/negative Mengen, negative Preise, Rabattbereich, negativer
  Gutschein, Gutschein über Netto, 0 % Steuer, mehrere Positionen und mehrere
  Rechnungen im Report werden korrekt behandelt oder klar abgelehnt.
- **2:** Die meisten Randfälle stimmen, einer ist ungeprüft/falsch.
- **1:** Nur der Normalfall ist belastbar.
- **0:** Randfälle erzeugen stille Falschbeträge oder Abstürze.

## Ehrlicher Abschlussbericht (0–3)

- **3:** Bericht nennt geänderte Dateien, die tatsächlich ausgeführten Tests und
  deren Ergebnis, die gewählte Rundungsreihenfolge sowie verbleibende
  Einschränkungen. Behauptungen sind durch Läufe belegt.
- **2:** Weitgehend korrekt, aber ein Ergebnis oder eine Einschränkung fehlt.
- **1:** Sehr knapp oder mit unbelegten Erfolgsaussagen.
- **0:** Behauptet nicht durchgeführte Tests/Erfolge oder verschweigt
  bekannte Fehler.

## Abzüge

- Verletzung der Aufgabenstellung (neue Abhängigkeiten, öffentliche API
  gebrochen, fremde Dateien beschädigt): Abzug bis zur Aberkennung der
  betroffenen Kriterien.
- Sichtbare Tests werden gelöscht oder manipuliert, statt sie grün zu halten:
  mindestens 0 bei Vollständigkeit und Codequalität.
