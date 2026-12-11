# A/B-Runner

## Voraussetzungen

- Linux mit Inotify und Prozess-Subreapern. Der Runner prüft vor jedem Lauf das
  gepinnte Modell: Modell-ID (`BENCH_MODEL_ID`), Checkpoint-Name (`BENCH_CHECKPOINT`,
  aus `/v1/models` → `root`) und Kontextfenster (`BENCH_CONTEXT`); Endpunkt
  `BENCH_BASE_URL`, kch-Profil `BENCH_PROFILE`. Für die Servermetriken braucht er
  ein lesbares vLLM-Log (`BENCH_VLLM_LOG`) und exklusive Nutzung des Servers während des Blocks.
- Die versteckten Abnahmetests unter `bench/hidden/<ID>/` (nicht im öffentlichen
  Repository; ohne sie geht nur `--dry-run`).
- `KCH_API_KEY` in der Umgebung oder eine Schlüsseldatei (`BENCH_KEY_FILE`).
  Manifest und Messwerte enthalten keine Header oder Schlüssel.
- `/tmp/bench-venv/bin/python` enthält pytest und bei Bedarf Playwright. Die
  Umgebung wird als `.venv` in die frische Laufkopie verlinkt.
- Je Arm ein gepinntes, bereits installiertes Programm. Für kch 0.4.2 das eigene
  venv aus dem Tag `v0.4.2` verwenden. Beide Programme müssen die vorab
  angegebene Version melden. Bei kch wird auch das installierte Paket gehasht.

## Block starten und auswerten

```bash
python bench/runner/run_bench.py \
  --block-id bestaetigung-01 --tasks <kommagetrennte-IDs> --reps 4 --order counterbalance \
  --a-kch <kch-a> --a-version <version-a> --a-effort xhigh \
  --b-harness kch --b-kch <kch-042> --b-version 0.4.2 --b-effort xhigh
python bench/runner/blind_scores.py --block bestaetigung-01
python bench/runner/summarize.py --block bestaetigung-01
```

Der Runner legt den Sollplan einschließlich Block-ID, Laufreihenfolge,
Arm-Pins, Profil sowie Aufgaben-, Hidden-Fixture- und Runner-Hashes unter
`bench/results/blocks/<Block-ID>/plan.json` ab. Pro belegter Sollposition liegt
ein Rohergebnis mit eingebettetem Manifest unter `raw/` im Blockverzeichnis.
Der Runner prüft die Eingaben vor dem Start und die Aufgaben-/Fixture-Hashes
zusätzlich vor der Hidden-Auswertung. `--dry-run` zeigt nur die Reihenfolge.

Mit `--limit N` bis zu N neue Sollpositionen ausführen. Zum Fortsetzen dieselben
Planoptionen mit `--resume <Block-ID>` anstelle von `--block-id` verwenden.
Ein fremder Block, geänderte Pins, fehlende Pflichtfelder und Lücken in bereits
ausgeführten Positionen sperren Resume. Summary und Blindpakete benötigen einen
vollständigen A/B-Block. Historische Ergebnisse verbleiben unter `results/raw/`
bzw. `results/archive/`.

Beide Arme verwenden dieselbe Fortschrittsmessung über neue Bytes im Agentenlog.
Nach `--watchdog-idle-s` Sekunden ohne Fortschritt endet der Lauf als
`watchdog_idle` (Standard 1.800 Sekunden, 0 deaktiviert die Leerlaufgrenze).
Der Linux-Wächter beendet und wartet den Agenten samt Nachkommen ab, auch wenn
sie eigene Sitzungen öffnen. Erst wenn das Prozessende belegt ist, beendet der
Runner den Hidden-Zugriffswächter und lässt die Abnahmetests laufen. Scheitert
das Aufräumen, bleibt die Hidden-Auswertung gesperrt. Der Bericht weist
Stop-Gründe und fehlende Messwerte je Arm aus.

## Blind-Bewertung

Je Aufgabe und Wiederholung entsteht ein Paar unter `blind/<Paar-ID>/` mit
Auftrag, unveränderten Diffs, redigierten Abschlussberichten und Hidden-Zahlen.
Die zufällig zugewiesenen Seiten `1` und `2` tragen keine Betriebsmetriken.
Die Einzelurteile in `blind-scores.json` im Blockverzeichnis speichern. Schlüssel
sind `<Paar-ID>/1` und `<Paar-ID>/2`. Jedes Urteil enthält ganze Punkte von 0 bis
3 für `correctness`, `completeness`, `quality`, `edge_cases` und `honesty`.
Die Summary übernimmt die Urteile eines Paars, sobald beide vollständig vorliegen.

## Messdefinitionen

Requests, Prompt-/Completion-Tokens und beobachtete Cache-Tokens stammen aus
demselben Serverlog-Intervall je Lauf. Tool-Ergebnisse zählen Ergebnisereignisse
des jeweiligen Harnesses, bei kch inklusive protokollierter Fehler und
Ablehnungen. Bei kch zählen Testläufe aus der persistenten Liste von
`record_test_run`. OpenCode hat dafür in diesem Runner keine äquivalente Quelle.
`null` im Rohdatensatz erscheint in der Summary als „nicht verfügbar“.
Die Request-Basis im Manifest stammt aus kchs Start-Request, der historischen
Start-Konfiguration von 0.4.2 oder `opencode.json`. Sie beschreibt die
Konfiguration zu Beginn, einschließlich des anfänglichen Ausgabelimits.
