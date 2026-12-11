# Installation

Diese Anleitung bringt `kch` auf einen Linux-Rechner, auf dem ein kleines Modell über einen OpenAI-kompatiblen
Server läuft (vLLM, llama.cpp, SGLang …). Referenzprofil der Doku: ein 27B-Reasoning-Modell auf vLLM mit 150.000
Tokens Kontext; andere Modelle und Fenster gehen genauso, alle Budgets leiten sich aus `context_window` ab.

## 1. Voraussetzungen

- Linux, Python ≥ 3.11, `git`
- empfohlen: `rg` (ripgrep) für schnelle Suche, `bwrap` (bubblewrap) für die Shell-Sandbox; `nsenter`
  (util-linux, meist vorhanden) für `--no-network` mit lokalem Dev-Server und Browser
- für die Browser-Werkzeuge: ein installiertes Chrome oder Chromium (kch lädt selbst keinen Browser herunter)
- ein laufender Modellserver mit OpenAI-kompatibler API und Werkzeugaufrufen

Prüfen:

```bash
python3 --version; git --version; rg --version | head -1; bwrap --version
which google-chrome chromium chromium-browser 2>/dev/null
```

## 2. Modellserver

Der Server muss Werkzeugaufrufe ausgeben (und bei Reasoning-Modellen das Reasoning getrennt). kch schickt nie
parallele Requests; eine Sequenz bzw. ein Slot genügt, der ganze KV-Cache kann so einem Request gehören.

| Server | wichtige Optionen (Beispiel) |
|---|---|
| vLLM | `--enable-auto-tool-choice --tool-call-parser <parser des Modells> --reasoning-parser <parser> --max-model-len <fenster> --max-num-seqs 1` (für Qwen: `qwen3_coder` bzw. `qwen3`) |
| llama.cpp | `llama-server -m modell.gguf --jinja -c <fenster> -np 1` (`--jinja` schaltet Werkzeugaufrufe über das Chat-Template ein) |
| Strata | `terminal/serve/server.py --engine strata --config <lauf.json> --port <port>` (geprüft mit Qwen 4 35B-A3B, siehe README) |
| SGLang | `--tool-call-parser <parser> --reasoning-parser <parser> --context-length <fenster>` |

Liefert ein Server Werkzeugaufrufe trotzdem als Text (`<tool_call>`-JSON, XML) oder Reasoning in `<think>`-Tags,
bringt kch das im Client in dieselbe Form.

Port und Modellname ermitteln:

```bash
PORT=8000   # Port deines Servers
curl -s http://127.0.0.1:$PORT/v1/models | python3 -c "import json,sys; print([m['id'] for m in json.load(sys.stdin)['data']])"
```

Der ausgegebene Name ist der Wert für `model`.

Reasoning: Je nach Server und Version kommt es im Feld `reasoning_content` oder `reasoning`. kch liest beide und
schickt es mit dem Standard `reasoning_field = "auto"` in genau dem Feld zurück, das der Server benutzt hat –
nichts einzustellen.

## 3. kch installieren

```bash
git clone https://github.com/neyisyavuz-afk/kiste-coding-harness.git ~/kiste-coding-harness   # Ziel frei wählbar
cd ~/kiste-coding-harness   # im Folgenden <repo>
python3 -m venv ~/.venvs/kch
~/.venvs/kch/bin/pip install -e '.[dev,browser,tui]'
```

**Nur benutzen, nicht entwickeln:** kch als Werkzeug mit eigenem venv, ohne Klon (Update mit `upgrade`):

```bash
uv tool install --from 'git+https://github.com/neyisyavuz-afk/kiste-coding-harness' 'kiste-coding-harness[tui,browser]'
pipx install 'kiste-coding-harness[tui,browser] @ git+https://github.com/neyisyavuz-afk/kiste-coding-harness'   # oder
kch --version   # Update: uv tool upgrade kiste-coding-harness  bzw.  pipx upgrade kiste-coding-harness
```

Scheitert `python3 -m venv` („ensurepip is not available“ / „The virtual environment was not created
successfully“), fehlt das venv-Paket der Distribution. Eine der Alternativen:

```bash
sudo apt install python3-venv            # bzw. python3.14-venv für genau diese Version (Debian/Ubuntu)
# oder ohne Systempaket mit uv (https://docs.astral.sh/uv/):
uv venv --python 3.12 ~/.venvs/kch && uv pip install --python ~/.venvs/kch/bin/python -e '.[dev,browser,tui]'
# oder mit einem älteren vorhandenen Python, das venv mitbringt:
python3.12 -m venv ~/.venvs/kch && ~/.venvs/kch/bin/pip install -e '.[dev,browser,tui]'
```

kch selbst braucht nur Python ≥ 3.11 und die Standardbibliothek; `[dev,browser,tui]` bringt pytest, Playwright und
prompt_toolkit für die Vollbild-Oberfläche (ohne `tui` gibt es nur `kch run/chat/…`; `kch` ohne Argumente nennt dann
das fehlende Extra).

Ist kein Chrome/Chromium installiert, einmal: `~/.venvs/kch/bin/playwright install chromium`.
Ohne Browser fehlen nur die Browser-Werkzeuge; `kch config` nennt den Grund.

**In den `PATH`** (damit `kch` ohne Pfad startet – die TUI ist genau dieser Ein-Befehl-Start):

```bash
mkdir -p ~/.local/bin && ln -sf ~/.venvs/kch/bin/kch ~/.local/bin/kch
command -v kch          # erwartet: ~/.local/bin/kch; sonst ~/.local/bin in den PATH (z. B. in ~/.bashrc):
# export PATH="$HOME/.local/bin:$PATH"
```

## 4. Konfiguration

```bash
mkdir -p ~/.config/kch
cp <repo>/kch.example.toml ~/.config/kch/config.toml
```

In `~/.config/kch/config.toml` mindestens prüfen bzw. anpassen:

| Schlüssel | Bedeutung |
|---|---|
| `base_url` | Endpoint mit dem Port deines Servers, z. B. `http://127.0.0.1:8000/v1` |
| `model` | Modell-ID aus Schritt 2 |
| `context_window` | vom Server bediente Länge (`--max-model-len`, `-c`) |

Mehrere Modelle stehen als Profile `[models.<name>]` in derselben Datei; `kch.example.toml` enthält drei
Beispielprofile: `qwen4` (Qwen 4 35B-A3B, 262k, das geprüfte Hauptprofil; Serving-Rezept in der README),
`qwen38-vllm` (Reasoning-Modell auf vLLM, 150k) und `openai-compatible`. kch hat keinen eingebauten Endpunkt:
Ohne Profil und ohne `base_url`/`model` bricht ein Auftrag mit einer klaren Meldung ab. Ports, Modell-IDs und Fenster an den Rechner anpassen, nicht benötigte Profile löschen, dann:

```bash
kch model                          # Profile mit Status: erreichbar, Modell-ID, Server-Kontext, geladener Checkpoint
kch model check qwen4             # Einzelheiten und Startvorschlag
kch model use qwen4 --repo ~/projekte/x   # Profil für dieses Repo merken
```

Bestehende Konfigurationen ohne Profile funktionieren unverändert (im Picker als „standard“).

Verlangt der Server einen API-Schlüssel, nur in der Shell setzen, nie in eine Datei im Repo:

```bash
export KCH_API_KEY=...        # z. B. in ~/.bashrc oder einer Datei mit Rechten 600
```

In Profilen steht nur der Name der Variable: `api_key = "${KCH_API_KEY}"` (oder `api_key_env = "KCH_API_KEY"`); ein
wörtlicher Schlüssel in der Datei wird abgelehnt. `kch config`, `kch model` und die TUI zeigen Schlüssel nie.

Persönliche Vorgaben für alle Projekte (optional): `~/.config/kch/instructions.md`.
Vorgaben je Projekt: `AGENTS.md`, `CLAUDE.md` oder `.kch.md` im Repo, Einstellungen je Projekt: `.kch.toml`
(kann Rechte nur einschränken).

Kontrolle:

```bash
~/.venvs/kch/bin/kch config      # wirksame Werte, Budgets, aktive Werkzeuge
```

## 5. Erster Lauf

Der Smoke-Test aus [`smoke.md`](smoke.md) prüft den ganzen Weg: Fehler beheben, Tests, Dev-Server,
Browser, Endkontrolle. Erwartet: Exit-Code `0`.

**Testumgebung der Projekte.** `run_tests` nimmt für pytest den Interpreter des Projekts: `.venv/bin/python`,
`venv/`, `env/`, `UV_PROJECT_ENVIRONMENT` oder die Poetry-Umgebung; sonst `python3` (oder kchs eigenes Python),
wenn es pytest hat. Fehlt pytest, führt `run_tests` nichts aus und nennt den genauen Installationsbefehl in der
Projektumgebung (z. B. `.venv/bin/python -m pip install pytest`). Am einfachsten hat jedes Testrepo eine eigene
`.venv` mit pytest und den Projekt-Abhängigkeiten.

## 6. Benutzung

```bash
kch                                                                # TUI im aktuellen Git-Repo (Terminal nötig)
kch --profile qwen4                                                # TUI mit diesem Profil (auch KCH_PROFILE)
kch --cli                                                          # klassische REPL (= kch chat)
kch run "Behebe … und ergänze einen Test" --repo ~/projekte/x     # ein Auftrag, Bericht am Ende
kch run @auftrag.md --repo .                                       # Auftrag aus Datei
kch chat --repo ~/projekte/x                                       # Dialog mit Folgeaufträgen
kch resume last                                                    # letzte Sitzung fortsetzen
kch undo                                                           # was der letzte Auftrag geschrieben hat zurücknehmen
```

Im Chat: `/diff`, `/undo`, `/notes`, `/status`, `/report`, `/exit`. Strg-C bricht nur den laufenden Auftrag ab.

In der TUI zusätzlich `/model` (Picker, Wechsel = neue Sitzung), `/models`, `/resume`, `/new`, `/compact`, `/trace`,
`/approve`/`/deny`, `/reasoning`; `Enter` sendet, `Strg-J` neue Zeile, `Strg-C` bricht nur den laufenden Schritt ab,
`Strg-O` klappt das Denken auf, `/help` zeigt alles. Startet ein Profil nicht (Server aus, falscher Checkpoint), zeigt
die TUI den Grund und den Startbefehl; ausgeführt wird er nur nach Bestätigung im Dialog.

**Erlaubnisse.** Normale Entwicklungsarbeit läuft ohne Rückfrage. Für sudo, Force-Push, Commits oder
Schreiben außerhalb des Repos: `--allow sudo,force-push,commit,outside:/pfad` oder ein Satz im eigenen
Auftrag („du darfst sudo verwenden“), den kch einmal bestätigen lässt. sudo fragt das Passwort im Terminal
ab; kch sieht es nie. Mit `--yes` entfallen die Rückfragen, mit `--non-interactive` werden riskante Befehle
abgelehnt.

**Ergebnisse.** Bericht auf stdout und unter `~/.local/state/kch/runs/<zeit>-<repo>/report.md`, daneben
`trace.jsonl`, `notepad.md` und `outputs/`. kch committet und pusht nicht ohne Erlaubnis; die Änderungen
liegen im Arbeitsbaum. Exit-Code `1` heißt „abgeschlossen mit offenen Punkten“ – auch dann, wenn das Modell selbst
etwas als offen meldet (z. B. ein Commit ohne Erlaubnis).

## 7. Aktualisieren

```bash
cd <repo> && git pull && ~/.venvs/kch/bin/pip install -e '.[dev,browser,tui]'
```

Die Testsuite (`~/.venvs/kch/bin/python -m pytest -q` in `<repo>`) liest weder `~/.config/kch` noch `KCH_*`-Variablen
und startet die Testbefehle mit dem Interpreter, der die Suite ausführt – ein System-`python3` ohne pytest im `PATH`
stört nicht.

## 8. Hinweise zum Modellserver

- Meldet der Server einen 5xx (z. B. CUDA out of memory beim ersten großen Request), nennt kch den Log des Servers,
  wenn er im Profil steht: `log = "<pfad zum Server-Log>"`. Dann den GPU-Speicheranteil bzw. das Kontextfenster
  verkleinern oder andere Programme von der Karte nehmen (ein Desktop auf derselben GPU belegt spürbar Speicher).
- Bedient der Server weniger Kontext als das Profil, warnt kch und rechnet alle Budgets mit dem echten Wert.
- Startskripte eines Profils (`start = "…"`) führt kch nur nach Bestätigung aus und zeigt danach Exit-Status und die
  letzten Logzeilen.
