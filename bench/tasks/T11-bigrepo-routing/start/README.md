# bigrepo

Synthetisches Service-Repository für interne Werkzeuge. Neben einem großen,
generierten Domänenkatalog (`bigrepo/catalog/`) enthält es das produktive
Routing-Subsystem (`bigrepo/routing/`).

Der Katalog ist bewusst als breite Bibliothek angelegt: Formatierer,
Validierer, Parser und kleine Hilfsklassen für verschiedene Fachdomänen. Er
dient als Orientierungs- und Suchraum; die Routing-Logik ist der relevante
Teil für Änderungen an der Request-Zuordnung. Der Katalog wird deterministisch
mit `tools/generate_catalog.py` erzeugt; die erzeugten Dateien sind eingecheckt
und sollen nicht von Hand gepflegt werden.

## Voraussetzungen

- Python 3.12 oder neuer
- pytest für die Tests (keine weiteren Laufzeitabhängigkeiten)

## Tests ausführen

Im Projektverzeichnis:

```bash
python -m pytest
```

## Routing-CLI

Regeln liegen in einer JSON-Datei (Standard: `rules.json`).

```bash
python -m bigrepo.routing.cli --store rules.json list
python -m bigrepo.routing.cli --store rules.json resolve /api/users
```

`resolve` gibt den Handler der besten passenden Regel aus. `list` zeigt alle
Regeln. Das globale `--store` steht vor dem Unterbefehl.

## Beispielregeln

```json
[
  {
    "rule_id": "users",
    "prefix": "/api/users",
    "handler": "user_handler",
    "priority": 10
  },
  {
    "rule_id": "api-fallback",
    "prefix": "/api",
    "handler": "api_fallback",
    "priority": 1
  }
]
```
