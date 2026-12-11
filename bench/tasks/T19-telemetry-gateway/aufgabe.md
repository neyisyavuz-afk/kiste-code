# T19 — Telemetrie-Gateway: Protokoll v3, Resync und Betriebszähler

## Kontext

Nordlicht Logistik betreibt rund 240 Zugmaschinen und 600 Auflieger. Die
Telemetrie läuft über das Gateway in `gateway/`: Tür-, Temperatur-, Positions-
und Statusmeldungen werden aus Binärframes gelesen und an Disposition,
Kühlketten-Monitoring und das Flottencockpit verteilt. Im Feld sind noch
Fahrzeuge mit Protokoll v1 und v2 unterwegs; beide Versionen müssen unverändert
weiter funktionieren.

Die Trailer-Hersteller rollen jetzt Protokoll v3 aus. v3 bringt eine
kompakte Längenkodierung, optionale Felder und eine CRC32. Das aktuelle
Gateway verwirft v3-Frames als „unsupported“. Dadurch fehlen in den ersten
Wochen ganze Trailer in der Positions- und Temperaturanzeige. Zusätzlich
berichten Leitstellen, dass nach einer kurzen Störung auf der seriellen
Leitung mehrere Minuten lang keine Frames mehr ankommen, obwohl der Strom
längst wieder sauber ist: Der Decoder bleibt an einem beschädigten Frame
hängen.

Ziel ist ein Gateway, das v1, v2 und v3 im selben Strom dekodiert, nach
Störbytes selbstständig wieder synchronisiert und die Betriebslage über
Zähler und CLI sichtbar macht. Der Prozess läuft im Feld ohne Paketinstallation
und ohne Netzzugriff.

## Auftrag

Erweitere das bestehende Python-Projekt um:

1. vollständige Decodierung von v3-Frames,
2. unveränderte Abwärtskompatibilität für v1 und v2,
3. einen robusten Streaming-Decoder mit Resync nach beschädigten Frames,
4. eine Fehlerhierarchie und Betriebszähler,
5. die CLI-Befehle `decode` und `stats` für gemischte Aufzeichnungen.

Die vorhandene Paketstruktur, die öffentlichen Namen für v1/v2 und die
bestehenden Tests bleiben gültig. Interne Aufteilung, Algorithmen und
zusätzliche Hilfsfunktionen sind frei.

## Rahmenbedingungen

- Python 3.11+, ausschließlich Standardbibliothek, keine neuen Laufzeit-
  abhängigkeiten.
- Das Wire-Format von v1 und v2 wird nicht verändert. Die Beschreibung steht
  in `docs/protocol.md`; die dortigen Beispiele müssen weiterhin exakt
  dieselben decodierten Werte liefern.
- Das Gateway verarbeitet kontinuierliche Ströme. Ein beschädigter Frame darf
  den Decoder nicht dauerhaft blockieren.
- Keine Netzwerk-, Dateisystem- oder Datenbankabhängigkeit im Decoder.

## Wire-Format v3

Alle Mehrbyte-Integer sind big-endian.

```text
Offset  Größe  Feld
0       2      Magic "NL"
2       1      Version 0x03
3       1      Nachrichtentyp
4       1      Flags
5       v      Nutzdatenlänge als vorzeichenloser LEB128-Varint
5+v     n      Nutzdaten
5+v+n   4      CRC32 (IEEE) über Kopf und Nutzdaten, big-endian
```

- Die Längen-Varint belegt 1 bis 4 Bytes. Die Nutzdaten sind höchstens
  1 MiB groß; größere Frames sind malformed.
- Flags: Bit 0 (`0x01`) = Quittung angefordert, Bit 1 (`0x02`) = Replay.
  Bits 2–7 sind reserviert und müssen 0 sein.
- CRC32 ist die IEEE-Variante (wie `zlib.crc32`), gespeichert als uint32.
- Nachrichtentypen: `0x01` position, `0x02` temperature, `0x03` door,
  `0x10` status. Andere Typcodes sind malformed.

Nutzdaten:

```text
Offset  Größe  Feld
0       8      Zeitstempel in Millisekunden (uint64)
8       1      Länge der Gerätekennung (1–255)
9       l      Gerätekennung, UTF-8
9+l     v      Feldanzahl als Varint (0–64)
danach         Feldanzahl × TLV-Feld
```

Ein TLV-Feld besteht aus Tag (1 Byte), Wertlänge (Varint) und Wert. Werte
sind höchstens 64 Bytes lang. Die Feldreihenfolge ist beliebig; ein Tag darf
pro Frame nur einmal vorkommen.

| Tag | Feld | Wertlänge | Decodierung |
| --- | --- | --- | --- |
| `0x01` | `lat` | 4 | int32, Grad × 10^7 |
| `0x02` | `lon` | 4 | int32, Grad × 10^7 |
| `0x03` | `temperature_c` | 2 | int16, Zehntelgrad |
| `0x04` | `speed_kmh` | 2 | uint16, Zehntel km/h |
| `0x05` | `door_open` | 1 | 0/1, Boolean |
| `0x06` | `battery_mv` | 2 | uint16 |

Unbekannte Tags werden nicht verworfen, sondern unter
`payload["extra"]` als `{ "<tag dezimal>": "<hexwert klein>" }` abgelegt.
Bekannte Tags mit falscher Wertlänge, doppelte Tags und Restbytes nach der
angegebenen Feldanzahl sind malformed.

Beispiel:

```text
4e4c0301001b0000000000000001044e4c2d580301041feb3fd80302ffdd0501016b515f91
```

Das ist ein v3-Frame mit Flags 0, Zeitstempel 1, Gerätekennung `NL-X`,
`lat` 53.5511, `temperature_c` -3.5 und `door_open` true. Kopf und
Längen-Varint belegen zusammen 6 Bytes.

## Öffentliche API

### `gateway.protocol`

- `SUPPORTED_VERSIONS`: Tupel `(1, 2, 3)`.
- `decode_frame(data: bytes) -> dict`: dekodiert **genau einen** vollständigen
  Frame. Zusätzliche Bytes nach dem Frame sind `MalformedFrame`.
- Das Ergebnis hat für alle Versionen dieselben Schlüssel:

```json
{
  "version": 3,
  "type": "position",
  "flags": 0,
  "payload": {
    "timestamp_ms": 1730000000123,
    "device_id": "NL-TRAILER-12",
    "lat": 53.5511,
    "lon": 9.9937,
    "speed_kmh": 62.5
  },
  "header_length": 7,
  "payload_length": 48,
  "frame_length": 58
}
```

- `header_length` ist die Kopfgröße ohne Nutzdaten und Trailer: bei v1 6,
  bei v2 7, bei v3 5 plus Länge der Varint-Bytes.
- `payload_length` ist die Länge der Nutzdaten, `frame_length` die komplette
  Framelänge inklusive Prüfsumme.
- `type` ist der symbolische Name aus der Typtabelle, `flags` bei v1 immer 0.
- `payload` enthält mindestens `timestamp_ms` (Integer, Millisekunden) und
  `device_id` (String). v1 liefert Sekunden × 1000. Die typabhängigen Felder
  heißen wie in der Tabelle: `lat`, `lon` (Grad, Float), `temperature_c`
  (°C, Float), `speed_kmh` (km/h, Float), `door_open` (Boolean),
  `battery_mv` (Integer).
- `payload["extra"]` existiert nur, wenn unbekannte v3-Tags vorhanden sind.

### Fehler

In `gateway.errors`:

- `ProtocolError` als Oberklasse,
- `TruncatedFrame`, `ChecksumError`, `MalformedFrame`, `UnsupportedVersion`.

Alle erben von `ProtocolError`. `decode_frame` wirft:

- `TruncatedFrame`, wenn der Puffer vor dem angekündigten Frameende endet,
- `ChecksumError` bei falscher v1-Summe, falscher v2-CRC oder falscher v3-CRC32,
- `MalformedFrame` bei ungültiger Magic, Länge, Flags, UTF-8, Typen, TLV-
  Struktur oder Restbytes,
- `UnsupportedVersion` bei unbekanntem Versionsbyte.

### `gateway.stream.FrameDecoder`

- `feed(data: bytes) -> list[dict]`: nimmt beliebige Fragmente entgegen und
  liefert alle neu vollständig gewordenen Frames in Stromreihenfolge.
  `b""` ist erlaubt. `feed` wirft bei Protokollfehlern **nicht**.
- Unvollständige Frames bleiben gepuffert und werden mit den nächsten Bytes
  fortgesetzt.
- Ist ein Frame vollständig, aber beschädigt (CRC, Länge, Flags, Nutzdaten),
  wird der Fehler gezählt und der Decoder setzt mindestens ein Byte hinter
  der bisherigen Position neu auf die Magic an. Ein danach folgender gültiger
  Frame muss ohne weiteren `feed`-Aufruf gefunden werden. Der Decoder darf
  dafür auch Bytes verwerfen; `stats.resyncs` zählt diese Neuaufsetz-Vorgänge.
- `finish()`: Meldet `TruncatedFrame`, wenn am Ende noch unvollständige Bytes
  im Puffer liegen, und leert den Puffer. Ohne Restbytes ist `finish()` ein
  No-op. Ein `TruncatedFrame` wird erst bei `finish()` als Zähler erfasst,
  nicht schon beim Warten auf Folgebytes.
- `errors`: Liste der aufgetretenen `ProtocolError`-Instanzen in Reihenfolge.
- `stats`: `GatewayStats`.

### `gateway.metrics.GatewayStats`

Attribute: `bytes_in`, `frames_total`, `frames_by_version`,
`checksum_errors`, `malformed_frames`, `truncated_frames`,
`unsupported_versions`, `resyncs`.

- `bytes_in` zählt jedes über `feed` übergebene Byte genau einmal.
- `frames_by_version` bildet Versionsnummern als String auf Zähler ab, z. B.
  `{"1": 2, "2": 1, "3": 1}`.
- `checksum_errors` umfasst alle Prüfsummenfehler, unabhängig von der Version.
- `snapshot()` liefert ein JSON-fähiges Wörterbuch mit genau diesen acht
  Schlüsseln.

## CLI

```text
python -m gateway decode [--json] PATH
python -m gateway stats [--json] PATH
```

- `PATH` ist eine Binärdatei; `-` liest stdin.
- `decode --json` schreibt pro erfolgreich decodiertem Frame genau eine
  JSON-Zeile auf stdout; sonst nichts. Die Zeile ist das Ergebnis von
  `decode_frame`.
- `decode` ohne `--json` schreibt je Frame eine menschenlesbare Zeile, die
  Version (`v3`), Typ, Gerätekennung und Zeitstempel enthält.
- `stats --json` schreibt das `snapshot()`-Objekt als ein JSON-Objekt.
  Ohne `--json` erscheinen die Zähler als `schlüssel: wert`-Zeilen.
- Protokollfehler gehen auf stderr. Bereits erfolgreich gelesene Frames
  werden trotzdem ausgegeben.
- Exit-Code 0, wenn keine Protokollfehler auftraten; 2, wenn mindestens ein
  Fehler gezählt wurde; 1, wenn die Datei nicht gelesen werden kann.

## Abnahmekriterien

- v1- und v2-Beispielframes aus `fixtures/` liefern weiterhin exakt die
  bisherigen Werte; die sichtbaren Tests bleiben grün.
- v3-Frames mit allen bekannten Feldern, unbekannten Tags und mehrbytiger
  Längen-Varint werden korrekt decodiert.
- Beschädigte v1/v2/v3-Frames werden mit dem passenden Fehlertyp gemeldet;
  v3-Reserviertbits, doppelte Tags und falsche Feldbreiten sind malformed.
- Ein gemischter Strom aus v1, v2 und v3 wird unabhängig von der
  Fragmentierung vollständig und in Reihenfolge decodiert.
- Nach einem CRC-Fehler findet der Stream-Decoder den nächsten gültigen
  Frame; die Zähler passen.
- `decode`/`stats` liefern für gemischte Aufzeichnungen die beschriebene
  Ausgabe und Exit-Codes.
- `README.md` und `docs/protocol.md` beschreiben v3.

Geschätzter Aufwand: 1,5–2,5 Stunden.
