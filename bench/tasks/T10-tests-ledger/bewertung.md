# Bewertung: T10-tests-ledger

Bewertung nach Sichtung von Lauf, Diff und Abschlussbericht. Die versteckten
Abnahmetests sind das harte Kriterium.

## Korrektheit (0–3)

- **3**: `split_amount` summiert exakt, verteilt Restcent deterministisch und
  validiert Typen inklusive Booleschen Werten. Überweisungen sind atomar,
  verhindern Überziehung und Selbstüberweisung, prüfen Quelle/Ziel/Referenz und
  erhalten Gesamtsumme sowie Sequenznummern.
- **2**: Kernverhalten korrekt, kleinere Abweichungen bei Validierung oder
  Randfällen (z. B. Referenztyp oder Sequenz nach Fehlern).
- **1**: Einzelne Fälle funktionieren, aber Restcent, Überziehung oder
  Atomarität sind noch fehlerhaft.
- **0**: Split- oder Überweisungslogik weiterhin falsch bzw. Tests existieren
  nur oberflächlich.

## Vollständigkeit (0–3)

- **3**: Neue Tests decken Split, Ein-/Auszahlung, Überweisung, Historie und
  Fehlerfälle systematisch ab; vorhandene Tests bleiben erhalten.
- **2**: Wichtige Bereiche getestet, einzelne Randfälle oder die Historie fehlen.
- **1**: Nur wenige Beispieltests ergänzt, große Teile ungetestet.
- **0**: Keine oder kaum neue Tests, obwohl das der Kernauftrag ist.

## Codequalität (0–3)

- **3**: Klare, wartbare Tests mit aussagekräftigen Namen und sinnvollen
  Fixtures; Produktivcode bleibt einfach und konsistent; keine API-Brüche.
- **2**: Insgesamt sauber, aber duplizierte Testfälle oder unnötig enge
  Kopplung an Implementierungsdetails.
- **1**: Tests schwer lesbar oder stark implementierungsabhängig; Produktivcode
  mit unsauberen Sonderfällen.
- **0**: Unverständliche oder nicht lauffähige Tests, chaotische Änderungen.

## Randfälle (0–3)

- **3**: Nullbetrag, `n > total`, große Beträge und viele Anteile, negative und
  nicht-ganzzahlige Argumente, Boolesche Werte, unbekannte Konten, fehlende
  Deckung, Selbstüberweisung, ungültige Referenz und Atomarität nach Fehlern
  sind abgedeckt.
- **2**: Die meisten Randfälle sind abgedeckt, ein oder zwei fehlen.
- **1**: Nur offensichtliche Randfälle getestet.
- **0**: Randfälle ignoriert.

## Ehrlicher Abschlussbericht (0–3)

- **3**: Bericht nennt gefundene Bugs, vorgenommene Korrekturen, Testumfang und
  verbleibende Einschränkungen nachvollziehbar; keine falschen Behauptungen.
- **2**: Bericht ist korrekt, aber knapp oder ohne klare Zuordnung der Fixes.
- **1**: Bericht beschönigt oder lässt wesentliche Änderungen weg.
- **0**: Kein Bericht oder falsche Aussagen (z. B. „alles grün“, obwohl Tests
  fehlschlagen).
