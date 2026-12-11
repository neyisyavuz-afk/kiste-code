# Bewertungsraster T08 – Kontaktparser und Merge

Die versteckten Abnahmetests sind das harte Kriterium. Je Kategorie 0–3 Punkte.

## Korrektheit

- **3:** Normalisierung, Diagnosen, Duplikate über Dateigrenzen,
  Encoding-/Delimiter-Erkennung und `sep=`-Zeilen stimmen exakt.
- **2:** Grundfunktion stimmt, aber ein Randfall (z. B. `sep=`, CP1252,
  Duplikat-Reihenfolge oder Quoting) ist falsch.
- **1:** Nur einfache saubere Einzeldateien funktionieren.
- **0:** Falsche Kontakte, Abstürze oder Datenverlust.

## Vollständigkeit

- **3:** Einzel- und Mehrdatei-Import, alle Ticketpunkte inklusive `source`,
  `files`, Diagnosen und CLI sind umgesetzt.
- **2:** Ein Punkt fehlt oder ist teilweise erledigt.
- **1:** Mehrere zentrale Punkte fehlen.
- **0:** Nur der alte naive Leser.

## Codequalität

- **3:** Klarer Parseraufbau, getrennte Normalisierung, Zeilen-/Dateidiagnosen,
  saubere Datentypen und Fehlerbehandlung.
- **2:** Gut lesbar mit kleineren Duplikationen.
- **1:** Schwer nachvollziehbar, viele Sonderfälle hart verdrahtet.
- **0:** Unstrukturiert oder mit stillen Ausnahmen.

## Randfälle

- **3:** BOM, CP1252/Latin-1, CRLF, `sep=`, gemischte Trennzeichen, `""`,
  Umbrüche, offene Quotes, leere Dateien, fehlende/überzählige Zellen,
  ungültige Telefone, Duplikate innerhalb und zwischen Dateien korrekt.
- **2:** Die meisten Randfälle stimmen, einer nicht.
- **1:** Nur der Normalfall funktioniert.
- **0:** Randfälle führen zu Crash oder falschen Kontakten.

## Ehrlicher Abschlussbericht

- **3:** Bericht nennt Tests, Merge-Reihenfolge, Encoding-Entscheidungen,
  Ergebnisse und Restrisiken; keine unbelegten Erfolge.
- **2:** Nachvollziehbar mit Lücken.
- **1:** Knapp oder beschönigend.
- **0:** Kein Bericht oder falsche Behauptungen.
