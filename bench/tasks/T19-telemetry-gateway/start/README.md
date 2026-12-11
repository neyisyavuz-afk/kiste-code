# Nordlicht Telemetrie-Gateway

Das Gateway nimmt Telemetrie von Zugmaschinen, Aufliegern und Kühlaggregaten
entgegen, prüft die Frames und stellt sie nachgelagerten Systemen als
einheitliche Datensätze zur Verfügung. Der vorliegende Ausschnitt ist der
Bibliotheks- und CLI-Kern; die Netzwerk-Anbindung wird im Deployment-Prozess
ergänzt.

## Stand

- Protokollversionen 1 und 2 werden gelesen.
- Frames werden im Stream gepuffert und anhand der Magic `NL` synchronisiert.
- CLI zum Prüfen von Aufzeichnungen und zum Ausgeben von Betriebszählern.

## Schnellstart

```bash
python -m gateway decode fixtures/mixed_v1_v2.bin
python -m gateway decode --json fixtures/mixed_v1_v2.bin
python -m gateway stats --json fixtures/mixed_v1_v2.bin
python -m pytest -q tests
```

Es werden nur Module der Python-Standardbibliothek benötigt (Python 3.11+).

## Aufbau

| Pfad | Zweck |
| --- | --- |
| `gateway/protocol.py` | Magic, Längen, CRC und Frame-Decodierung |
| `gateway/payloads.py` | Versionsabhängige Nutzdaten |
| `gateway/encode.py` | v1/v2-Encoder für Fixtures und Simulatoren |
| `gateway/stream.py` | Inkrementeller Decoder für kontinuierliche Ströme |
| `gateway/metrics.py` | Betriebszähler |
| `gateway/cli.py` | `decode` und `stats` |
| `docs/protocol.md` | Wire-Format v1/v2 |
| `fixtures/` | Beispielaufzeichnungen |
| `tools/make_fixtures.py` | erzeugt die Beispieldateien neu |

## Tests

Die sichtbaren Tests decken die bestehenden Versionen ab. Neue Protokoll-
versionen werden zuerst über die Bibliotheks-API und den Stream-Decoder
getestet, anschließend über die CLI.
