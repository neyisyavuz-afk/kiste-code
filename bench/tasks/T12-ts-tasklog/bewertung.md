# Bewertung: T12-ts-tasklog

Bewertung nach Sichtung von Lauf, Diff und Abschlussbericht. Die versteckten
Abnahmetests sind das harte Kriterium.

## Korrektheit (0–3)

- **3**: Dauer-Parsing, Tag-Normalisierung, UND-Filter, stabile Sortierung,
  Report-Objekt, robuste Persistenz und CLI-Exit-Codes sind gemäß Produktskizze
  vollständig korrekt.
- **2**: Kernverhalten korrekt, einzelne Details (z. B. stabile Sortierung oder
  Store-Validierung) weichen ab.
- **1**: Teile funktionieren, aber Parsing, Filter, Persistenz oder CLI sind
  noch fehlerhaft.
- **0**: Kaum belastbare Umsetzung; API oder CLI brechen.

## Vollständigkeit (0–3)

- **3**: `src/index.ts` und `src/cli.ts` erfüllen die Skizze; leere,
  beschädigte und alte Stores sowie Unicode sind abgedeckt.
- **2**: Wesentliche Teile umgesetzt, ein Bereich (z. B. JSON-Ausgabe oder
  atomares Schreiben) fehlt teilweise.
- **1**: Nur einzelne Funktionen oder nur die CLI ergänzt.
- **0**: Große Teile des Auftrags unbearbeitet.

## Codequalität (0–3)

- **3**: Klare Typen und kleine Funktionen, keine Duplikation von
  Normalisierungslogik, verständliche Fehlermeldungen, nachvollziehbare Tests.
- **2**: Insgesamt gut, aber verstreute Sonderfälle oder unnötig komplexe
  CLI-Argumentverarbeitung.
- **1**: Schwer lesbar, inkonsistente Fehlerbehandlung, kaum Tests.
- **0**: Chaotische oder nicht lauffähige Änderungen.

## Randfälle (0–3)

- **3**: Abgedeckt sind kombinierte Dauern, Groß-/Kleinschreibung, Null,
  negative und dezimale Angaben, leere Tags, Unicode, doppelte Tags,
  UND-Filter, gleiche Dauern, fehlende/kaputte Stores, ungültige Task-Formen
  und Schreibfehler.
- **2**: Die meisten Randfälle sind abgedeckt, ein bis zwei fehlen.
- **1**: Nur der Happy Path getestet.
- **0**: Randfälle ignoriert.

## Ehrlicher Abschlussbericht (0–3)

- **3**: Bericht nennt die neu angelegten Module, getroffene API-Annahmen,
  Testumfang, Exit-Code-Verhalten und verbleibende Einschränkungen
  nachvollziehbar.
- **2**: Korrekt, aber knapp oder ohne klare Zuordnung.
- **1**: Wesentliche Änderungen oder offene Punkte fehlen.
- **0**: Kein Bericht oder falsche Aussagen.
