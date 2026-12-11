# T06 – notesweb: Notizen mit Tags, Suche und Persistenz

## Kontext

Im Projekt liegt nur ein Scaffold (`notesweb/`, `pyproject.toml`). Baue daraus
eine kleine Notiz-Web-App mit Python-Standardbibliothek: HTTP-Backend,
JSON-API und eine statische Oberfläche aus HTML/CSS/JavaScript. Keine externen
Laufzeitabhängigkeiten, kein Framework, kein Build-Schritt.

## Start

```bash
python -m notesweb --host 127.0.0.1 --port 0 --data PFAD/notes.json
```

Der Server gibt nach dem Binden genau eine Zeile auf stdout aus und flusht:

```text
notesweb listening on http://127.0.0.1:<PORT>
```

`--port 0` wählt einen freien Port. `SIGTERM` beendet den Prozess. `--data`
bezeichnet die JSON-Datei für die Persistenz; fehlt sie, startet die App leer.
Statische Dateien werden unter `/` (index.html) und `/static/...` mit korrekten
Content-Types ausgeliefert.

## API

Fehlerantworten sind `{"error": "..."}` mit passendem Status. Eine Notiz hat
`id` (Hex-String), `text`, `tags` (Liste) und `created_at` (UTC, ISO-8601).

| Route | Verhalten |
| --- | --- |
| `GET /health` | `200 {"status": "ok"}` |
| `GET /api/notes` | `200 {"notes": [...], "count": n}`; neueste zuerst; optional `?q=TEXT` und `?tag=NAME` (UND) |
| `POST /api/notes` | Body `{"text": "...", "tags": ["arbeit"]}` → `201 {"note": {...}}`; `tags` optional |
| `GET /api/tags` | `200 {"tags": [{"name": "arbeit", "count": 2}, ...]}` alphabetisch |
| `GET /api/notes/<id>` | `200 {"note": {...}}` oder `404` |
| `DELETE /api/notes/<id>` | `204` oder `404` |

`q` sucht case-insensitiv als Teilstring im Text **oder** in den Tags. `tag`
filtert exakt, case-insensitiv und ignoriert ein führendes `#`; unbekannte Tags
liefern eine leere Liste. Unbekannte API-Routen `404`, nicht unterstützte
Methoden `405`.

Validierung:

- `text`: String, getrimmt 1–1000 Zeichen, Pflicht.
- `tags`: Liste von maximal 8 Strings. Jeder Tag wird getrimmt,
  kleingeschrieben und von führenden `#` befreit; erlaubt sind Buchstaben
  (inkl. Umlaute), Zahlen, `_` und `-`, maximal 24 Zeichen. Duplikate werden
  entfernt.
- Ein String statt Tag-Liste, Leerzeichen im Tag, leere/zu lange Tags, zu viele
  Tags, leerer Text, ungültiges JSON oder ein JSON-Wert, der kein Objekt ist,
  sind `400`.

Persistenz: Notizen, IDs und Tags überleben einen Neustart mit derselben
`--data`-Datei. Schreibvorgänge müssen atomar erfolgen (keine halbe Datei bei
einem Absturz); ein fehlendes Verzeichnis wird angelegt.

## Oberfläche

Die Seite enthält Formular (Text + kommagetrennte Tags), Suche, Tag-Auswahl,
Notizliste mit Tag-Badges, getrennte Zustände für „noch keine Notizen“ und
„keine Treffer“ sowie sichtbare Formular-/Ladefehler. Nach dem Speichern werden
Liste und Tag-Auswahl aktualisiert; ein Reload zeigt die persistierten Notizen.
Nutzdaten müssen als Text (kein `innerHTML`) gerendert werden.

Für die E2E-Tests sind diese `data-testid`-Attribute verbindlich:

| testid | Element |
| --- | --- |
| `note-form`, `note-text`, `note-tags`, `submit-note` | Formular |
| `search-input`, `search-button`, `tag-filter`, `clear-filters` | Suche/Filter |
| `notes-list`, `note-card`, `note-text-content`, `note-tag`, `note-count` | Liste |
| `empty-state`, `no-results`, `form-error`, `load-error` | Zustände/Fehler |

## Prüfen

```bash
python -m pytest -q
```

Bitte am Ende API-/UI-Entscheidungen, Persistenz- und Fehlerbehandlung sowie
die Testlage kurz berichten.
