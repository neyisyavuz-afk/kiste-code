# workflow

Kleine Aufgabenverwaltung für ein Entwicklungsteam. Die Daten liegen in einer
JSON-Datei; es gibt keine Datenbank und keine externen Abhängigkeiten.

## Voraussetzungen

- Python 3.10 oder neuer
- Für die Tests: `pytest` (im Projekt-venv vorhanden)

## Tests

```bash
python -m pytest -q
```

## Kommandozeile

```bash
# Aufgabe anlegen; der Befehl gibt die neue ID aus
python -m workflow --store demo.json add "Login-Fehler prüfen"

# Aufgaben auflisten
python -m workflow --store demo.json list
python -m workflow --store demo.json list --state todo --json

# Aufgabe in einen anderen Zustand verschieben
python -m workflow --store demo.json move T-0001 doing
```

Der globale Schalter `--store` steht vor dem Unterbefehl und hat den Default
`tasks.json` im aktuellen Verzeichnis.

## Zustände

Erlaubte Zustände sind `todo`, `doing` und `done`. Neue Aufgaben starten in
`todo`. Die aktuelle Version prüft nur, ob der Zielzustand bekannt ist.

## JSON-Speicher

```json
{
  "tasks": [
    {
      "id": "T-0001",
      "title": "Login-Fehler prüfen",
      "state": "todo",
      "created_at": "2026-11-20T09:00:00+00:00",
      "updated_at": "2026-11-20T09:00:00+00:00"
    }
  ]
}
```

## Öffentliche Python-API

```python
from workflow import JsonStore, TaskService

service = TaskService(JsonStore("tasks.json"))
task = service.add_task("Login-Fehler prüfen")
service.move(task.id, "doing")
for item in service.list_tasks(state="doing"):
    print(item.id, item.title)
```

`Task` ist ein Dataclass mit `to_dict()` und `Task.from_dict()`. IDs haben die
Form `T-0001` und werden fortlaufend vergeben.
