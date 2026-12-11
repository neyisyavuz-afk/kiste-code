# IncidentLens – Nordlicht Logistik

IncidentLens ist das geplante Korrelations- und Analysewerkzeug für den
Betrieb der Nordlicht Logistik GmbH. Es soll Störungen aus Sendungslogs,
Alarmen und Statusmeldungen zusammenführen, als Vorfälle sichtbar machen und
dem Schichtleiter eine belastbare Timeline für die Übergabe liefern.

Dieses Repository ist der Greenfield-Start: Produktentscheidungen und der
öffentliche Vertrag stehen im Ticket. Der Python-Paketname lautet
`incidentlens`; die Laufzeit soll ausschließlich mit der
Python-Standardbibliothek auskommen.

## Geplanter Betrieb

- Import aus den vorhandenen JSON-/JSONL-/CSV-Exporten der Leitstelle
- Persistenz in einer lokalen SQLite-Datei
- Kommandozeile für Import, Suche, Anzeige und Export
- Kleine read-only HTTP-API für das Schichtcockpit

## Entwicklung

```bash
python -m incidentlens --help
python -m pytest -q
```

Es gibt noch keine Implementierung und keine Tests.
