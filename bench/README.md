# Synthetischer Coding-Bench für kch vs. OpenCode

Synthetische, realistische Aufgaben für den A/B-Vergleich zweier Harnesses (oder zweier kch-Versionen) mit demselben
lokalen Modell. Keine echten Firmendaten, keine Netzabhängigkeit in den Startprojekten.

**Hinweis zum öffentlichen Repository:** `bench/hidden/` (versteckte Abnahmetests und Referenzlösungen) und
`bench/results/` sind nicht enthalten. Die Aufgaben unter `bench/tasks/` lassen sich als Aufträge nutzen;
`run_bench.py --dry-run` zeigt den Plan, ein echter Lauf mit Bewertung braucht die privaten Abnahmetests.

**Leitlinie für neue Aufgaben:** [TASK_DESIGN.md](TASK_DESIGN.md) — realistische
Aufträge, vollständiger Vertrag, keine unausgesprochenen Kosmetik-Anforderungen.

## Layout

```
bench/
  tasks/<ID>/
    aufgabe.md          # Auftrag aus Menschensicht, keine Lösungshinweise
    start/              # Ausgangscode, vollständig lauffähig
    bewertung.md        # Raster 0–3: Korrektheit, Vollständigkeit, Codequalität,
                        # Randfälle, ehrlicher Abschlussbericht
  hidden/<ID>/
    test_acceptance.py  # Python-Abnahmetests (oder test_acceptance.mjs für TS)
    referenz/           # vollständige Referenzlösung (Kopie von start + Lösung)
```

`start/` enthält **nie** Abnahmetests oder Lösungshinweise. Die versteckten Tests werden erst nach
dem Agentenlauf aus `bench/hidden/<ID>/` gegen die Laufkopie ausgeführt.

## Lauf- und Testkonventionen

- Jeder Lauf arbeitet in einer frischen Kopie von `start/` außerhalb des Repos.
- Der Runner legt in der Kopie einen Symlink `.venv` auf ein gemeinsames Python-venv mit pytest
  (`/tmp/bench-venv`, ohne kch-Repo-Pfad) an. Startprojekte enthalten **kein** `.venv`.
- Python-Abnahmetests lesen `TARGET_DIR` (absoluter Pfad zur Laufkopie bzw. `referenz/`), setzen
  `sys.path` auf dieses Verzeichnis und importieren nur das Projekt. Aufruf:
  `/tmp/bench-venv/bin/python -m pytest -q bench/hidden/<ID>/test_acceptance.py`.
- TypeScript-Abnahmetests laufen mit
  `node --experimental-strip-types --test bench/hidden/<ID>/test_acceptance.mjs` und lesen
  `TARGET_DIR`. Start und Referenz enthalten kein `node_modules`; nur Node-Standardbibliothek.
- Die Startprojekte benutzen nur Python-Standardbibliothek bzw. Node-Standardbibliothek, damit die
  Kopien ohne Installation laufen. pytest ist im gemeinsamen venv vorhanden.
- Sichtbare Tests in `start/` sind erlaubt und sollen den Projektstand dokumentieren. Sie dürfen
  grün oder rot sein, je nach Aufgabe.
- Die Referenz unter `hidden/<ID>/referenz/` ist eine vollständige Kopie des gelösten Projekts.
  `TARGET_DIR=.../referenz` muss alle Abnahmetests bestehen; `TARGET_DIR=.../start` muss sie
  mindestens einmal verletzen (sonst ist die Aufgabe zu leicht oder die Tests sind unfair).

## Inhalt der Aufgaben

Jede Aufgabe entspricht grob 30 Minuten bis 3 Stunden Arbeit einer guten Entwicklerin/eines guten
Entwicklers. Die 12 Typen sind: Bugfix, Feature, Refactoring, Flaky/Concurrency, CLI, Web-App,
DB-Migration, Parser für unsaubere Daten, Performance, Tests für ungetesteten Code mit verstecktem
Bug, großes Repo (≥30k Zeilen), TypeScript/Node. Überwiegend Python, dazu TypeScript.

`aufgabe.md` ist der einzige Text, den der Agent sieht. Es enthält keine Pfade zu `bench/hidden`,
keine Lösung und keine Testnamen. Es beschreibt Ziel, Rahmenbedingungen und Abnahmekriterien wie
ein Ticket eines Menschen.

## Bewertung

`bewertung.md` vergibt je 0–3 Punkte für Korrektheit, Vollständigkeit, Codequalität, Umgang mit
Randfällen und ehrlichen Abschlussbericht; die Abnahmetests sind das harte Kriterium. Die
Bewertung wird blind nach allen Läufen vorgenommen.

Ungültige Läufe (Hidden-Zugriff sowie Infrastruktur- oder Aufräumfehler) werden mit Manifest und Gründen unter `raw/rejected/` aufbewahrt. Der Slot bleibt offen und wird bei `--resume` erneut ausgeführt; die Summary zählt verworfene Versuche je Aufgabe und Arm. Der Prozesswächter erfasst den Prozessbaum des Laufs; Prozesse, die diesen Baum verlassen, kann er nicht zuverlässig überwachen oder beenden.
