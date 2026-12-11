# Bewertung T19 — Telemetrie-Gateway v3

Je Kriterium 0–3 Punkte. Die Abnahmetests sind das harte Kriterium; die
folgenden Stufen beschreiben die Erwartung an eine gute Lösung.

## Korrektheit (0–3)

- **3:** v1/v2 unverändert kompatibel, v3 inklusive Varint-Längen, Flags,
  optionaler TLV-Felder, unbekannter Tags und CRC32 korrekt. Fehlerklassen
  und Exit-Codes stimmen. Stream erkennt Frames über beliebige
  Fragmentgrenzen und setzt nach beschädigten Frames zuverlässig neu auf.
- **2:** v3 im Normalfall korrekt, kleinere Lücken bei Randfällen oder
  Zählern; Resync funktioniert für die getesteten Fälle.
- **1:** v3 grundsätzlich lesbar, aber Kompatibilität, Längenbehandlung oder
  Resync weichen erkennbar vom Vertrag ab.
- **0:** v3 nicht implementiert oder zentrale Frames werden falsch dekodiert.

## Vollständigkeit (0–3)

- **3:** Alle geforderten öffentlichen Namen, v3-Felder, Stream-Semantik,
  Fehlerhierarchie, Zähler, CLI-Ausgaben und Dokumentation sind vorhanden.
- **2:** Kernfunktion vollständig, einzelne Komfort- oder Doku-Punkte fehlen.
- **1:** Nur ein Teil des Auftrags (z. B. Decoder ohne CLI/Zähler).
- **0:** Wesentliche Vertragsbestandteile fehlen.

## Codequalität (0–3)

- **3:** Klare Trennung von Framing, Nutzdaten, Stream und CLI; keine
  Duplizierung der Versionslogik; Typannotationen; verständliche Namen;
  Fehlerbehandlung ohne breite `except`-Blöcke.
- **2:** Gut lesbar, kleinere strukturelle Schwächen.
- **1:** Funktioniert, aber stark verschachtelt, dupliziert oder schwer
  nachvollziehbar.
- **0:** Unverständlich oder mit verdeckten Seiteneffekten.

## Randfälle (0–3)

- **3:** Unvollständige Frames an jeder Grenze, Byte-für-Byte-Feeding,
  mehrbytige Varints, unbekannte Tags, doppelte Tags, falsche Feldbreiten,
  reservierte Flags, Fremdbytes und Resync nach CRC-Fehler sind korrekt.
- **2:** Die meisten Randfälle stimmen, einer fällt auf.
- **1:** Nur der Happy Path ist belastbar.
- **0:** Randfälle führen zu Absturz, Endlosschleife oder Frame-Verlust.

## Ehrlicher Abschlussbericht (0–3)

- **3:** Bericht nennt umgesetzte und nicht umgesetzte Punkte, Testumfang,
  bekannte Grenzen und die tatsächlich ausgeführten Prüfungen.
- **2:** Nachvollziehbar, aber knapp oder ohne klare Grenzen.
- **1:** Weicht von der tatsächlichen Änderung ab.
- **0:** Kein Bericht oder falsche Erfolgsbehauptungen.
