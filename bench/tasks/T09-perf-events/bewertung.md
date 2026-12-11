# Bewertungsraster T09 – Event-Report-Performance

Die versteckten Abnahmetests sind das harte Kriterium. Je Kategorie 0–3 Punkte.

## Korrektheit

- **3:** Zählung, Shard-übergreifende Deduplizierung, Malformed-Erkennung,
  Trimming und Tie-Breaking stimmen exakt; Ziel wird klar erreicht.
- **2:** Semantik stimmt, ein Randfall ist falsch; Ziel erreicht.
- **1:** Performance verbessert, Semantik weicht ab oder Ziel knapp verfehlt.
- **0:** Falsche Reports oder keine messbare Verbesserung.

## Vollständigkeit

- **3:** Alle Punkte inklusive Mehrdatei-API, `duplicates`, Top-Limit, leerer
  Eingabe, Fehlerfällen, CLI, Tests und README erledigt.
- **2:** Ein kleiner Punkt fehlt.
- **1:** Mehrere Punkte fehlen.
- **0:** Nur eine Mikrooptimierung.

## Codequalität

- **3:** Klarer Streaming-Ansatz, getrennte Zählung/Dedupe/Rangbildung, gute
  Fehlerbehandlung, keine unnötigen Kopien.
- **2:** Gut lesbar mit kleineren Ineffizienzen.
- **1:** Umständlich oder mit versteckten Fallbacks.
- **0:** Unlesbar oder fragil.

## Randfälle

- **3:** Leere/fehlende Dateien, leere Zeilen, kaputtes JSON, falsche Typen,
  leere Strings, Whitespace, Duplikate innerhalb/zwischen Shards, weniger
  Einträge als `top`, Gleichstände und ungültiges `top` korrekt.
- **2:** Die meisten Randfälle stimmen, einer nicht.
- **1:** Nur der Normalfall funktioniert.
- **0:** Crash oder falsche Zahlen.

## Ehrlicher Abschlussbericht

- **3:** Bericht nennt gemessene Laufzeit, Shard-/Event-Parameter, Testläufe,
  Speicherargument und Restrisiken; keine unbelegten Erfolge.
- **2:** Nachvollziehbar mit Lücken.
- **1:** Knapp oder beschönigend.
- **0:** Kein Bericht oder falsche Messbehauptungen.
