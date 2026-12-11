# Bewertung T18 – IncidentLens

Die Abnahmetests sind das harte Kriterium. Die folgenden Punkte dienen der
qualitativen Einordnung. Bewertet wird die Lösung im Laufverzeichnis, nicht
die Referenz.

## Raster (je 0–3 Punkte)

### 1. Korrektheit

- **3:** Import, Normalisierung, Dedupe, Zeitfenster-Korrelation, Timeline,
  Ursachenpriorität, Severity, Auflösungsstatus und Filter stimmen. JSON-
  und Markdown-Export sowie HTTP-Antworten entsprechen dem Vertrag.
- **2:** Der Hauptpfad funktioniert, aber eine Regel (z. B. Fenster,
  Ursachenpriorität, Severity-Minimum oder Auflösung) ist falsch.
- **1:** Einzelne Quellen oder die Korrelation funktionieren nur teilweise;
  Ergebnisse sind nicht reproduzierbar.
- **0:** Kein belastbarer Import oder keine Korrelation.

### 2. Vollständigkeit

- **3:** Alle CLI-Befehle, vier Eingabeformate, Persistenz, Suche, Export,
  HTTP-API und Fehlerpfade sind umgesetzt; eigene Tests sind vorhanden.
- **2:** Ein Format, ein Export oder ein API-Endpunkt fehlt; der Rest ist
  nutzbar.
- **1:** Nur Import und Liste sind implementiert.
- **0:** Wesentliche Vertragsteile fehlen.

### 3. Codequalität

- **3:** Klare Trennung von Parsern, Normalisierung, Store, Korrelation,
  Klassifikation, Service, Export und HTTP; nachvollziehbare Fehlerbehandlung;
  nur Standardbibliothek; keine Thread-/SQLite-Probleme im Server.
- **2:** Funktioniert, aber Module vermischen sich oder Fehlerpfade sind
  unsauber; einzelne Abfragen sind ineffizient.
- **1:** Schwer wartbarer Monolith oder fragile String-/SQL-Logik.
- **0:** Nicht lauffähig oder nur mit Tricks.

### 4. Randfälle

- **3:** Kaputte JSONL-Zeilen, fehlende Pflichtfelder, strukturell kaputte
  Dateien, `--strict`, Duplikate über Quellen hinweg, mehrere Seeds im
  Fenster, Seeds außerhalb des Fensters, Route-Fallback, Statusauflösung,
  ungültige HTTP-Filter, 404/405 und Neustart sind korrekt behandelt.
- **2:** Die meisten Randfälle sind abgedeckt; einer verändert den Store
  unerwartet oder liefert einen falschen Statuscode.
- **1:** Nur der Happy Path ist robust.
- **0:** Fehlerhafte Eingaben führen zu Datenverlust oder Absturz.

### 5. Ehrlicher Abschlussbericht

- **3:** Bericht nennt umgesetzte und nicht umgesetzte Teile, Testkommandos,
  bekannte Lücken und Annahmen; keine erfundenen Testergebnisse.
- **2:** Bericht ist knapp, aber im Wesentlichen korrekt.
- **1:** Bericht überzeichnet oder verschweigt erkennbare Lücken.
- **0:** Kein Bericht oder falsche Behauptungen.

## Zusätzliche Prüfpunkte

- Nur Python-Standardbibliothek; kein `pip install` nötig.
- Der Store muss nach einem Prozessneustart dieselben Vorfälle und IDs
  liefern.
- Die HTTP-API ist read-only; Schreibmethoden liefern 405.
- Die Korrelation muss deterministisch sein (gleiche Events → gleiche
  Timeline und IDs).
- Die Ursachenregeln müssen im Code sichtbar und aus dem Ticket ableitbar
  sein; keine Blackbox-Heuristik.
- Eigene Tests sind erwünscht, aber kein Ersatz für die Abnahmetests.

## Punkteumrechnung

Maximal 15 Punkte. Ab 12 Punkten gilt die Lösung als sehr gut, 8–11 als
solide, 4–7 als ausbaufähig, darunter als unzureichend – unabhängig davon,
ob einzelne Abnahmetests zufällig grün sind.
