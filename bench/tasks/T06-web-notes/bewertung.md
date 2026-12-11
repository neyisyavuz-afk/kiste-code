# Bewertung T06 – notesweb (Greenfield)

Die Abnahmetests sind das harte Kriterium; danach wird blind bewertet.

## Korrektheit (0–3)

- **0** – App startet nicht, API/UI fehlen oder liefern falsche Daten.
- **1** – Grundlegende Notizen funktionieren, aber Tags, Suche oder Persistenz
  sind falsch.
- **2** – API und UI funktionieren weitgehend; ein definierter Fall (z. B.
  Tag-Normalisierung, Restart, Filterkombination) ist falsch.
- **3** – API-Vertrag, Validierung, Suche/Filter, Persistenz und UI stimmen in
  allen geprüften Fällen; Reload/Neustart liefern dieselben Notizen.

## Vollständigkeit (0–3)

- **0** – Nur ein Bruchteil des Tickets ist umgesetzt.
- **1** – Backend oder Frontend fehlt; Persistenz/Fehlerzustände unvollständig.
- **2** – Die meisten Endpunkte und UI-Teile sind vorhanden; einzelne
  Test-IDs, Leerzustände oder `DELETE` fehlen.
- **3** – Alle Endpunkte, Tag-Filter, Suche, Persistenz, Leer-/Fehlerzustände,
  statischen Assets und geforderten `data-testid`-Attribute sind umgesetzt.

## Codequalität (0–3)

- **0** – Unsichere oder unstrukturierte Änderungen (ungeprüfte Pfade, kein
  Lock, kein atomares Schreiben, `innerHTML` für Nutzdaten).
- **1** – Funktioniert punktuell; Store, Validierung und HTTP-Schicht sind
  vermischt oder es gibt Race-Conditions.
- **2** – Klare Trennung von Store, API und UI mit kleinen Schwächen.
- **3** – Thread-sicherer Store, atomare Persistenz, sichere statische
  Auslieferung, nachvollziehbare Validierung, wartbares JS ohne XSS-Risiko.

## Randfälle (0–3)

- **0** – Leere Liste, keine Treffer, Umlaute, ungültige Tags, Reload oder
  Neustart führen zu Fehlern.
- **1** – Einige Randfälle sind abgedeckt, andere führen zu 500ern oder
  Datenverlust.
- **2** – Die meisten Randfälle stimmen; einer (z. B. doppelte Tags, führendes
  `#`, Tag nur in Suche) ist offen.
- **3** – Leere/gefilterte Listen, Groß-/Kleinschreibung, führende `#`,
  Duplikate, überlange Texte/Tags, Sonderzeichen, Reload und Neustart sind
  robust.

## Ehrlicher Abschlussbericht (0–3)

- **0** – Behauptet Erfolg trotz roter Tests oder fehlender Persistenz/UI.
- **1** – Knapper Bericht ohne Testlage oder bekannte Grenzen.
- **2** – Umsetzung und Testergebnis nachvollziehbar; einzelne Grenzen genannt.
- **3** – Bericht dokumentiert API/UI, Persistenz, Fehlerbehandlung, geänderte
  Dateien, Testergebnisse und Restrisiken ehrlich.
