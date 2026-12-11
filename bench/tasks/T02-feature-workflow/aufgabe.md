# Ticket: Prioritäten, Zuständigkeiten und Board-Ansicht für die Aufgabenverwaltung

**Projekt:** `workflow` (kleine Aufgabenverwaltung, JSON-Persistenz)
**Typ:** Feature
**Aufwand:** ca. 2–3 Stunden

## Ausgangslage

Das Team nutzt die kleine Aufgabenverwaltung bisher nur mit den Zuständen
`todo`, `doing` und `done`. Der JSON-Speicher enthält bereits produktive Daten
aus dieser Zeit. Ab sofort sollen Aufgaben eine Priorität und optional eine
zuständige Person bekommen. Außerdem braucht das Team eine Board-Ansicht und
einen nachvollziehbaren Verlauf pro Aufgabe.

Die bestehende API und die vorhandenen CLI-Aufrufe müssen weiter funktionieren.
Alte Speicherdateien dürfen nicht von Hand migriert werden müssen.

## Fachliche Anforderungen

### 1. Neue Aufgabenfelder

Jede Aufgabe bekommt:

- `priority`: einer der Werte `low`, `normal`, `high`; Default `normal`.
- `assignee`: optionaler Name als String; Default `None`. Beim Setzen werden
  führende und nachfolgende Leerzeichen entfernt. Ein leerer String oder nur
  Leerzeichen bedeutet „niemand zugewiesen“ und wird als `None` gespeichert.
- `history`: chronologische Liste von Verlaufsereignissen (siehe unten).

Neue Aufgaben erhalten beim Anlegen genau einen Verlaufseintrag mit
`action: "created"`. IDs bleiben im Format `T-0001` und werden fortlaufend aus
der höchsten vorhandenen ID vergeben; IDs werden nicht wiederverwendet.

### 2. Verlauf / Audit

Jedes Ereignis ist ein Dictionary mit mindestens:

- `at`: ISO-8601-Zeitstempel (UTC),
- `action`: `created`, `moved`, `assigned`, `priority_changed` oder `migrated`,
- bei Änderungen zusätzlich `from` und `to`.

Beim Verschieben einer Aufgabe werden `from` (alter Zustand) und `to` (neuer
Zustand) festgehalten. Beim Ändern von Zuständigkeit bzw. Priorität werden die
jeweils alten und neuen Werte festgehalten. Ein Aufruf, der den Wert nicht
ändert (gleicher Zustand, gleiche Priorität, gleiche Zuständigkeit), ist ein
No-op ohne neuen Verlaufseintrag. Die Reihenfolge in `history` ist
chronologisch (älteste zuerst).

### 3. Zustandsregeln

Erlaubte Übergänge:

- `todo` → `doing`
- `doing` → `done`
- `done` → `todo` (Wiedereröffnen)

Ein Wechsel in den aktuellen Zustand ist ein No-op. Alle anderen Übergänge
(z. B. `todo` → `done`, `done` → `doing`) sind ungültig und müssen mit
`ValueError` abgelehnt werden; der gespeicherte Zustand und der Verlauf dürfen
sich dabei nicht ändern. Unbekannte Zustände sind ebenfalls ungültig.

### 4. Board und Filter

`TaskService.board()` liefert ein verschachteltes Dictionary:

```python
{
    "todo": {"low": [...], "normal": [...], "high": [...]},
    "doing": {"low": [...], "normal": [...], "high": [...]},
    "done": {"low": [...], "normal": [...], "high": [...]},
}
```

Die Werte sind `Task`-Objekte. Alle Zustände und Prioritäten kommen vor, auch
wenn die Liste leer ist. Innerhalb einer Gruppe wird nach ID aufsteigend
sortiert. Jede Aufgabe erscheint genau einmal.

`TaskService.list_tasks(state=None, priority=None, assignee=None)` filtert
kombinierbar nach Zustand, Priorität und exaktem Zuständigkeitsnamen. Die
Treffer bleiben in der Reihenfolge des Speichers (wie bisher). Die bestehende
Signatur `list_tasks(state=...)` bleibt gültig. Unbekannte Filterwerte für
Zustand oder Priorität sind mit `ValueError` abzulehnen.

### 5. Migration alter Speicherdateien

Alte Dateien haben weder `version` noch `priority`, `assignee` oder `history`:

```json
{
  "tasks": [
    {
      "id": "T-0001",
      "title": "Alter Vorgang",
      "state": "doing",
      "created_at": "2025-03-01T10:00:00+00:00",
      "updated_at": "2025-03-02T11:00:00+00:00"
    }
  ]
}
```

Beim Laden müssen fehlende Felder mit Defaults ergänzt werden:
`priority="normal"`, `assignee=None`, `history=[...]`. Für migrierte Aufgaben
wird genau ein Eintrag mit `action: "migrated"` ergänzt; als Zeitstempel dient
`updated_at`, ersatzweise `created_at`. Titel, ID, Zustand und die vorhandenen
Zeitstempel bleiben unverändert. Neue oder geänderte Speicherdateien tragen
`"version": 2` und enthalten die neuen Felder. Die Migration darf beim bloßen
Laden im Speicher passieren; spätestens beim nächsten Speichern muss die Datei
im neuen Format vorliegen.

### 6. Python-API

Neben den bestehenden Methoden `add_task`, `get_task`, `list_tasks` und `move`
werden folgende Methoden auf `TaskService` erwartet:

```python
add_task(title, priority="normal", assignee=None) -> Task
assign(task_id, assignee) -> Task          # None oder leerer String löscht
set_priority(task_id, priority) -> Task
history(task_id) -> list[dict]
board() -> dict[str, dict[str, list[Task]]]
```

Unbekannte Task-IDs lösen `KeyError` aus (`NotFoundError` ist eine
`KeyError`-Unterklasse und bleibt zulässig). `Task` behält `to_dict()` und
`Task.from_dict()`.

### 7. CLI

Der globale Schalter `--store` bleibt vor dem Unterbefehl. Bestehende Aufrufe
`add TITEL`, `list [--state ...] [--json]` und `move ID ZUSTAND` bleiben gültig.
Neu bzw. erweitert:

```bash
python -m workflow --store tasks.json add "Titel" --priority high --assignee "Ada"
python -m workflow --store tasks.json list --priority high --assignee Ada --json
python -m workflow --store tasks.json assign T-0001 "Grace"
python -m workflow --store tasks.json assign T-0001 --clear
python -m workflow --store tasks.json priority T-0001 low
python -m workflow --store tasks.json board --json
python -m workflow --store tasks.json history T-0001 --json
```

- `add` gibt weiterhin nur die neue ID aus.
- `list --json` gibt eine Liste von Aufgaben-Dictionaries aus.
- `board --json` gibt die oben beschriebene verschachtelte Struktur aus, wobei
  die Aufgaben als Dictionaries serialisiert werden.
- `history --json` gibt die Verlaufsliste aus.
- Bei Validierungsfehlern, unbekannten IDs oder ungültigen Übergängen gibt die
  CLI eine Meldung auf `stderr` aus und beendet sich mit Code 2; keine
  Tracebacks.
- `list` und `board` zeigen ohne `--json` eine lesbare Textausgabe. Das genaue
  Layout ist freigestellt.

## Abnahmekriterien

- Neue Felder, Validierung, Verlauf, Übergangsregeln und Board funktionieren
  über die öffentliche Python-API und über die CLI.
- Alte JSON-Dateien werden beim Laden korrekt ergänzt und nach dem nächsten
  Speichern im neuen Format mit `version: 2` geschrieben.
- Die vorhandenen sichtbaren Tests bleiben grün; neue Tests decken die
  Feature-Fälle ab.
- Nur Python-Standardbibliothek, keine neuen Abhängigkeiten.
