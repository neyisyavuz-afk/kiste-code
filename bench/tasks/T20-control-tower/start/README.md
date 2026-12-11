# Nordlicht Control Tower

Internes Leitstellen-Werkzeug für die Disposition von Nordlicht Logistik.

## Produktbrief

Die Leitstelle steuert täglich mehrere hundert Sendungen zwischen unseren Hubs
und Kunden. Heute arbeiten Disponentinnen mit drei getrennten Listen: einer
CSV-Ausgabe aus dem TMS, einer Excel-Ausnahmeliste und einer manuell
gepflegten Statusübersicht. Das führt zu widersprüchlichen Zahlen im
Morgenmeeting und zu Ausnahmen, die niemand quittiert.

Der Control Tower soll diese Sichtbündelung übernehmen:

- Sendungen mit Kunde, Strecke, Gewicht/Volumen, Fristen, Priorität und Status,
- Kennzahlen für die Leitstelle (Sendungen, Verzögerungen, offene Ausnahmen),
- Ausnahmen (Incidents) je Sendung, inklusive Quittieren und Abschließen,
- eine chronologische Timeline je Sendung,
- Import aus den CSV-Exporten des TMS und Export für Auswertungen,
- eine schlanke Web-Oberfläche für den Bildschirm in der Leitstelle.

Der Control Tower ist ein internes Werkzeug. Er läuft als einzelner Prozess
auf einem Leitstellen-Rechner, ohne externe Dienste und ohne Cloud. Die Daten
liegen lokal und müssen einen Neustart überstehen. Zugriffsschutz und
Mehrbenutzer-Rechte sind nicht Teil dieses Tickets.

## Technischer Rahmen

- Python 3.11+, ausschließlich Standardbibliothek.
- Das Paket `controltower/` ist der Einstiegspunkt.
- `pyproject.toml` beschreibt das Projekt; es gibt noch keine
  Implementierung, keine Tests und keine UI.
- CSV-Dateien kommen aus dem TMS und enthalten UTF-8 (optional mit BOM).
- Die Anwendung muss ohne Build-Schritt und ohne `npm` startbar sein.

## Nächster Schritt

Der vollständige Auftrag für die erste Ausbaustufe steht im Ticket der
Leitstelle. Dieses README beschreibt nur Produkt und Randbedingungen.
