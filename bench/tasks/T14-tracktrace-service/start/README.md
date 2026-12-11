# Nordlicht Track & Trace

Greenfield-Produkt der Nordlicht Logistik: eine kleine, interne
Sendungsverfolgung für den Kundenservice und die Disposition. Das Repository
enthält bisher nur den Produktbrief und das leere Python-Paket. Die Umsetzung
erfolgt im Rahmen des Tickets.

## Produktidee

Kundinnen und Kollegen sollen den aktuellen Status einer Sendung sehen können,
ohne im Dispatch-Board nachzufragen. Dafür werden Statusereignisse aus den
Hub-Systemen eingespeist. Die Sendungsverfolgung soll:

- Ereignisse idempotent annehmen und die Sendungshistorie aufbauen,
- den aktuellen Status und eine einfache ETA ableiten,
- Sendungen filtern und durchsuchen,
- eine schlanke Weboberfläche mit Timeline, Status-Badges und Suche anbieten,
- per CLI aus JSONL-Dateien nachgeladene Ereignisse importieren,
- ohne externe Laufzeitabhängigkeiten auskommen (Python-Standardbibliothek).

## Geplanter Betrieb

```bash
python -m tracktrace --host 127.0.0.1 --port 8080 --data tracktrace.db
```

Die SQLite-Datei ist der einzige persistente Zustand. Ein Neustart darf keine
Ereignisse verlieren. Die fachlichen Details, Schnittstellen und
Abnahmekriterien stehen im Ticket.

## Beispielereignisse

`examples/events.jsonl` enthält einen kleinen, fiktiven Ereignisstrom zum
manuellen Ausprobieren. Die Datei ist kein Testfixture und keine Vorgabe für
das Datenmodell.
