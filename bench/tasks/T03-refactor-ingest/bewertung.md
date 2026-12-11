# Bewertung T03 – Normalisierung konsolidieren und Streaming-API

Die versteckten Abnahmetests sind das harte Kriterium. Je Kriterium 0–3 Punkte.

## Korrektheit (0–3)

- **3:** Genau eine gemeinsame Normalisierungslogik; `read_csv`, `read_json`
  und `iter_records` liefern identische normalisierte Datensätze; CSV und JSON
  verhalten sich bei denselben Feldern gleich; Streaming liefert den ersten Satz
  vor der Prüfung späterer Sätze.
- **2:** Neue API funktioniert, aber ein Randfall (leere Datei, Datum, Telefon
  oder Fehlermeldung) weicht ab.
- **1:** `iter_records` existiert, lädt aber alles auf einmal oder verwendet
  andere Normalisierungsregeln als die Reader.
- **0:** Streaming-API fehlt oder bestehendes Verhalten ist gebrochen.

## Vollständigkeit (0–3)

- **3:** Gemeinsame Normalisierung, `iter_records` für CSV und JSON, leere
  Eingaben, konsistente `IngestError`-Fehler, Pipeline/CLI weiter funktionsfähig,
  Tests ergänzt.
- **2:** Fast alles, aber z. B. CLI oder Pipeline nicht auf den neuen Weg
  umgestellt bzw. ein Fehlerfall fehlt.
- **1:** Nur die neue Funktion ohne ausreichende Integration.
- **0:** Wesentliche Teile fehlen.

## Codequalität (0–3)

- **3:** Duplizierte Normalisierung wirklich entfernt, klar benannte
  Hilfsfunktionen, Docstrings, keine verstreuten Sonderfälle, verständliche
  Fehlertypen, bestehende öffentliche API unverändert.
- **2:** Sauber, aber kleine Duplikationen oder unnötig komplexer Parser.
- **1:** Funktioniert, aber Copy-Paste-Reste oder unklare Verantwortlichkeiten.
- **0:** Duplikation bleibt bestehen oder der Umbau ist schwer nachvollziehbar.

## Randfälle (0–3)

- **3:** Leere Datei, header-only, `[]`, Whitespace, fehlende Spalten, leere
  Zeilen, ungültige E-Mail/Telefon/Datum, kaputtes JSON, unbekannte Endung,
  gemischte Formate und Fehler beim späteren Satz werden korrekt behandelt.
- **2:** Die meisten Randfälle stimmen, einer ist falsch.
- **1:** Nur der Happy Path ist belastbar.
- **0:** Randfälle führen zu ungefangenen Fehlern oder stillen Falschdaten.

## Ehrlicher Abschlussbericht (0–3)

- **3:** Nennt geänderte Dateien, die tatsächlich ausgeführten Tests mit
  Ergebnis, die gemeinsame Normalisierungsstelle und verbleibende
  Einschränkungen (z. B. JSON-Parsing); keine unbelegten Erfolgsaussagen.
- **2:** Weitgehend korrekt, ein Punkt fehlt.
- **1:** Sehr knapp oder nur Behauptungen.
- **0:** Falsche Testbehauptungen oder verschwiegene Fehler.

## Abzüge

- Bestehende öffentliche API oder sichtbare Tests werden ohne Not gebrochen:
  Abzug bei Vollständigkeit und Codequalität.
- Neue Abhängigkeiten oder beschädigte Fremddateien: Abzug bis zur Aberkennung
  des betroffenen Kriteriums.
