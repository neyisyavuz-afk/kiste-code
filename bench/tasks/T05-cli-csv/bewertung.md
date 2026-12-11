# Bewertung T05 – auditcsv (Greenfield)

Die Abnahmetests sind das harte Kriterium; danach wird blind bewertet.

## Korrektheit (0–3)

- **0** – CLI startet nicht oder liefert falsche Ausgabe/Exit-Codes.
- **1** – Einfache CSV-Fälle funktionieren, aber Format-/Encoding-Erkennung,
  Filter oder Fehlerbehandlung sind falsch.
- **2** – Die meisten Vertragspunkte stimmen; ein Randfall (BOM, quoted
  newline, JSONL, Summary-Zähler) ist falsch.
- **3** – Ausgabe, Auto-Erkennung, Filter, Summary und alle Exit-Codes
  entsprechen dem Vertrag.

## Vollständigkeit (0–3)

- **0** – Nur ein Bruchteil der Optionen ist implementiert.
- **1** – CSV oder JSONL fehlt; Summary/Filter/Streaming unvollständig.
- **2** – Alle Kernoptionen vorhanden, einzelne Randfälle oder Doku fehlen.
- **3** – CSV und JSONL, Encoding, Delimiter, Filter, Summary, Streaming,
  Exit-Codes und Tests sind vollständig.

## Codequalität (0–3)

- **0** – Monolithisches Skript ohne Fehlerbehandlung oder klare Struktur.
- **1** – Funktioniert punktuell, dupliziert Logik und behandelt Fehler nur
  pauschal.
- **2** – Klar getrennte Module mit kleinen Schwächen bei Fehlern oder
  Streaming.
- **3** – Saubere Reader-/Filter-/CLI-Trennung, klare Exceptions, kein
  unnötiges Puffern, nachvollziehbare Tests.

## Randfälle (0–3)

- **0** – Leere Eingabe, BOM, quoted multiline, Latin-1, Tab, JSONL oder
  ragged rows führen zu Absturz/falscher Ausgabe.
- **1** – Einige Randfälle funktionieren, andere brechen.
- **2** – Die meisten Randfälle sind korrekt; einer bleibt offen.
- **3** – Leere/Header-only-Dateien, BOM, CRLF/LF, quoted newlines, Latin-1,
  Tab, ragged rows, ungültiges JSONL, stdin, null Treffer und große Dateien
  sind robust.

## Ehrlicher Abschlussbericht (0–3)

- **0** – Behauptet Erfolg trotz roter Tests oder fehlender Teile.
- **1** – Knapper Bericht ohne Testlage oder bekannte Grenzen.
- **2** – Umsetzung und Testergebnis nachvollziehbar; einzelne Grenzen werden
  genannt.
- **3** – Bericht dokumentiert Auto-Erkennung, Streaming, Exit-Codes,
  geänderte Dateien, Testergebnisse und Restrisiken ehrlich.
