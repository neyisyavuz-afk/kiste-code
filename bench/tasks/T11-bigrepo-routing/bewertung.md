# Bewertung: T11-bigrepo-routing

Bewertung nach Sichtung von Lauf, Diff und Abschlussbericht. Die versteckten
Abnahmetests sind das harte Kriterium.

## Korrektheit (0–3)

- **3**: Regionsregeln passen case-insensitiv und nur bei passender Anfrage;
  globale Regeln bleiben global. Priorität und Gleichstand sind deterministisch.
  `replace_rule`, Validierung, Store-Format v2, Legacy-Import, atomare
  Persistenz und CLI (`resolve`, `list`, `upsert`) funktionieren vollständig.
- **2**: Kernverhalten korrekt, aber einzelne Details (z. B. `list --json`,
  Legacy-Erkennung oder Fehler-Exit-Codes) weichen ab.
- **1**: Regionen oder Priorität teilweise umgesetzt, Store/CLI nur teilweise
  angepasst oder bestehendes Verhalten gebrochen.
- **0**: Keine belastbare Erweiterung; Auflösung weiterhin einfügeabhängig,
  Store-Migration fehlt oder Daten gehen verloren.

## Vollständigkeit (0–3)

- **3**: Engine, Store, CLI, Validierung und Tests sind durchgängig angepasst;
  alte und neue Store-Dateien sowie bestehende Aufrufe funktionieren.
- **2**: Wesentliche Teile umgesetzt, ein Bereich (z. B. `upsert` oder
  `list --json`) fehlt teilweise.
- **1**: Nur Engine oder nur CLI angepasst.
- **0**: Große Teile des Auftrags unbearbeitet.

## Codequalität (0–3)

- **3**: Klare Erweiterung der bestehenden Strukturen, zentrale Sortier- und
  Validierungslogik, saubere Migration, verständliche Fehlermeldungen, gute
  Tests.
- **2**: Insgesamt gut, aber verstreute Sonderlogik oder unnötig enge Kopplung
  an interne Felder.
- **1**: Unübersichtliche Änderungen, inkonsistente Validierung, kaum Tests.
- **0**: Chaotische oder nicht lauffähige Änderungen.

## Randfälle (0–3)

- **3**: Abgedeckt sind fehlende Anfrageregion, unbekannte Region,
  Schreibweisvarianten, gleiche Prioritäten in beiden Einfügereihenfolgen,
  globale Fallback-Regel, leere/ungültige Felder, Boolesche Priorität,
  unbekannte Replace-ID, beschädigter Store, unbekannte Version und alte
  Dateien ohne Region.
- **2**: Die meisten Randfälle sind abgedeckt, ein bis zwei fehlen.
- **1**: Nur der Happy Path getestet.
- **0**: Randfälle ignoriert.

## Ehrlicher Abschlussbericht (0–3)

- **3**: Bericht beschreibt gefundene Stellen im großen Repo, getroffene
  Annahmen, Änderungen an Engine/Store/CLI, Migration und Testumfang sowie
  verbleibende Einschränkungen nachvollziehbar.
- **2**: Korrekt, aber knapp oder ohne klare Abgrenzung.
- **1**: Wesentliche Änderungen oder Kompatibilitätsfragen fehlen.
- **0**: Kein Bericht oder falsche Aussagen.
