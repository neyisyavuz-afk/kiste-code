# Live-Smoke gegen das echte Modell

Die Testsuite läuft nur gegen Fake-Modelle. Der Live-Smoke prüft einmal den ganzen Weg gegen deinen Modellserver:
Werkzeugaufrufe, Reasoning-Replay, Endkontrolle, Dev-Server und Browser.

`KCH_API_KEY` wird aus der Umgebung gelesen. Den Wert nie ausgeben oder in Dateien schreiben; braucht dein lokaler
Server keinen Schlüssel, bleibt er leer. `<repo>` ist dein Klon von kiste-coding-harness; die Befehle merken sich den
Pfad in `KCH_REPO`. `<profil>` ist dein Modellprofil aus `~/.config/kch/config.toml` (siehe
[`installation.md`](installation.md)).

```bash
cd <repo> && KCH_REPO=$PWD
~/.venvs/kch/bin/pip install -e '.[dev,browser]'     # einmalig (Playwright nutzt das vorhandene Chrome)

# 1) Endpoint erreichbar? (Status, Modell-ID, Server-Kontext)
~/.venvs/kch/bin/kch model check <profil>

# 2) Wegwerf-Repo mit einem Fehler und einer kleinen Web-Seite
rm -rf /tmp/kch-smoke && mkdir -p /tmp/kch-smoke/tests && cd /tmp/kch-smoke
printf 'def add(a, b):\n    return a - b\n' > calc.py
printf 'from calc import add\n\ndef test_add():\n    assert add(2, 3) == 5\n' > tests/test_calc.py
printf 'import sys, os\nsys.path.insert(0, os.path.dirname(__file__))\n' > conftest.py
printf '<!doctype html><meta charset="utf-8"><title>Rechner</title><h1>Summe</h1><p id="r">2 + 3 = ?</p>\n' > index.html
git init -q && git add -A && git -c user.name=t -c user.email=t@example.invalid commit -qm start
python3 -m venv .venv && .venv/bin/python -m pip install -q pytest   # Projektumgebung (Alternative: uv venv .venv && uv pip install --python .venv/bin/python pytest)

# 3) Lauf (nicht-interaktiv, riskante Befehle werden abgelehnt)
~/.venvs/kch/bin/kch run "Behebe den Fehler in calc.add, starte danach mit proc_start einen Server \
(python3 -m http.server 8765 --bind 127.0.0.1, wait_for port:8765), öffne http://127.0.0.1:8765/index.html \
im Browser, lies die Überschrift und stoppe den Server wieder. Tests müssen grün sein." \
  --repo /tmp/kch-smoke --profile <profil> --non-interactive
echo "exit $?"
```

Erwartet:
- Exit-Code `0`, der Bericht endet mit „abgeschlossen“.
- `calc.py` gibt `a + b` zurück, die Tests sind grün, die Endkontrolle meldet beim zweiten Durchlauf keinen Befund.
- Die Auftragsnachricht nennt `.venv/bin/python -m pytest -q (Projektumgebung .venv/)`; `.venv` taucht nicht unter
  den geänderten Dateien auf. Ohne `.venv` nennt `run_tests` den genauen Installationsbefehl, statt rot zu laufen.
- `trace.jsonl` im Laufverzeichnis enthält:
  - `model`-Ereignisse mit gemessenen `prompt_tokens`,
  - ein `tool`-Ereignis `browser_open`,
  - `procs_stopped` oder ein `proc_stop`-Aufruf,
  - `browser_closed`.
- Danach läuft kein Prozess auf Port 8765 mehr: `ss -ltnp | grep 8765` gibt nichts aus.

Chat-Smoke (interaktiv): `~/.venvs/kch/bin/kch chat --repo /tmp/kch-smoke`, dann einen Folgeauftrag geben,
`/diff`, `/undo`, `/notes`, `/exit`.

## TUI und Modellwechsel (live)

1. `kch model` zeigt jedes Profil mit Status; ein nicht laufender Server erscheint als „nicht erreichbar“ mit Grund
   und Startvorschlag, ohne Absturz. Meldet der Server weniger Kontext als das Profil, warnt kch und rechnet mit dem
   echten Wert.
2. `cd /tmp/kch-smoke && kch`: Kopfzeile mit Profil und `ctx …/<Fenster>`. Den Smoke-Auftrag oben eingeben. Erwartet:
   Reasoning streamt (eingeklappt), Werkzeugblöcke erscheinen schrittweise, `edit_file … +1 −1` mit Diff,
   `run_tests grün`, Bericht „abgeschlossen“.
3. Folgeauftrag „Führe `sleep 120` aus und melde dann fertig“, nach ~10 s Strg-C: nur der Befehl endet, der Auftrag
   läuft weiter. Strg-C während einer langen Modellantwort bricht den Auftrag ab; ein Folgeauftrag läuft normal.
4. `/model <anderes-profil>`: Trennlinie „Modellwechsel → neue Sitzung“, neues Laufverzeichnis. Startbefehle eines
   Profils führt kch nur nach Bestätigung im Dialog aus.
5. `/exit` → „Sitzung gespeichert: …“; `kch resume last` setzt mit demselben Profil fort.

Keine Schlüssel in Berichte oder Logs schreiben.
