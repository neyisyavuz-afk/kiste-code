# Nordlicht-Telemetrieprotokoll, Versionen 1 und 2

Alle Werte sind, sofern nicht anders angegeben, big-endian. Ein Frame besteht
aus Kopf, Nutzdaten und Prüfsumme. Die Magic ist `NL` (`0x4E 0x4C`), danach
folgt ein Versionsbyte.

## Gemeinsame Typcodes

| Code | Name | Bedeutung |
| --- | --- | --- |
| `0x01` | `position` | GPS-Position, teilweise Geschwindigkeit |
| `0x02` | `temperature` | Temperatur im Auflieger |
| `0x03` | `door` | Türzustand |
| `0x10` | `status` | Batteriespannung |

## Version 1

```text
Offset  Größe  Feld
0       2      Magic "NL"
2       1      Version 0x01
3       1      Nachrichtentyp
4       2      Nutzdatenlänge (uint16)
6       n      Nutzdaten
6+n     1      Prüfsumme (Summe aller vorherigen Bytes mod 256)
```

Nutzdaten beginnen mit:

| Offset | Größe | Feld |
| --- | --- | --- |
| 0 | 4 | Zeitstempel in Sekunden seit Unix-Epoche (uint32) |
| 4 | 8 | Gerätekennung, ASCII, mit NUL aufgefüllt |

Danach folgt der typspezifische Teil:

| Typ | Felder |
| --- | --- |
| `position` | `lat` int32 (Grad × 10^7), `lon` int32 (Grad × 10^7) |
| `temperature` | `temperature_c` int16 (Zehntelgrad) |
| `door` | `door_open` uint8 (0/1) |
| `status` | `battery_mv` uint16 |

## Version 2

```text
Offset  Größe  Feld
0       2      Magic "NL"
2       1      Version 0x02
3       1      Nachrichtentyp
4       1      Flags
5       2      Nutzdatenlänge (uint16)
7       n      Nutzdaten
7+n     2      CRC-16/CCITT-FALSE über Kopf und Nutzdaten
```

Nutzdaten beginnen mit:

| Offset | Größe | Feld |
| --- | --- | --- |
| 0 | 8 | Zeitstempel in Millisekunden seit Unix-Epoche (uint64) |
| 8 | 1 | Länge der Gerätekennung in Bytes |
| 9 | l | Gerätekennung, UTF-8 |

Danach folgt der typspezifische Teil:

| Typ | Felder |
| --- | --- |
| `position` | `lat` int32, `lon` int32, `speed_kmh` uint16 (Zehntel km/h) |
| `temperature` | `temperature_c` int16 (Zehntelgrad) |
| `door` | `door_open` uint8 (0/1) |
| `status` | `battery_mv` uint16 |

Die Flags werden vom Decoder unverändert übernommen. Eine fachliche Bedeutung
ist für Version 2 noch nicht festgelegt.

## Decodierte Form

`decode_frame()` liefert unabhängig von der Version:

```json
{
  "version": 1,
  "type": "position",
  "flags": 0,
  "payload": {
    "timestamp_ms": 1730000000000,
    "device_id": "NL-TR-07",
    "lat": 53.5511,
    "lon": 9.9937
  },
  "header_length": 6,
  "payload_length": 20,
  "frame_length": 27
}
```

Gleitwerte werden aus den skalierten Ganzzahlen erzeugt (`lat`, `lon` in Grad,
`temperature_c` in °C, `speed_kmh` in km/h). `door_open` ist ein Boolean.

## Fehler

- `TruncatedFrame`: der Puffer endet vor dem Ende des angekündigten Frames.
- `ChecksumError`: Prüfsumme oder CRC stimmt nicht.
- `MalformedFrame`: Magic, Länge, Typ, UTF-8 oder Restbytes sind ungültig.
- `UnsupportedVersion`: Versionsbyte wird nicht unterstützt.

Der Stream-Decoder meldet beschädigte Frames über `errors` und Zähler, ohne
den gesamten Strom abzubrechen.

## Encoder für Prüfstände

`gateway.encode` erzeugt v1/v2-Frames mit denselben Regeln wie die
Fahrzeugsoftware. Die Funktionen sind nach Version und Typ benannt, zum
Beispiel:

```python
from gateway.encode import encode_v2_position, encode_v1_temperature

raw = encode_v2_position(
    timestamp_ms=1_730_000_000_123,
    device_id="NL-TRAILER-12",
    lat=53.5511,
    lon=9.9937,
    speed_kmh=62.5,
    flags=0x01,
)
```

Ungültige Gerätekennungen, Koordinaten außerhalb von ±90/±180 Grad,
Temperaturen außerhalb des int16-Bereichs und negative Geschwindigkeiten
werfen `ValueError`. Der Encoder ist nur für Tests und Simulatoren gedacht;
das Gateway selbst dekodiert ausschließlich.

## Beispiele und Werkzeuge

`fixtures/` enthält Aufzeichnungen für Position, Temperatur, Tür und Status
sowie absichtlich beschädigte und abgeschnittene Frames. `python
tools/make_fixtures.py` erzeugt sie aus dem Encoder neu. Die sichtbaren Tests
in `tests/` verwenden dieselben Bytes und dokumentieren die erwartete
Decodierung.
