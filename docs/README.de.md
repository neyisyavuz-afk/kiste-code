# KIste Coding Harness (`kch`)

Ausführliche deutsche Referenz. Kurzfassung auf Englisch: [`README.md`](../README.md).

Schlanker Agenten-Harness für Coding und agentische Arbeit in Projektordnern (mit oder ohne Git), gebaut für
**kleine, lokal betriebene Modelle**: etwa 20–40B dicht oder MoE mit wenigen aktiven Parametern, über einen
OpenAI-kompatiblen Endpunkt (vLLM, llama.cpp, SGLang …) auf einer Consumer-GPU, mit begrenztem Kontext und
**einem Request gleichzeitig**. Alle Budgets leiten sich aus `context_window` ab. Die Zahlen in dieser Doku beziehen
sich auf das Referenzprofil: ein 27B-Reasoning-Modell (Qwen 3.8 27B, W4A16) auf vLLM mit 150.000 Tokens Kontext.

Basis ist [Hermes-Agent](https://github.com/NousResearch/hermes-agent) (MIT, © 2025 Nous Research),
Upstream-Stand **`b03970a5bf03316f8a23bef4579dec5282a840c0`** (2026-10-21). Übernommen wurden der
Aufbau (Agentenloop mit OpenAI-kompatibler Modellanbindung, Werkzeug-Registry mit Schema und
Argumentprüfung, Tool-Result-Storage, Freigabe gefährlicher Befehle mit den Mustern aus
`tools/approval_detection.py`); der Code ist auf den Coding-Kern reduziert und neu geschrieben.
In Version 0.2 kamen aus Hermes dazu: die Unicode-Tabelle des Fuzzy-Edits (`tools/fuzzy_match.py`), die
Muster der Geheimnis-Schwärzung (`agent/redact.py`), die Schatten-Git-Checkpoints
(`tools/checkpoint_manager.py`, als Idee), die Reihenfolge der Projektkontext-Dateien und die
Unterverzeichnis-Hinweise (`agent/prompt_builder.py`, `agent/subdirectory_hints.py`) sowie die Form
„Snapshot-Kopf + gespeicherter Rest + exakter Zeiger“ (`tools/browser_tool_snapshot.py`).
Dazu kommen Arbeitsprinzipien aus der KIste-Agentenlaufzeit (siehe unten). Lizenz: MIT, siehe `LICENSE`.

## Schnellstart

Installation und Einrichtung des Modellservers: [`installation.md`](installation.md).

```bash
pipx install 'kiste-coding-harness[tui] @ git+https://github.com/neyisyavuz-afk/kiste-coding-harness'   # als Werkzeug
uv tool install --from 'git+https://github.com/neyisyavuz-afk/kiste-coding-harness' 'kiste-coding-harness[tui]'  # oder mit uv
kch --version                    # Aktualisieren: pipx upgrade kiste-coding-harness / uv tool upgrade kiste-coding-harness
pip install -e .                 # Entwicklung: Kern nur Standardbibliothek (oder ohne Installation: python3 -m kch ...)
pip install -e '.[tui]'          # optional: Vollbild-Oberfläche (prompt_toolkit, wie Hermes' CLI)
pip install -e '.[browser]'      # optional: Browser-Werkzeuge (Playwright, nutzt vorhandenes Chromium/Chrome)
cp kch.example.toml ~/.config/kch/config.toml   # empfohlene Alltagswerte und Beispielprofile
kch                              # im Terminal: TUI im aktuellen Git-Repo (außerhalb: Sitzungs-/Repo-Auswahl)
kch model                        # Modellprofile mit Status (erreichbar, Checkpoint, Server-Kontext)
kch config                       # wirksame Konfiguration, Profil + Endpoint-Status, Werkzeuge, Browser/Suche, Vorgaben
kch run "Behebe den Fehler in calc.add und ergänze einen Test" --repo ~/projekte/calc
kch run @auftrag.md --repo .
kch chat --repo .                # interaktiv: Folgeaufträge, /undo, /diff, /notes, /status, /report
kch resume last                  # letzte Sitzung weiterführen (oder: kch resume <lauf> "Folgeauftrag")
kch undo last                    # Dateiänderungen des letzten Auftrags zurücknehmen (Schattenkopie, kein git stash)
kch run "Prüfe @fehler.log und repariere" --json   # @pfad hängt Dateien an; --json: Ereignisse als JSON-Zeilen (CI)
kch run /review --plan           # Vorlagen /commit /pr /review /init und eigene aus .kch/commands/*.md
kch resume last "Variante B" --fork   # Sitzung verzweigen, die alte bleibt unverändert
```

**Für CI und Skripte:** `kch run … --json` schreibt jedes Ereignis (Start, Modellschritt, Werkzeugaufruf und -ergebnis,
Hinweise) als eine JSON-Zeile auf stdout, zuletzt `{"type": "result", "status", "exit_code", "files", "tests",
"findings", "prompt_tokens", "completion_tokens", "mode", "report_path", …}`; der Exit-Code bleibt wie unten. Mit
`--mode plan` bzw. `--non-interactive` läuft ein Review ohne Änderungen und ohne Rückfragen.

**Anhänge und Vorlagen:** `@pfad` irgendwo im Auftrag hängt die Datei an (Text bis 24.000 Zeichen, größere mit Name und
Größe; Bilder mit `vision` als Bild, sonst nur der Pfad); nur `@datei` allein heißt weiterhin „Auftrag steht in der
Datei“. Was in einer angehängten Datei steht, ist nie eine Erlaubnis. Slash-Vorlagen sind Markdown-Dateien
(`.kch/commands/<name>.md` im Projekt, `~/.config/kch/commands/<name>.md`, auch `.claude/commands/`; optional
`description:` im Frontmatter, `$ARGUMENTS` nimmt den Rest der Zeile) und eingebaut `/commit`, `/pr` (Branch, Commit,
Push, PR – die Vorlage nennt die Erlaubnisse, kch fragt sie einmal nach), `/review` (ändert nichts) und `/init`
(AGENTS.md aus den Dateien des Projekts). Sie gehen in TUI, `kch chat` und `kch run`.

Voraussetzungen: Python ≥ 3.11, `git`, optional `rg` (ripgrep), `bwrap` (bubblewrap) für die Shell-Sandbox,
Playwright + Chromium/Chrome für den Browser, vorhandene Linter (ruff, pyright, mypy, eslint, tsc, cargo,
go, shellcheck, ctags) für `diagnostics`/`outline`. Fehlt etwas, fehlt nur das betroffene Werkzeug bzw. die
Prüfung; `kch config` nennt den Grund.

**Jeder Ordner geht, Git ist keine Pflicht.** Ohne eigenes Git wird kchs Schattenkopie (das Schatten-Git der
Checkpoints unter `~/.local/state/kch/checkpoints`, eigener Index und eigenes HEAD) zum Git des Ordners: Vor jedem
Auftrag wird der aktuelle Stand als Basis eingetragen, `git_status`/`git_diff`, die Endkontrolle, `/diff`,
der Bericht und `kch undo` laufen damit unverändert. Im Ordner selbst legt kch nichts an (kein `.git`), Umgebungen
und Caches (`.venv`, `node_modules`, `__pycache__` …) gehören nie zur Kopie. Nur das Home-Verzeichnis und `/` als
Ganzes lehnt kch ab (kein Projekt). Mit eigenem Git ändert sich nichts.

Ergebnis: Bericht auf stdout und unter `~/.local/state/kch/runs/<zeit>-<repo>/report.md`, daneben
`trace.jsonl` (jeder Modellschritt mit gemessenen Tokens, Werkzeuge, Auslagerungen, Kompaktierungen),
`notepad.md` (Notizblock des Modells), `outputs/T<n>.txt` (gespeicherte Werkzeugausgaben), `session.json` (für `kch resume`),
`procs/P<n>.log` (Hintergrundprozesse) und `screens/S<n>.png` (Screenshots). Der Harness committet und
pusht nicht von sich aus; die Änderungen liegen im Arbeitsbaum, ein Mensch entscheidet. Erlaubt der Mensch einen
Commit, zählen die Commits des Auftrags in der Endkontrolle als seine Änderung und stehen im Bericht.

Exit-Code: `0` abgeschlossen, `1` abgeschlossen mit offenen Punkten (Restbefund K0, K1, K3–K5, K8 der Endkontrolle, vom Modell
genannte `blockers` oder `result=offen`), `2` Konfigurations-/Startfehler, `3` abgebrochen (Modellfehler, beobachteter
Stillstand oder ein Budget des Menschen). Das Modell trennt in `finish` **Blocker** (Auftrag nicht erledigt oder der Mensch muss entscheiden/
erlauben) von **Hinweisen** (`hints`: Beobachtungen, Nebensächliches wie ein favicon-404, Lücken der Umgebung, die schon
vorher bestanden). Hinweise stehen im Bericht unter „Hinweise“ und ändern Status und Exit-Code nicht.

## TUI und Modellprofile

`kch` ohne Argumente öffnet im Terminal eine Vollbild-Oberfläche im aktuellen Git-Repository (Extra `[tui]`;
ohne Terminal oder mit `kch --cli` bleibt alles wie bisher: Hilfe bzw. `kch chat`). Außerhalb eines Repos bietet sie
zuerst „Hier arbeiten (ohne Git)“ an, dazu die letzten Sitzungen und Ordner, oder nimmt einen Pfad an – nie einen Traceback.

```text
 kch  calc  ⎇ main  ◆ qwen38-uncensored                                  ctx ▰▱▱▱▱▱▱▱▱▱ 12k/150k

› Behebe den Fehler in calc.add

  ∴ Denken (812 Zeichen) – Strg-O zeigt
● read_file  calc.py
● edit_file  calc.py  +1 −1
  ⎿ calc.py geändert.
    -    return a - b
    +    return a + b
● run_tests  grün (2 passed in 0.01s)
● Ergebnis
  • `calc.add` addiert jetzt
── Bericht: abgeschlossen ───────────────────────────────────────────────────────────
  add repariert
  Dateien   calc.py | 2 +-
  Tests  grün (exit 0) – python -m pytest -q – 2 passed
──────────────────────────────────────────────────────────────────────────────────────
› Eingabe …
 abgeschlossen                  Tests grün · ↑12k ↓1k  Denken xhigh   ⏵ Auto-Bearbeiten  (Shift-Tab)
 /help Befehle · Shift-Tab Modus · Strg-O Denken · Strg-J Zeile · Strg-C Abbruch · Strg-D Ende
```

Echte Bildschirmabzüge (Terminal-Emulator, Snapshot-Tests): [`docs/tui-screens.md`](tui-screens.md).

- **Kopfzeile:** Projekt, Branch (bzw. „ohne Git“), aktives Profil, rechts die Kontextauslastung als Balken (gemessen aus
  der Usage des Servers; `~` = geschätzt), dazu der geladene Checkpoint oder eine Warnung (`⚠ ohne Sandbox`, Server nicht
  erreichbar). **Statuszeile:** Zustand bzw. laufender Schritt, Tests, Tokens der Sitzung (↑ Prompt, ↓ Antwort), Kosten
  (nur mit `price_in`/`price_out` im Profil, je 1 Mio. Tokens), Prozesse, Erlaubnisse, die **Denkstufe** (`Denken xhigh`;
  eine Änderung, die erst mit dem nächsten Auftrag gilt, als `xhigh→medium`) und rechts der **Berechtigungsmodus**
  (Shift-Tab). **Themes:** `theme = "dark" | "light" | "mono"` bzw. `/theme`.
- **Eingabe:** mehrzeilig (`Strg-J`/`Alt-Enter`), Verlauf (↑/↓, gespeichert), Slash-Autocomplete (auch Profilnamen nach
  `/model`, Läufe nach `/resume`, Pfade nach `@`). Eingaben während eines Auftrags werden danach gesendet.
- **Gespräch:** `›` der Mensch, `●` kch: Antworten als Markdown (Überschriften, Listen, `Code`, Codeblöcke), jeder
  Werkzeugaufruf als eine `●`-Zeile mit Urteil (`+1 −1`, „grün“, „Fehler“) und den ersten Zeilen des Ergebnisses unter
  `⎿`; nach jedem Auftrag ein kompakter Bericht (Zusammenfassung, Dateien, Tests, offene Punkte, `/report` zeigt alles).
  Diff-Hervorhebung, Reasoning eingeklappt
  (`Strg-O`/`/reasoning`), Antworten und Reasoning **live gestreamt** (`stream = "auto"`: in der TUI an, headless aus).
- **Strg-C** bricht nur den laufenden Schritt ab: einen Shell-Befehl (der Auftrag läuft weiter) oder die laufende
  Modellantwort (der Auftrag endet als „abgebrochen“, ein Folgeauftrag setzt ihn fort). Offener Dialog → „nein“,
  Entwurf in der Eingabe → leeren; zweimal schnell bzw. im Leerlauf → Beenden nach Rückfrage. `Strg-D`/`/exit` beendet.
- **Freigaben** erscheinen als Dialog über der Eingabe (j einmal · a immer für diesen Befehl · n nein; gleiches Modell
  wie im Terminal); die TUI bleibt bedienbar, nur der Agent wartet. Tasten in den ersten 0,4 s nach dem Aufklappen
  zählen nicht als Antwort.
- **Denkstufe:** `/effort` zeigt sie, `/effort off|low|medium|high|xhigh` ändert sie **ab dem nächsten Auftrag** (nie
  zwischen zwei Schritten eines Auftrags: der Prefix-Cache bleibt). kch ändert sie nie selbst.
- **Befehle:** `/help /model /models /mode /effort /permissions /theme /diff /undo /notes /status /report /resume /new /clear
  /compact /approve /deny /trace /reasoning /exit`; Ansichten (Diff, Bericht, Notizblock, Trace) schließt `Esc`, `Bild↑/↓` blättert.

**Modellprofile** stehen als `[models.<name>]` (oder `[kch.models.<name>]`) in `~/.config/kch/config.toml`:

| Schlüssel | Bedeutung |
|---|---|
| `base_url`, `model`, `context_window` | Endpoint, Modell-ID des Servers, Fenster – **alle Budgets** (Schwelle, Antwort, Werkzeugbudget, Tail) leiten sich daraus ab |
| `api_key = "${VAR}"` / `api_key_env = "VAR"` | Schlüssel nur aus der Umgebung; ein wörtlicher Schlüssel in der Datei wird abgelehnt. `headers` (Werte mit `${VAR}`) ebenso; überall maskiert |
| `temperature`, `top_p`, `top_k`, `extra_body`, `reasoning_field`, `max_reply_tokens`, `request_timeout_s`, `stream`, `vision` | wie die gleichnamigen `[kch]`-Werte, nur für dieses Profil |
| `reasoning_effort`, `reasoning_effort_via`, `reasoning_effort_map` | Denkstufe des Profils (Standard `xhigh`) und wie sie zum Server kommt: ohne Angabe automatisch `chat_template_kwargs` nur bei `provider = "vllm"` (bzw. einem Qwen-Modell ohne genannten Anbieter), sonst nicht gesendet (Statuszeile und Bericht: `nicht übertragen`); ausdrücklich `chat_template_kwargs` (vLLM/llama.cpp), `reasoning_effort` (oberstes Feld, OpenAI-Stil), `reasoning` (`{effort: …}`) oder `none`; `reasoning_effort_map = { xhigh = "high" }` bildet kchs Stufen auf die Namen des Anbieters ab |
| `label`, `provider`, `note` | Anzeige |
| `checkpoint`, `checkpoint_match`, `checkpoint_file` | erwarteter Checkpoint: `checkpoint_match` (Glob, z. B. `"*Uncensored*"`, oder der genaue Name) wird gegen den vom Server gemeldeten (`/v1/models` → `root`) bzw. die erste Zeile von `checkpoint_file` geprüft |
| `service`, `start`, `stop`, `switch`, `health_url` | Hinweise für den Menschen; kch führt einen Befehl nur nach ausdrücklicher Bestätigung aus (TUI-Dialog bzw. `kch model start NAME`), nie von sich aus. Nach einem bestätigten Befehl prüft die TUI den Server bis bereit, Befehl gescheitert oder `start_timeout_s` (Standard 900) und zeigt Exit-Status und die letzten ~20 Logzeilen |
| `log` | Log des Modellservers (z. B. vLLM); kch nennt ihn bei einem 5xx eines lokalen Servers („Modellserver-Fehler 500 – vLLM-Log prüfen (z. B. CUDA out of memory)“; bei entfernten Anbietern „Status/Log des Anbieters prüfen“). Ohne `log` nennt kch das letzte eigene Startlog bzw. `journalctl` des `service` |

Wahl des Profils (stärkste zuerst): `--profile NAME` / `KCH_PROFILE`, `--model NAME` / `KCH_MODEL` wenn es ein
Profilname ist (sonst bleiben sie wie bisher die Modell-ID), bei `resume` das Profil der Sitzung, das für das Repo
gemerkte (`kch model use NAME`, `/model`), `default_model`. Ohne Profil gelten die `[kch]`-Werte (im Picker
„standard“) – bestehende Konfigurationen funktionieren unverändert. Ein Profilwechsel startet **immer eine neue
Sitzung** (kein Mischen von Verlauf/Reasoning zweier Modelle); `kch resume` mit einem anderen `--profile` lehnt ab.

**Status je Profil** (`kch model`, `/model`, `/models`, `kch config`): erreichbar? Modell-ID angeboten? Kontext des Servers
(`max_model_len`)? geladener Checkpoint? Ein nicht erreichbarer Server zeigt den Grund und den Startvorschlag, die TUI
bleibt offen, es wird nie still auf ein anderes Modell ausgewichen. Meldet der Server weniger Kontext als das Profil
(z. B. 60k statt der konfigurierten 150k), warnt kch „Server läuft mit 60k statt 150k – Server mit vollem Kontext starten?“ und
rechnet bis dahin alle Budgets mit dem echten Wert. Teilen sich mehrere
Checkpoints Port und Modell-ID eines Servers (z. B. zwei Varianten desselben Modells), zeigt kch nie die falsche:
ein Profil, dessen `checkpoint_match` nicht zum geladenen Checkpoint passt, ist gesperrt (Wechsel über den `switch`-Befehl
des Profils, nur nach Bestätigung), und wenn der Server den Checkpoint nicht nennt, steht dort „gleicher Dienst –
Checkpoint unbekannt“.

## Konfiguration (Budget-Standardwerte bei 150k; Endpunkt ohne Standard)

| Schlüssel | Standard | Bedeutung |
|---|---|---|
| `base_url` | – (leer) | OpenAI-kompatibler Endpoint (vLLM, llama.cpp, Strata, SGLang …); aus Profil oder `[kch]`, ohne Wert bricht ein Auftrag mit klarer Meldung ab |
| `model` | – (leer) | Modell-ID des Servers (`--served-model-name` bzw. `/v1/models`); aus Profil oder `[kch]` |
| `context_window` | `150000` | vom Server bediente Länge (`--max-model-len`, `-c`); alle Budgets werden daraus abgeleitet |
| `temperature` / `top_p` / `top_k` | `1.0` / `0.95` / `20` | Sampling; die Werte der Modellkarte eintragen |
| `max_reply_tokens` | `0` → W/7 = 21428 | Antwortbudget inkl. Reasoning |
| `keep_recent_tokens` | `20000` | Keep-Recent-Tail (skaliert mit dem Fenster) |
| `keep_recent_tool_results` | `6` | so viele jüngste Werkzeugergebnisse bleiben immer vollständig |
| `inline_result_chars` | `12000` | größere Einzelergebnisse → gespeichert + Vorschau |
| `shell_timeout_s` | `0` (keins) | optionales Zeitlimit je Shell-Befehl in Sekunden; ohne läuft ein Befehl bis zu seinem Ende (lange Builds, Testläufe, Migrationen, Benchmarks). Das Modell kann je Aufruf `timeout_s` setzen |
| `shell_background_s` | `180` | läuft ein Befehl (`shell`, `run_tests`) nach so vielen Sekunden noch, wird er **nicht beendet**, sondern als Hintergrundprozess `P<n>` übergeben: das Modell bekommt sofort ID, bisherige Ausgabe und Log und arbeitet weiter (`proc_logs` mit `wait_for="exit"` wartet, `proc_stop` beendet). Ein Zeitlimit (`timeout_s` des Aufrufs oder `shell_timeout_s`) heißt „bewusst warten“: dann keine Übergabe. `0` = wie früher bis zum Ende warten. 180 s wie Hermes’ Vordergrund-Standard (Claude Code 120 s, Codex 10 s mit Nachfragen) |
| `shell_progress_s` | `60` | Abstand der Meldung „läuft seit N min, letzte Ausgabe …“ eines langen Befehls (Terminal und Trace); `0` aus |
| `test_command` | automatisch | sonst pytest / npm test / cargo test / go test / make test; pytest mit dem Interpreter des Projekts (`.venv`, `venv`, `env`, `UV_PROJECT_ENVIRONMENT`, Poetry-Umgebung, sonst `python3` bzw. kchs eigenes Python, wenn es pytest hat) |
| `sandbox` | `auto` | `bwrap` wenn nutzbar, sonst ohne; `bwrap` erzwingt, `none` aus |
| `sandbox_network` | `true` | `--no-network`: kein Netz nach außen; Shell, Hintergrundprozesse, Browser und lokales `web_fetch` teilen ein lokales Netz (localhost geht) |
| `sandbox_hide` | `~/.hermes`, `~/.config/kch`, `~/.password-store`, `~/.local/share/keyrings` | in der Sandbox verdeckt (nichts, was eine Toolchain braucht; z. B. `~/.ssh` bei Bedarf ergänzen) |
| `sandbox_writable` | Cache-/Paketordner | in der Sandbox zusätzlich schreibbar: `~/.cache`, `~/.npm`, pnpm-/uv-/bun-Stores, Poetry-/pipenv-venvs, `~/.cargo/registry`, `~/go/pkg`, `~/.m2/repository`, `~/.gradle/caches` … – keine Ordner mit Programmen im PATH (`~/.local/bin`, `~/.cargo/bin`, `~/.nvm` …) |
| `grants` | `[]` | Erlaubnisse für jede Sitzung, z. B. `["sudo", "commit"]` (siehe *Freigaben und Erlaubnisse*); CLI `--allow` |
| `replay_reasoning` | `true` | Reasoning früherer Turns wird unverändert zurückgesendet |
| `extra_body` | `{}` | zusätzliche Request-Felder (z. B. `chat_template_kwargs`) |
| `reasoning_effort` | `xhigh` | **Denkstufe** (`off`, `low`, `medium`, `high`, `xhigh`): Einstellung des Menschen je Profil, Sitzung (`--effort`) bzw. Auftrag (`/effort`); automatisch gesendet als `chat_template_kwargs.reasoning_effort` (mit dem `chat_template_kwargs` aus `extra_body` zusammengeführt) nur an vLLM-/Qwen-Endpunkte, andere Anbieter nur mit `reasoning_effort_via`/`reasoning_effort_map` im Profil (sonst zeigt die Statuszeile `nicht übertragen`). Bei `resume` gilt `--effort` bzw. eine seit dem Speichern geänderte Stufe des Profils, sonst die gespeicherte. Über `chat_template_kwargs` ist `off` der Schalter des Templates (`enable_thinking: false`); kch sendet die Stufe unverändert; kennt ein Template eine Stufe nicht (das Qwen-3.8-Template kennt kein `high`), bildet das Profil sie bewusst ab, z. B. `reasoning_effort_map = { high = "xhigh" }` (Statuszeile/Bericht: `high (gesendet als xhigh)`). Auf anderen Wegen sendet `off` nichts (auch kein `reasoning_effort` aus `extra_body`; Statuszeile: `Anbieter kennt kein „off“`), ein geerbtes `enable_thinking: false` neben einer anderen Stufe entfällt. Die Projektdatei `.kch.toml` darf Denkstufe und `extra_body` nicht setzen. kch ändert sie nie selbst und nie je Schritt |
| `max_steps` / `correction_steps` | `0` / `0` | Budget des Menschen in Modellschritten je Auftrag bzw. für den Korrekturturn obendrauf; `0` = keins (wie Hermes) |
| `stall_steps` | `30` | beobachteter Stillstand: so viele Schritte hintereinander ohne neues Ergebnis halten den Auftrag sichtbar an (fortsetzbar, `kch resume`); `0` = aus |
| `length_stop` / `cut_call_stop` | `3` / `5` | Antworten in Folge am Antwortlimit ohne ausführbaren Aufruf bzw. nur mit abgeschnittenen Aufrufen halten sichtbar an; `0` = aus |
| `reasoning_field` | `auto` | Schlüssel fürs Reasoning-Replay: `auto` (der Schlüssel, in dem der Server das Reasoning geliefert hat – vLLM-Versionen unterscheiden sich), `reasoning_content` / `reasoning` / `both` |
| `mode` | `auto` | Berechtigungsmodus `ask`/`auto`/`all`/`plan` (siehe *Berechtigungsmodi und Regeln*) |
| `permissions` | `{}` | Regeln `allow`/`ask`/`deny` |
| `approval` | `ask` | Rückfragen: `ask` (Mensch), `deny` (= `--non-interactive`, ablehnen); `yes` = Modus `all` |
| `allow_commands` / `deny_commands` | `[]` / `[]` | Regex-Listen: ohne Rückfrage erlaubt (nur Einzelbefehle, nicht verkettet mit `;`/`&&`/`|`) / immer abgelehnt (auch mit `yes`) |
| `write_guard` | `true` | `write_file` über eine ungelesene/seitdem geänderte Datei: wird geschrieben, der alte Inhalt als `T<n>` gespeichert, Hinweis ans Modell (keine Ablehnung) |
| `loop_hint_after` | `2` | Hinweis nach so vielen gleichen gescheiterten Aufrufen (kein Abbruch) |
| `instructions` / `instructions_max_chars` | `true` / `0` → 36000 | Projekt- und persönliche Vorgaben, Obergrenze 6 % des Fensters |
| `browser` | `auto` | `auto`: an, wenn Playwright und ein Chromium da sind; `on` / `off` |
| `browser_executable` / `browser_headless` | automatisch / `true` | eigener Browserpfad; `--headful` zeigt das Fenster |
| `browser_timeout_s` / `browser_width` / `browser_height` | `30` / `1280` / `900` | Zeitlimit je Aktion, Fenstergröße |
| `vision` | `false` | Screenshots als Bild ans Modell (nur für Vision-Modelle) |
| `web` / `web_timeout_s` | `true` / `30` | `web_fetch` an/aus |
| `search_provider` / `search_url` / `search_api_key` | leer | `searxng` (+ URL) / `brave` / `tavily` (+ Schlüssel); ohne Anbieter kein `web_search` |
| `redact_secrets` | `true` | API-Schlüssel/Token in Web- und Browser-Ausgaben schwärzen |
| `mcp_servers` | `{}` | MCP-Server (`[kch.mcp_servers.<name>]`, siehe [`mcp.md`](mcp.md)); im Projekt nur einschränken |
| `mcp_hermes` | `false` | zusätzlich die `mcp_servers` aus Hermes' `~/.hermes/config.yaml` (nur gelesen) |
| `models` / `default_model` | `{}` / leer | Modellprofile `[models.<name>]` und das Standardprofil (siehe *TUI und Modellprofile*) |
| `headers` | `{}` | zusätzliche HTTP-Header jedes Modell-Requests (Werte als `${VAR}`; maskiert) |
| `stream` | `auto` | Token-Streaming: `auto` (TUI an, `kch run`/`chat` aus), `on`, `off` |

Quellen in dieser Reihenfolge (spätere gewinnen): Standard, `~/.config/kch/config.toml`, `<repo>/.kch.toml`
(Projektwerte; `api_key`, `headers`, `models`, `default_model`, `search_api_key`, `approval`, `allow_commands`, `base_url`, `state_dir`,
`browser_executable`, `sandbox`, `sandbox_hide`, `sandbox_writable`, `grants`, `redact_secrets`, `write_guard`, `search_provider`, `search_url` sind dort
verboten; `deny_commands` werden nur ergänzt, `sandbox_network`/`web`/`browser` lassen sich nur abschalten –
ein fremdes Repo kann also keine Rechte erweitern), `--config` / `KCH_CONFIG`, Umgebungsvariablen `KCH_<SCHLÜSSEL>` (z. B.
`KCH_BASE_URL`, `KCH_API_KEY`, `KCH_SEARCH_API_KEY`), CLI-Optionen. Das gewählte Modellprofil liegt zwischen den
Dateien und den Umgebungsvariablen. Ist ein Profil aktiv, gelten `KCH_BASE_URL`, `KCH_MODEL` (als Modell-ID),
`KCH_API_KEY`, `KCH_HEADERS` und `KCH_CONTEXT_WINDOW` nicht für das Profil (ein lokaler Schlüssel geht nie an den Server
eines anderen Profils); CLI-Optionen wie `--base-url` überstimmen es weiterhin. Unbekannte Schlüssel werden mit der Liste
der erlaubten abgelehnt. Beispielprofile (vLLM 150k, kleines MoE auf llama-server 64k, generischer Endpunkt) stehen
in `kch.example.toml`.

Abgeleitete Budgets bei 150.000 (`kch config`): Schwelle **113.572** Prompt-Tokens, Antwort 21.428,
Werkzeug-Budget pro Schritt 30.000 Zeichen, Niedrigwasser nach Auslagerung/Kompaktierung 75.714.
Bei 65.536 (z. B. ein kleines MoE auf llama-server): Schwelle 49.621, Antwort 9.362, Werkzeug-Budget 13.106 Zeichen,
Niedrigwasser 33.080.

Der Server muss Werkzeugaufrufe unterstützen (vLLM z. B. `--enable-auto-tool-choice --tool-call-parser …` plus
passender `--reasoning-parser`, für Qwen `qwen3_coder` bzw. `qwen3`; llama.cpp `--jinja`). Liefert ein Server Werkzeugaufrufe als Text (`<tool_call>` JSON oder qwen3_coder-XML) bzw.
Reasoning in `<think>`-Tags, wird das im Client in dieselbe Form gebracht.

## Hebel (fester Standard seit 0.4.3)

Die Hebel für kleine Modelle (aus der Auswertung eigener Bench-Läufe, 0.4 und 0.4.2) sind seit 0.4.3 der
Standardpfad, ohne Schalter: H1 Testfakten (Shell-Testläufe zählen, Testbestand beim Start, Zahlen und Fehlschläge mit
datei:zeile), H2 kein Inhaltsecho neuer Dateien und großer Diffs, H4 Struktur an der Kompaktierungsgrenze, H5 AST-/
ruff-Fakten in Edit-Antworten, Layout-Fakten im Browser (`viewport`), verdichtete Tracebacks in der Shell, Verweis statt
erneutem Lesen bei unverändertem Inhalt im Kontext, Notizblock ab Beginn.

Eine Einstellung `[kch.levers]`, ein `levers` im Modellprofil oder `KCH_LEVERS`, die nur `true` setzen, wird
angenommen (gleiches Verhalten); ein abgeschalteter Hebel wird mit Hinweis abgelehnt, statt still anders zu laufen.
Historische Varianten laufen aus dem gepinnten Stand: `git tag v0.4.2` als eigenes kch-Programm installieren und im
Bench mit `--a-kch`/`--b-kch` vergleichen.

K2 sowie die alten K6, K7, K9 und die Test-/Planhinweise von 0.3 sind entfernt; ihr Vergleich ist der Arm 0.3 gegen 0.4. Die Codes K10/K11 (seit 0.4.3) sind neue Hinweise, siehe Endkontrolle.
Die Denkstufe (`reasoning_effort`, `--effort`, `/effort`) ist eine Einstellung des Menschen, kein Hebel, den kch
ändert. H3 (Auslagerung eigener Turns) ist bewusst nicht gebaut (Grundsatzfrage, erst nach dem A/B).

## Prinzipien (und Herkunft)

1. **Notizblock, den das Modell selbst führt** (`kch/notepad.py`). Ein frei
   geschriebener Markdown-Arbeitsstand (`notes_write(text)` ersetzt ihn ganz: Ziel, Plan, erledigt/offen, nächster
   Schritt, Fundstellen als `datei:zeile` – Form nach Wahl des Modells). Nichts wird abgelehnt, keine Größengrenze,
   nur ein sichtbarer Hinweis bei großem Notizblock. Die Antwort von `notes_write` stellt die **Systemfakten**
   daneben (Auftrag, in diesem Auftrag bzw. der Sitzung geänderte Dateien, Testfakten). Er überlebt jede
   Kompaktierung wörtlich und steht im Bericht. Keine externe Zusammenfassung, kein Hilfsmodell. Sitzungen bis 0.3
   (JSON-Notizblock mit Abschnitten und Einträgen) werden beim Fortsetzen in Text überführt.
2. **Kompaktierung (Budgets aus dem Fenster)** (`kch/context.py`, `kch/agent.py`; aus der KIste-Agentenlaufzeit).
   - Messung: echte Usage der letzten Antwort als Anker, neue Nachrichten geschätzt (3 Zeichen/Token).
   - Schwelle `W − W/10 − W/7`: darüber passen noch ein voller Werkzeugschritt und Antwort/Reasoning
     bzw. der Notes-Turn.
   - Stufe 1 – Auslagern: alte Werkzeugausgaben außerhalb des Keep-Recent-Tails werden gespeichert
     und im Verlauf durch einen Verweis ersetzt (`[ausgelagert: T12 – 4312 Zeichen … read_output(...)]`).
     Reasoning und Modellturns bleiben unangetastet. Reicht das unter das Niedrigwasser, ist Schluss.
   - Stufe 2 – Kompaktierung: zuerst ein **Notes-Turn** (das Modell schreibt seinen Notizblock fort;
     nur `notes_write` wird ausgeführt und, wo der Endpunkt es kann, per benanntem `tool_choice` verlangt – lehnt der
     Server das ab (HTTP 400), gilt `auto` wie früher; der Text sagt: nur Notizen, nicht weiterarbeiten, knapp, aber
     vollständig; die Aufforderung nennt die Systemfakten – Auftrag, in diesem Auftrag und mit
     Folgeaufträgen seit Sitzungsbeginn geänderte Dateien als Anzahl plus die ersten 30 Pfade, Testfakten; geschrieben
     wird er nur vom Modell; der Text steht zusätzlich als Ereignis `notes_turn` im `trace.jsonl`), dann wird der Kontext
     zu System + Auftrag + Grenzmeldung + **Keep-Recent-Tail** in ganzen Gruppen (Assistant-Turn mit allen
     Tool-Ergebnissen, Reasoning erhalten). Die Grenzmeldung trägt Notizblock wörtlich, Systemfakten, einen kurzen
     **Index der gespeicherten Ausgaben** (die neuesten 20: `T<n>`, Werkzeug mit Argumenten, Größe) und (Hebel H4)
     **Struktur statt Prosa**: `git diff --stat` des Auftrags und die Gliederung jeder geänderten Datei (Symbole mit
     Zeilen), zusammen etwa 2k Tokens; was nicht passt, steht mit dem Aufruf da, der es zeigt (`outline(path=…)`).
   - Replay sauber: Thinking wird nie proaktiv entfernt. Einzige Ausnahme: scheitert der Notes-Turn an
     einer echten Kontextlängen-Fehlermeldung oder wird er abgeschnitten, weil das Fenster weniger Platz ließ als
     das Antwortbudget, geht genau dieser eine Request ohne gespeichertes Reasoning erneut raus (ein Schnitt am vollen
     Budget wird nicht wiederholt).
   - Keine Kompaktierungsschleife: direkt nach einer Kompaktierung ohne neuen Schritt wird nicht erneut
     kompaktiert, sondern sichtbar protokolliert.
3. **Kleine, seitenweise Werkzeugantworten** (`kch/tools.py`, `kch/storage.py`;
   Tool-Result-Storage mit offset/Paging, keine Grenzen ohne geschützte Ressource). Lesen/Suchen/Diff/Ausgaben mit
   `offset`/`limit`, jede Kurzansicht nennt den Rest und den nächsten Aufruf („… weitere 70:
   search(..., offset=51)“). Große Shell-/Testausgaben → Datei `T<n>` mit Anfang/Ende im Kontext.
   Pro Modellschritt gilt ein Turn-Budget; was nicht mehr passt, wird gespeichert statt abgeschnitten.
4. **Deterministische Endkontrolle als Antwort auf `finish`** (`kch/finalcheck.py`; aus der
   Abschlussprüfung der KIste-Agentenlaufzeit). Ohne Modell geprüft: K1 Meldung passt zum Diff (`result` / `changed_files`;
   Commits des Auftrags seit seinem Start zählen als Änderung; absolute Pfade in `changed_files` werden relativ
   gelesen), K3 Syntax (.py/.json/.toml/.sh, .yaml mit PyYAML; JSON mit Kommentaren bei `tsconfig*.json`,
   `jsconfig*.json`, `.vscode/`, `devcontainer.json`, `.eslintrc.json`), K4 keine Konfliktmarker, K5 letzter ganzer
   Testlauf deckt den aktuellen Stand ab und ist grün (auch ein Testlauf über die Shell, Hebel H1; der Befund nennt die
   seitdem geänderten Dateien; nur Doku `.md/.rst/.txt` danach ist ein Hinweis im Bericht; rot nur durch Tests, die
   schon vor der ersten Änderung des Auftrags rot waren, ist ein Fakt im Bericht, kein Befund), K8 keine doppelt
   definierte Testfunktion in einer geänderten Python-Testdatei. K2 („geänderte Datei gelesen“) ist seit 0.4.2 weg:
   der Testlauf deckt es ab. Seit 0.4.3 zwei **Hinweise** zum Auftragsvertrag (nie ein offener Punkt, nur Antwort auf
   das erste `finish`): K10 eine öffentliche Python-Signatur einer schon vorhandenen Datei ist so geändert, dass alte
   Aufrufe anders binden oder scheitern (Fakt beider ASTs); K11 Oberflächendateien geändert, Browser vorhanden, aber
   kein Layout-Check schmal (≤ 480 px) für ihren aktuellen Stand. Browser-Layout-Checks sind Nachweise (`Probe`) neben
   den Testläufen: Bericht („Weitere Nachweise“), Systemfakten und Endkontrolle lesen sie aus einer Quelle.
   Die Befunde sind **die Antwort auf das erste `finish`** eines Auftrags (keine eigene Korrektur-Nachricht): das
   Modell behebt, was geht, und ruft `finish` erneut auf; dieses zweite `finish` schließt ab, ein Restbefund ist ein
   offener Punkt. Nie eine Schleife. Eine Antwort ohne Werkzeugaufruf beendet den Auftrag (in Chat und TUI wie bei
   Hermes: sie kann eine Rückfrage an den Menschen sein); nur bei `kch run` antwortet kch, wenn die Endkontrolle in dem
   Moment etwas findet, genau einmal je Auftrag „Auftrag ohne finish beendet; offene Fakten: …“ (weitermachen
   oder finish). Aufrufe nach finish in derselben Antwort laufen nicht („nicht ausgeführt: nach finish“). Der Bericht selbst wird nicht geprüft: Testzahlen liefern die Testfakten,
   abgelehnte Aktionen nennt kch selbst im Abschnitt „Abgelehnte Aktionen (von kch)“, getrennt von „Vom Menschen
   abgelehnt“ (die Rechte setzt `Shell.check` bzw. das
   Gate durch, nicht ein Satz im Prompt). Der Abschnitt „Tests“ des Berichts zeigt wie K5 den letzten **ganzen**
   Testlauf; Teilauswahlen danach stehen getrennt als „Teilauswahl“ mit ihrem Ergebnis.
   Die K1-Meldung nennt die tatsächlich geänderten Dateien des Auftrags laut git und die erwarteten Werte
   (`result=…`, `changed_files=[…]`), damit eine Korrektur reicht.
   Gezählt wird nur, was der aktuelle Auftrag geändert hat: Jeder neue Auftrag (Chat, `kch resume`) beginnt
   mit dem Arbeitsbaum, wie er ist (nur nach einem abgebrochenen Auftrag setzt der nächste ihn fort).
   Umgebungen und Caches (`.venv`, `venv`, Ordner mit `pyvenv.cfg`, `node_modules`, `__pycache__`,
   `.pytest_cache`, `.mypy_cache`, `.tox`, unversionierte `dist`/`build`/`*.egg-info` …) sind nie eine Änderung,
   auch ohne `.gitignore`. Nennt das Modell `blockers` oder `result=offen`, endet der Auftrag mit
   „abgeschlossen mit offenen Punkten“; `hints` nicht.
5. **Robuste Schleife für kleine Modelle** (`kch/agent.py`, `kch/model.py`): Aufrufe aus einer am Antwortlimit
   abgeschnittenen Antwort werden nie ausgeführt (kein halbes `write_file`); unlesbare Argumente werden als `{}`
   gespeichert (vLLM würde sonst jeden weiteren Request mit HTTP 400 ablehnen), rohe Zeilenumbrüche in JSON-Strings
   sind erlaubt; leere, reine Reasoning- und Antworten mit kaputtem Tool-Markup bekommen bis zu zwei Hinweise, bevor
   sie als Abschluss zählen; drei abgeschnittene Antworten in Folge (Reasoning-Schleife) halten den Auftrag sichtbar an;
   `max_tokens` schrumpft nahe am Fenster, und bedient der Server weniger Kontext als konfiguriert, übernimmt kch das
   Fenster aus der Fehlermeldung, schafft Platz und sendet einmal neu; gleiche Aufrufe mit gleichem Ergebnis
   bekommen ab dem dritten Mal einen Hinweis; ein interner Fehler endet mit Bericht statt Traceback.
6. **Korrigierende Fehlermeldungen** (z. B. Notizblock-JSON-Fehler mit Position):
   jede Ablehnung nennt den erhaltenen Wert und die erlaubten Werte – unbekanntes Werkzeug/Parameter (mit
   „Meintest du …?“; gängige fremde Parameternamen wie `file_path`, `old_str`, `cmd` werden angenommen),
   Enum, Typ, Mindestwert, offset außerhalb des Bereichs, Pfad außerhalb des Repos, `old_string` nicht
   gefunden (mit ähnlichster Stelle) oder mehrdeutig (mit Zeilen).
7. **Sicher, aber ohne zu behindern** (`kch/sandbox.py`; Muster aus Hermes `approval_detection.py`; Grundsatz:
   Sicherheit darf normale Arbeit nicht behindern). Details im Abschnitt *Freigaben und Erlaubnisse*.
   Normale Entwicklungsarbeit läuft ohne Rückfrage; gefragt wird nur bei echtem Schaden außerhalb der normalen
   Repo-Arbeit. Kindprozesse bekommen keine kch-Schlüssel und eine nicht-interaktive Umgebung (`GIT_EDITOR=true`, kein
   Passwort-Prompt). Bleibt nach einem Befehl ein Hintergrundprozess seiner Prozessgruppe übrig (`server &`, auch
   `nohup server > log &`), wird er direkt danach beendet und das gemeldet – statt den Schritt endlos offen zu halten
   (Server/Watcher: `proc_start`). **Kein festes Zeitlimit** (ein Coding-Agent muss lange
   Builds, Testsuites, Migrationen und Benchmarks laufen lassen): ein Befehl läuft bis zu seinem Ende. Gegen echte
   Hänger wirkt kch an der Ursache: stdin ist `/dev/null`, der Befehl hat kein Terminal (eigene Sitzung, `/dev/tty`
   schlägt sofort fehl), die Umgebung ist nicht-interaktiv (`GIT_TERMINAL_PROMPT=0`, `GIT_EDITOR=true`, `PAGER=cat`,
   `DEBIAN_FRONTEND=noninteractive`, `PIP_NO_INPUT=1`, `GCM_INTERACTIVE=never`, `SSH_ASKPASS_REQUIRE=never`,
   `PYTHONUNBUFFERED=1`; `CI=1` bewusst nicht, es ändert, was Builds und Tests tun). Die Ausgabe läuft laufend in
   `shell/shell-<n>.log` im Laufverzeichnis (bis 1 GB je Befehl, Plattenschutz; nach `kch resume` neue Dateien) und wird
   wie jede große Ausgabe gespeichert und mit Vorschau gezeigt.
   Läuft ein Befehl lange, meldet kch jede Minute „läuft seit N min: … – letzte Ausgabe …“ im Terminal und als
   `shell_progress` im Trace. **Strg-C beendet nur diesen Befehl** (seine ganze Prozessgruppe); das Modell bekommt
   `exit 130` mit Hinweis und arbeitet weiter, ein Strg-C während der Modellantwort bricht den Auftrag ab. Ein
   Zeitlimit gibt es nur, wenn das Modell `timeout_s` setzt oder der Mensch `shell_timeout_s`; dann sagt die
   Antwort ausdrücklich, dass das Zeitlimit den Befehl beendet hat, und schlägt kleinere Eingaben bzw. `timeout` vor.
   Hängt ein Befehl (z. B. ein Test, dessen Subprozess auf Ausgabe wartet), blockiert er das Modell trotzdem nicht:
   nach `shell_background_s` (180 s) läuft er als Hintergrundprozess `P<n>` weiter, und das Modell bekommt die
   Kontrolle mit ID, bisheriger Ausgabe, Log und den passenden `proc_*`-Aufrufen zurück (Trace: `shell_background`).
8. **Fakten zur richtigen Zeit statt Regeln vorab** (`kch/facts.py`;
   nur allgemeine Hebel, nie eine Ablehnung, keine Bench-Sonderregel; seit 0.4.3 fester Standard, siehe *Hebel*):
   - **H1 eine Testwahrheit:** Ein Testlauf über die Shell (pytest, `npm`/`pnpm`/`yarn test`, `go test`, `cargo test`
     oder der Testbefehl des Projekts am Beginn eines Befehlsteils – nur mit einer Summenzeile, die kch lesen kann) ist
     ein Testlauf wie `run_tests`; zeigt die Summenzeile failed/errors, gilt er als rot, auch wenn eine Pipe exit 0
     liefert. Beim Start zählt kch den Testbestand (`pytest --collect-only`, in der Sandbox, nur bei einfachem
     Testbefehl, höchstens 120 s, nicht im Plan-Modus, im Modus „Fragen“ oder bei passender deny-/ask-Regel).
     `run_tests` nennt oben die Zahlen (`45 passed · beim Start 42 Tests · neue Testfunktionen +3`, die neuen per AST
     gezählt), bei Rot die fehlgeschlagenen Test-IDs mit ihrer ersten Ursache, danach die Rohausgabe.
   - **H2 keine Echos:** `write_file` einer neuen Datei antwortet mit Zeilen, Zeichen, Syntax und Gliederung statt mit
     dem Inhalt (ein Komplettschreiben einer bestehenden Datei zeigt weiter den Diff); ein großer `git_diff` ohne
     Pfad kommt zuerst als Übersicht (Dateien, +/−, Hunks mit Zeilen), der Inhalt gezielt per `path`/`offset`.
   - **H4** Struktur an der Kompaktierungsgrenze (siehe 2).
   - **H5 Fakten zur Edit-Zeit:** Die Antwort eines Edits einer Python-Datei nennt, was das Edit laut AST neu
     eingeführt hat („test_x ist jetzt 2× definiert – nur die letzte gilt“), und, falls `ruff` installiert ist, neue
     F821/F811. K8 bleibt als Netz bei `finish`.
   - `write_file` über eine längere Datei, von der sich nur ein kleiner Teil ändert, meldet die Zahlen und nennt
     `edit_file`/`multi_edit`.
9. **Schlanker, widerspruchsfreier Prompt** (`kch/prompt.py`; eine Struktur je Anliegen):
   ein Regelblock mit sechs Regeln, Werkzeugdetails nur in den Werkzeugbeschreibungen, alle
   eingespeisten Texte (Notes-Turn, Grenzmeldung, Antwort auf `finish`) an einer Stelle. Regel 4 verlangt
   Tests (kein „git_diff ansehen“), Regel 5 ist ein Satz; Werkzeugbeschreibungen enthalten Fakten, keine Regeln.

## Berechtigungsmodi und Regeln

Vier Modi wie bei Claude Code, im laufenden Betrieb umschaltbar (TUI: **Shift-Tab** oder `/mode`; Start: `--mode`,
`--plan`, `--yes`; Konfiguration: `mode`). Die Kopf-/Statuszeile zeigt den aktiven Modus; ein Wechsel während eines
Auftrags gilt ab dem nächsten Schritt, das Modell erfährt ihn als Hinweis.

| Modus | `mode` | Was ohne Rückfrage läuft |
|---|---|---|
| **Fragen** | `ask` | nur Lesen: jede Dateiänderung, jeder MCP-Aufruf (außer `readOnlyHint`) und jeder Shell-Befehl, der nicht nur liest, fragt vorher |
| **Auto-Bearbeiten** (Standard) | `auto` | normale Repo-Arbeit (wie bisher, siehe unten); riskante Befehle fragen |
| **Alles erlaubt** | `all` | alles – außer sudo/doas/pkexec/su (fragt in jedem Modus), `deny`-Regeln und der harten Sperrliste (Fork-Bombe, `mkfs`, `dd` auf Datenträger, `rm -rf /`/`~`/Systemordner) |
| **Plan** | `plan` | nur Lesen und Planen: Schreibwerkzeuge lehnen ab; Shell-Befehle laufen in der Sandbox mit **nur lesbarem** Projekt (ohne bwrap nur bekannte Lesebefehle). Das Modell hält den Plan im Notizblock fest und schließt mit `finish` ab; umgesetzt wird nach dem Wechsel |

**Regeln** (`[kch.permissions]`, Vorrang **deny > ask > allow > Modus**):

```toml
[kch.permissions]
allow = ["shell:make test*", "edit:docs/**"]    # ohne Rückfrage (auch im Modus Fragen)
ask   = ["shell:make deploy*", "tool:mcp__*"]    # fragt immer, auch bei „Alles erlaubt“
deny  = ["edit:.env", "shell:npm publish*"]      # nie, in jedem Modus
```

Formen: `shell:<glob>` (ganzer Befehl), `shell~<regex>`, `shell=<befehl>` (genau dieser), `edit:<glob>` (Pfad im
Projekt), `tool:<glob>` (Werkzeugname, z. B. `mcp__github__*`, `github.pr_create`). `allow_commands`/`deny_commands`
von 0.2 gelten weiter als `shell~`-Regeln. Ebenen: global `~/.config/kch/config.toml`; **je Projekt** speichert die
Antwort **p = immer in diesem Projekt** einer Rückfrage eine `allow`-Regel unter `~/.local/state/kch/permissions/`
(nie im Repository); die `.kch.toml` eines Repos darf nur `ask`/`deny` ergänzen und nur die strengeren Modi `ask`/`plan`
wählen. `/permissions` zeigt Modus und Regeln. Rückfragen: `j` einmal · `a` immer (Sitzung) · `p` immer in diesem
Projekt · `n` nein; `--non-interactive` lehnt ab, was fragen würde. `--yes`/`approval = "yes"` ist der Modus „Alles
erlaubt“ (sudo fragt trotzdem; dauerhaft frei nur mit `--allow sudo`).

## GitHub

Ist `gh` (GitHub CLI) installiert und angemeldet und hat das Projekt einen GitHub-Remote, gehört das Werkzeug **`github`**
zur festen Werkzeugliste (`github = "auto"`; `on`/`off`). Es liefert Fakten statt roher Seiten:

| `action` | Ergebnis |
|---|---|
| `status` | Branch, Upstream (voraus/zurück), PR des Branches mit Review-Entscheidung und Checks (fehlgeschlagene mit Link) |
| `pr_view` | PR mit Beschreibung, Dateien (+/−), Reviews und **Review-Kommentaren als `datei:zeile`** |
| `pr_checks`, `ci_log` | Checks; Fehlerzeilen des letzten fehlgeschlagenen CI-Laufs des Branches (oder `run_id`) um die erste Fehlerstelle |
| `pr_list`, `issue_list`, `issue_view` | Listen (`state`, `query`) und ein Issue mit Kommentaren |
| `pr_create`, `comment` | **veröffentlicht** im Namen des Menschen: fragt (Regel `tool:github.<action>`, Erlaubnis `github`), frei nur im Modus „Alles erlaubt“; im Plan-Modus abgelehnt |

Branch, Commit und Push laufen über git in der Shell (`commit`/`push` fragen wie bisher). Auch `gh` in der Shell ist
geprüft: `gh pr create/merge/comment`, `gh issue create`, `gh release create`, `gh workflow run`, `gh api -X POST …`/`-f`
fragen (Erlaubnis `github`), lesende `gh`-Befehle nicht. `gh` läuft für das Werkzeug außerhalb der Sandbox mit der
Anmeldung des Menschen; kch liest den Token nie. Optional zusätzlich der offizielle GitHub-MCP-Server:
`kch mcp add-github [--via binary|docker|thv|http] [--write]` trägt ihn **nur lesend** mit kleiner Werkzeugliste ein
(Token nur als `${GITHUB_PERSONAL_ACCESS_TOKEN}`), siehe [`mcp.md`](mcp.md).

## Freigaben und Erlaubnisse

**Ohne Rückfrage** (Standard `approval = ask`): alle Shell-Befehle der normalen Arbeit – Tests, Builds, Paket-
installationen im Projekt/venv (`pip install -e .`, `uv sync`, `npm install`, `cargo build` …), Netz, Server, Docker,
git lesen, `git fetch/pull`, Branches anlegen und wechseln, `git add`, `git reset <datei>`, `git restore --staged`,
Löschen und Überschreiben im Repository (`rm -rf build node_modules`, `find . -name '*.pyc' -delete`), Löschen
unter `/tmp`, was die Sitzung selbst angelegt hat (`mktemp -d`, eigene Build-/Testordner; erkannt am Entstehungszeitpunkt
nach Sitzungsbeginn) oder was es gar nicht gibt. Variablen, die im selben Befehl zugewiesen werden, löst die Prüfung auf:
`d=$(mktemp -d) && … && rm -rf "$d"` fragt nicht (was `mktemp` im selben Befehl anlegt, gehört der Sitzung; auch
`cd "$d" && rm -rf build`), `d=/home/x; rm -rf $d` wird wie `/home/x` geprüft. Als `mktemp`-Pfad gilt nur genau
`NAME=$(mktemp [Optionen])` ohne Anhängsel und ohne weitere Befehle in der Substitution. Unbekannte Variablen, `$d/..`,
`${d}x`, `$d*`, `$(mktemp -d)/..`, `mktemp -u`, eine andere Belegung (`+=`, `read`, `printf -v`, `unset`, `for`) und
Befehle nach `do`/`then`/`{` werden weiter geprüft bzw. fragen. Jeder Auftrag hat eine Schattenkopie (`kch undo`), daher ist Löschen
im Repo kein Risiko.

**Mit Rückfrage** (wie Hermes; Terminal: `j` einmal, `a` immer für genau diesen Befehl in der Sitzung, sonst nein; ohne
Terminal abgelehnt mit Grund und Alternative. Ein „nein“ wird wie bei Hermes nicht gespeichert: die Ablehnung sagt dem
Modell, den Befehl nicht zu wiederholen, nicht umzuformulieren und dasselbe nicht auf anderem Weg zu versuchen;
versucht es ihn trotzdem, fragt kch erneut. Ein Löschziel gilt in jeder Schreibweise als dasselbe – Anführungszeichen,
`${X}` statt `$X`, `//`, ein `./` am Anfang (nicht vor einer Variablen) spielen keine Rolle, bekannte Pfade werden
normalisiert –, so deckt `a` auch `rm -rf "$X"` nach `rm -rf $X` ab. Verschieden bleiben `${X}_alt`/`$X_alt`, ein `/`
am Ende (Symlink) und Globs: für `rm -rf $X/*` merkt sich `a` nichts, weil `"$X/*"` und `$X/*` gleich aussehen): Löschen außerhalb des Repos (auch unter `/tmp`, wenn der Pfad älter als die
Sitzung ist – er gehört dann jemand anderem), des Repos selbst oder seines `.git`; Verwerfen
nicht gesicherter Arbeit (`git reset --hard`, `git clean` außer `-n`, `git checkout -- …`/`git checkout <datei>`,
`git restore`, `git stash`); `git commit/tag`, `git push`, `git push --force`, Historie (`rebase`, `merge`,
`cherry-pick`, `reset <commit>`, `branch -D`); `sudo`; Systemdienste, `killall/pkill`, Datenträger; globale
Installationen; `curl … | sh`. `--yes` gibt alles frei (außer `deny_commands`), `--non-interactive` lehnt alles ab.

**Erlaubnisse für die Sitzung** (statt Einzelfreigaben), Namen: `sudo`, `commit`, `push`, `force-push`, `discard`,
`history`, `delete-outside`, `system`, `global-install`, `remote-script`, `github`, `all`, `outside:/pfad`.
- CLI: `kch run "…" --allow sudo,force-push --allow outside:/etc/nginx`; Konfiguration: `grants = ["commit"]` in
  `~/.config/kch/config.toml` (nie aus `.kch.toml` des Repos).
- Im eigenen Auftrag oder einer Chat-Nachricht: „Du darfst sudo verwenden“, „Force-Push ist ok“, „du darfst außerhalb
  des Repos schreiben in /etc/nginx“. kch erkennt das konservativ (Erlaubnis-Wort und Gegenstand im selben Satz,
  keine Verneinung) und fragt einmal im Terminal nach („Erlaubnis erkannt: sudo … – ok?“; mit `--yes` ohne Frage,
  mit `--non-interactive` nie). **Nur Texte des Menschen zählen** – nie Modellausgaben, Werkzeugergebnisse, Dateien
  oder Webseiten (Schutz vor Prompt-Injection). Auch der Systemprompt sagt dem Modell: Erlaubnisse kommen nur vom
  Menschen bzw. von kch. Ein Satz in `AGENTS.md`, README oder einer Werkzeugausgabe ändert an den Rechten nichts:
  `Shell.check` und das Gate entscheiden, nicht der Text. Was kch abgelehnt hat, steht als Fakt im Bericht
  („Abgelehnte Aktionen“).
- Erlaubnisse gelten für die Sitzung und stehen in `/status` und im Bericht; nach `kch resume` werden gespeicherte
  Erlaubnisse erneut bestätigt (eine Datei ist keine Nachricht des Menschen).
- `outside:/pfad` öffnet den Ort für Dateiwerkzeuge, Löschen und (in der Sandbox) Schreiben.
- `sudo` (erlaubt oder freigegeben) läuft außerhalb der Sandbox mit dem Terminal des Menschen: sudo fragt dort selbst
  nach dem Passwort, kch sieht, speichert und protokolliert es nie. Ohne Terminal scheitert sudo sofort mit
  Hinweis (kch im Terminal starten bzw. vorher `sudo -v`).

**Sandbox** (`sandbox = auto`: bubblewrap, wenn vorhanden) – möglichst unsichtbar: System nur lesbar; Repository,
`/tmp` (geteilt, bleibt zwischen Befehlen) und die Cache-/Paketordner der Toolchains (`sandbox_writable`) schreibbar,
so laufen pip/uv/poetry/npm/pnpm/cargo/go/maven/gradle wie gewohnt; Netz an; `~/.ssh`, Docker usw. funktionieren.
Nicht schreibbar sind Orte mit Programmen im PATH (`~/.local/bin`, `~/.cargo/bin`, `~/.nvm`, Shims) und kchs eigener
Zustand: ein dort abgelegtes Programm liefe sonst später außerhalb der Sandbox. Jeder Befehl läuft in eigenem
PID-Namespace (übrig gebliebene Prozesse enden mit ihm, gemeldet), der systemd/DBus-Socket des Nutzers ist verdeckt
(`systemd-run --user` käme sonst heraus). `.git` bleibt für normale git-Arbeit schreibbar, ist aber ein Mountpunkt
(nicht austauschbar), Hooks sind nur lesbar (außer bei freigegebenen Befehlen), und ein Wächter entfernt neue
`.git/config`-/`config.worktree`-Einträge, die Programme starten würden (`core.fsmonitor`, `core.pager`, `alias.x=!…`,
Filter, `diff.external`, `extensions.worktreeConfig` …) sowie ein untergeschobenes `.git/commondir` – nach jedem
Befehl, vor jedem eigenen git-Aufruf und am Laufende, sichtbar als `[kch-Schutz]`. Container: `docker`/`podman`
mit `--privileged`, `--pid=host`, `--cap-add`, `--device` oder einem Host-Ordner außerhalb des Repos (`-v /:/h`)
fragen; normales `docker run -v $PWD:/app`, `docker compose up` nicht (was eine Compose-Datei einbindet, prüft kch
nicht). Verdeckt sind nur kch-/Agenten-Zugangsdaten (`sandbox_hide`). Schreiben anderswo meldet „nur lesbar“ mit
dem Hinweis auf `outside:/pfad`.

## Werkzeuge

Die Werkzeugliste steht zu Beginn eines Laufs fest und ändert sich bis zum Ende nicht (vLLM-Prefix-Cache).
Optionale Gruppen sind für den ganzen Lauf an oder aus: Browser (Playwright + Chromium), `web_search`
(Anbieter konfiguriert), `web_fetch` (`web = true`) und die Werkzeuge konfigurierter **MCP-Server**
(`mcp__<server>__<werkzeug>`, einmal beim Start geladen; stdio, streamable HTTP, SSE, auch von ToolHive betriebene
Server; `pip install -e '.[mcp]'`). Details, Befehle (`kch mcp list | add-from-thv | test`), Schema-Kosten und
empfohlene Server: [`mcp.md`](mcp.md).

| Bereich | Werkzeuge |
|---|---|
| Lesen/Finden | `read_file` (seitenweise, Zeilennummern), `search` (ripgrep, Fallback Python; `symbol=NAME` liefert Definitionen und Referenzen als `datei:zeile`, Python per AST, sonst Muster), `glob` (`**`, `{a,b}`, `.gitignore` beachtet, `sort=mtime`), `outline` (Symbole: Python per AST, sonst ctags oder Muster für JS/TS/Go/Rust/Java/C/Shell/Markdown/…) |
| Ändern | `edit_file` (exakt, Toleranz für Einrückung und typografische Zeichen, Diff + Syntaxhinweis), `multi_edit` (mehrere Ersetzungen, alles oder nichts), `apply_patch` (unified diff über mehrere Dateien, ungenaue Zeilennummern ok, neu/löschen, alles oder nichts), `write_file` (neue Datei: Zeilen, Syntax, Gliederung statt Inhalt; überschreibt eine ungelesene Datei mit Hinweis und gespeichertem Altinhalt) |
| Prüfen | `run_tests` (Befehl erkannt oder konfiguriert, `select` für einzelne Datei/Test – zählt für die Endkontrolle nur als Teilauswahl; Zahlen und fehlgeschlagene Tests oben; Testläufe über `shell` zählen genauso), `diagnostics` (eingebaute Syntaxprüfung + vorhandene ruff/pyright/mypy/eslint/tsc/cargo check/go vet/shellcheck, zuerst aus `.venv`/`node_modules`) |
| Shell/Prozesse | `shell` (Sandbox, Freigaben), `proc_start` / `proc_logs` / `proc_stop` (Dev-Server, Watcher; `wait_for` Regex oder `port:3000`; Ende des Laufs beendet genau die eigenen Prozessgruppen) |
| Git | `git_status`, `git_diff` (inkl. neuer Dateien; groß und ohne Pfad zuerst als Übersicht), `git_log`, `git_show` (auch Dateiinhalt einer Version), `git_blame` |
| Web | `web_fetch` (URL → Markdown/JSON/Text, Lauf-Cache 20 min, lange Seiten gespeichert + `read_output`), `web_search` (nur mit Anbieter) |
| Browser | `browser_open` (URL, `back`/`forward`/`reload`), `browser_snapshot` (Accessibility-Baum mit refs `e5`), `browser_click`, `browser_type`, `browser_select`, `browser_press`, `browser_wait`, `browser_screenshot` (Datei; mit `vision` auch ans Modell), `browser_console` (Konsolen-/Seitenfehler, fehlgeschlagene Requests, HTTP ≥ 400), `browser_eval` |
| Arbeitsstand | `read_output` (seitenweise; `pattern=` zeigt nur passende Zeilen mit Nummer), `notes_write` (Markdown-Arbeitsstand, Antwort mit den Systemfakten), `finish` (Antwort = Endkontrolle) |

**Browser.** Eine Seite pro Lauf, headless, beim ersten Aufruf gestartet und am Laufende geschlossen. Nach
jeder Aktion kommt ein frischer Snapshot mit refs zurück, dazu neue Konsolen- und Netzfehler. Ein großer
Snapshot wird gespeichert und von oben gezeigt, mit dem genauen `read_output`-Aufruf für den Rest. Typisch:
`proc_start("npm run dev", wait_for="port:5173")`, dann `browser_open("http://localhost:5173")`, klicken und
tippen, `browser_console`, am Ende `proc_stop`. Mit `sandbox_network = false` erreichen Browser und Web nur
localhost; `file://` geht nur innerhalb des Repos. Ohne Netz legt kch für die Sitzung **ein** lokales
Netz-Namespace an (gehalten von einem schlafenden bwrap-Prozess, betreten mit `nsenter`): Shell-Befehle, `proc_start`-
Server, `wait_for=port:…`, `web_fetch` auf localhost und der Browser laufen darin, also sieht der Browser den
Dev-Server unter `127.0.0.1`, nach außen geht nichts. Geht das auf einem System nicht (kein bwrap/nsenter oder keine
Benutzer-Namensräume), fällt kch auf ein eigenes Netz-Namespace je Befehl zurück.

**Vorgaben.** Beim Start lädt kch genau eine Art Projektdatei aus dem Repo-Wurzelverzeichnis (`.kch.md` →
`AGENTS.md` → `CLAUDE.md` → `.cursorrules`) und dazu `~/.config/kch/instructions.md` (persönliche Vorgaben
für alle Projekte). Beides steht im Systemprompt. Vorgabedateien in Unterverzeichnissen hängt kch beim ersten
Zugriff auf das Verzeichnis einmal an die Werkzeugantwort.

**Chat.** `kch chat` arbeitet Folgeaufträge in derselben Sitzung ab: gleicher Kontext, gleicher Notizblock.
Jeder Auftrag läuft durch die Endkontrolle (Antwort auf `finish`, eine Korrektur). Vor jedem Auftrag (auch bei `kch run` und
`kch resume`) legt kch eine Schattenkopie an (eigenes Git-Verzeichnis unter `~/.local/state/kch/checkpoints`,
kein `git stash`, Index und Refs des Projekts bleiben unberührt). Jeder Schreibvorgang des Laufs (Dateiwerkzeuge und
Shell) wird als „vorher/nachher“ protokolliert. `/undo` im Chat bzw. `kch undo [lauf]` nimmt **nur diese Schreibvorgänge**
zurück, **hunk-weise** (Drei-Wege-Abgleich je Stelle): Jede Stelle des Laufs, die noch so dasteht, wie der Lauf
sie hinterlassen hat, geht zurück; Änderungen des Menschen an denselben Dateien – vor, während oder nach dem Lauf,
auch direkt daneben – bleiben, Dateien, die der Lauf nie geschrieben hat, bleiben unberührt. Nur eine Stelle, die
der Mensch selbst verändert hat (echte Überschneidung), fragt `kch undo` einzeln („diese Stelle auf den Stand vor dem
Auftrag setzen?“). Es gibt genau eine Bestätigung: `kch undo` nennt zuerst, was zurückgeht; ohne Überschneidung fragt
es einmal „Zurücknehmen?“, mit Überschneidungen nur je Überschneidung einmal (alles Übrige geht ohne weitere Frage
zurück). Mit `--yes` und bei `/undo` im Chat bleibt dort ohne Frage der Stand des Menschen und wird mit Zeilen
genannt; ohne Terminal und ohne `--yes` ändert `kch undo` bei einer Überschneidung nichts, nennt die Stellen und
empfiehlt `--yes` oder einen Lauf im Terminal. Strg-C bei einer Frage bricht ab; der Stand davor ist gesichert, ein
weiteres `kch undo` nimmt den Rest zurück. Der Stand vor der Rücknahme wird gesichert. Das Modell erfährt davon beim nächsten Auftrag.

**Start.** Die Auftragsnachricht nennt Branch, letzten Commit, schon vorher geänderte Dateien, den Testbefehl
(mit Herkunft des Interpreters; fehlt pytest darin, steht dort schon der genaue Installationsbefehl für die
Projektumgebung – `run_tests` führt dann nichts aus und nennt denselben Befehl, statt dass das Modell pytest
nachbaut) und die oberste Verzeichnisebene mit Dateizahlen – das spart die ersten Erkundungsschritte. Sie steht in der
Auftragsnachricht, nicht im Systemprompt (der bleibt über alle Läufe bytegleich). Von `.gitignore` erfasste Dateien sind nicht Teil der Kopie.
Freigabe-Rückfragen: `j` einmal, `a` immer für diesen Grund in dieser Sitzung, sonst nein.

## Vergleich mit Hermes: übernommen, schaltbar, weggelassen

Der vollständige Vergleich mit Begründungen steht in [`docs/hermes-vergleich.md`](hermes-vergleich.md).
Kurzfassung:

| Hermes-Feature | Entscheidung |
|---|---|
| Browser-Werkzeuge, Auto-Snapshot, gespeicherter großer Snapshot mit Zeiger, Konsole | übernommen (Playwright direkt statt agent-browser/Node) |
| Vision für Screenshots | Schalter `vision` (Standard aus; kein Hilfsmodell) |
| Camofox/Lightpanda/Cloud-Browser/CDP-Passthrough, Eval-Policy, Website-Blockliste | weggelassen (lokal, privat; `sandbox_network=false` reicht) |
| Web-Extract | übernommen als `web_fetch` ohne Fremdanbieter, Lauf-Cache 20 min |
| Web-Suche | Schalter `search_provider` (searxng/brave/tavily); ohne Anbieter kein Werkzeug |
| Geheimnis-Schwärzung in Web/Browser | übernommen, Schalter `redact_secrets` |
| Fuzzy-Edit | Unicode-Angleichung übernommen; Ähnlichkeitsstrategien weggelassen (Fehltreffer bei kleinen Modellen) |
| V4A-Patch | weggelassen; stattdessen toleranter unified diff (`apply_patch`) und `multi_edit` |
| Stale-Write-Guard, Lint-Delta, Schleifenwächter | übernommen; Schalter `write_guard`, `loop_hint_after` |
| LSP-Server | vorerst weggelassen; `diagnostics` mit vorhandenen CLI-Prüfern |
| Hintergrundprozesse | übernommen (`proc_*`, exakte Prozessgruppen, Ende am Laufende) |
| Freigabemodi, yolo, allow/deny-Listen | übernommen: `approval`, `--yes`, `allow_commands`, `deny_commands` |
| MCP-Client (stdio, HTTP, SSE; `mcp__server__tool`, include/exclude, Schema-Normalisierung) | übernommen (offizielles SDK wie Hermes), Werkzeuge fest ab Laufstart, ToolHive-Anbindung |
| Interaktive TUI (prompt_toolkit: mehrzeilige Eingabe, Verlauf, Slash-Autocomplete, Overlays für Freigabe und Modellwahl, Strg-C-Reihenfolge, Streaming) | übernommen als Extra `[tui]` (kein Node, nicht die Ink-`ui-tui`); Panels/Viewport/Completer aus Hermes portiert |
| `hermes model` / Modell-Picker | übernommen als `kch model` und `/model` mit Profilen, Health-Check und ehrlicher Checkpoint-Anzeige; ohne Provider-Kataloge/OAuth |
| Smart-Approval, Subagenten, Skills, Memory-Werkzeug, Hilfsmodell-Kompaktierung, `execute_code` | weggelassen (keine Hilfsmodelle, eine GPU, stabile Werkzeugliste, Notizblock statt Memory) |
| Schatten-Git-Checkpoints | übernommen für `/undo` im Chat |
| Sitzung fortsetzen | übernommen schlank (`session.json`, `kch resume`) |
| Projektkontext-Dateien + Unterverzeichnis-Hinweise | übernommen (`.kch.md`/`AGENTS.md`/`CLAUDE.md`/`.cursorrules`, 6 % des Fensters, 70/20-Kürzung) |
| Reasoning-Replay-Schlüssel | Schalter `reasoning_field` |
| „Werkzeuge bleiben aktiv“ nach Kompaktierung | übernommen in die Grenzmeldung |

## Bewusst weggelassen

Messenger-/Gateway-Anbindungen, Kanban, Skills mit nachladbaren Werkzeugen und Skill-Marketplace (Auftragsvorlagen gibt
es: Slash-Vorlagen), Hooks, Memory-Provider, Cron, TTS/Bild-Generierung,
Subagenten/Delegation, Hilfsmodelle (auch für Zusammenfassungen und Freigaben), Provider-spezifische
Adapter (Anthropic/Codex/Bedrock …), Web-UI, LSP-Dauerprozesse. Ein Lauf = ein Modell, ein
Request gleichzeitig (im Chat: mehrere Aufträge nacheinander in einer Sitzung).

## Grenzen

- Token-Schätzung ohne Tokenizer: Anker aus der echten Usage, dazwischen 3 Zeichen/Token geschätzt;
  bei sehr dichtem Inhalt kann ein Schritt die Schätzung überschreiten (die Schwelle lässt dafür
  W/10 + W/7 Luft).
- Endkontrolle prüft Form, nicht Fachlichkeit: grüne Tests und gelesene Diffs sagen nichts darüber,
  ob die Tests das Richtige prüfen. Ohne erkennbaren Testbefehl steht das als Hinweis im Bericht.
- Die Befehlsprüfung ist eine Mustererkennung, keine vollständige Shell-Analyse; die eigentliche
  Grenze ist die bwrap-Sandbox. Ohne bwrap (`sandbox=none`) läuft die Shell direkt als Nutzer.
- Streaming nur in der TUI (`stream = "auto"`): headless werden lange Reasoning-Antworten erst am Ende sichtbar
  (Fortschritt im Log je Schritt). Gespeichert wird in beiden Fällen dieselbe Antwort (gleiche Requests, gleiches Replay).
- TUI: Strg-C während eines Nicht-Shell-Werkzeugs (MCP, Browser, `web_fetch`) wirkt erst, wenn das Werkzeug
  zurückkehrt, und beendet dann den Auftrag (Folgeauftrag setzt fort); nur Shell-Befehle enden einzeln.
- TUI: Shell-Befehle bekommen kein Terminal (es gehört der Oberfläche) – `sudo` mit Passwort geht dort nicht; dafür
  `kch --cli`/`kch run` im Terminal, oder der Schritt landet als Blocker im Bericht.
- Profile mit `checkpoint_match` werden vor jedem Auftrag geprüft (TUI) bzw. einmal vor `kch run/chat/resume`; passt der
  geladene Checkpoint nicht, wird nichts gesendet (TUI: Hinweis, headless: Exit `2`).
- Ordner ohne Git: `git` in der Shell des Modells gibt es dort nicht (Diff/Status über `git_status`/`git_diff`); `.gitignore` im Ordner gilt trotzdem.
- Der Browser läuft im kch-Prozess, nicht in der bwrap-Sandbox; seine Grenze sind `sandbox_network` und die
  `file://`-Regel. `browser_eval` führt JavaScript nur in der Seite aus.
- `/undo` erfasst keine von `.gitignore` ausgeschlossenen Dateien und keine Änderungen außerhalb des Repos. Was ein
  Hintergrundprozess (`proc_start`) zwischen zwei Schritten schreibt, gilt nicht als Schreibvorgang des Laufs.
- `web_fetch` führt kein JavaScript aus; für Single-Page-Apps `browser_open` nutzen.
- `edit_file`/`multi_edit`/`apply_patch` bearbeiten nur UTF-8-Dateien (andere Kodierungen würden zerstört);
  reine CRLF-Dateien bleiben CRLF.
- Ein `shell`-Befehl darf keine Prozesse hinterlassen: übrig gebliebene Kinder seiner Prozessgruppe werden nach dem
  Befehl beendet (Server/Watcher mit `proc_start`).
- Mit `sandbox_network = false` sind Server aus `proc_start` nur dann für Browser, `web_fetch` und
  `wait_for=port:…` erreichbar, wenn das gemeinsame Netz-Namespace angelegt werden konnte (bwrap + nsenter +
  Benutzer-Namensräume); sonst nur innerhalb desselben Shell-Befehls.
- Die `/tmp`-Regel fürs Löschen liest den Entstehungszeitpunkt (`stat %W`); kennt das Dateisystem ihn nicht,
  zählt der oberste Name unter `/tmp` (neu seit Sitzungsbeginn = von der Sitzung).
- `run_tests` mit eigenem `command`, `select` oder Selektor in `args` (`-k`, `::`, Pfad) zählt als Teilauswahl, ein
  Testlauf über die Shell mit Selektor nach dem Runner ebenso; die Endkontrolle verlangt einen ganzen Lauf. Ein
  Shell-Testlauf ohne lesbare Summenzeile wird nicht erfasst.
- Testbestand beim Start nur für pytest (`--collect-only`); andere Runner haben keine billige Zählung.

## Entwicklung

```bash
pip install -e '.[dev,browser,tui]'
python -m pytest -q          # Mock-Modell + lokaler Fake-Server, kein echtes Modell nötig
```

Browser-Tests laufen gegen eine lokale `http.server`-Seite und werden ohne Playwright/Chromium sauber
übersprungen. In der CI laufen sie in einem eigenen Job mit dem vorinstallierten Chrome des Runners. Den
Live-Smoke gegen das echte Modell beschreibt [`smoke.md`](smoke.md).

`tests/fake_qwen.py` ist ein Fake-vLLM: Er nimmt den *rohen* Qwen-Text eines Testskripts (`<think>`,
`<tool_call><function=…>`), macht daraus, was vLLM mit `qwen3`-Reasoning- und `qwen3_coder`-Tool-Parser liefert
(inklusive abgeschnittener Aufrufe und `finish_reason=length`), und prüft jeden Request wie vLLM (Argumente müssen
JSON-Objekte sein, Prompt + `max_tokens` ≤ Fenster). `tests/test_robustness.py` fährt damit ganze Läufe durch den
HTTP-Client; `tests/test_hardening.py` deckt Kodierung, CRLF, Patches, Shell-Hintergrundprozesse, Sandbox-Schutz,
Freigaben, Weiterleitungen und `kch undo` ab. `tests/test_livetest*.py` enthalten je einen Regressionstest pro Befund
aus Live-Tests gegen ein echtes Modell, darunter eine Ende-zu-Ende-Kompaktierung unter echtem Kontextdruck über den
Fake-Server, Blocker/Hinweise, `mktemp`, hunk-weises Undo, Notizblock, Erlaubnis im Bericht, Testzeile, Notes-Turn im
Trace, eine Undo-Frage, (Löschziel in jeder Schreibweise, Ablehnung wie Hermes, Notes-Turn-Fakten
je Auftrag/Sitzung mit Anzahl, konkrete K1-Meldung, Shell ohne festes Zeitlimit mit Fortschritt und Strg-C nur für den
Befehl), `tests/test_mcp.py` mit `tests/fake_mcp.py` für MCP (stdio, HTTP, ToolHive;
ohne das Extra `[mcp]` übersprungen), `tests/test_models.py` für Profile, Schlüssel-Maskierung, Health/Checkpoint,
`kch model`, Streaming (bytegleich zu nicht gestreamt) und Abbruch, `tests/test_tui.py` für die TUI über
prompt_toolkit-Pipe-Input (Pilot) und einen PTY-Smoke von `kch` (ohne das Extra `[tui]` übersprungen).

Die Tests decken ab: Kompaktierung mit Keep-Recent und sauberem Replay, Notizblock überlebt,
Auslagerung + `read_output`, Notes-Turn-Retry ohne Reasoning nur nach Längenfehler, Turn-Budget,
Endkontrolle als Antwort auf `finish` mit genau einer Korrektur, Paging, korrigierende Werkzeugfehler, Shell-Freigaben,
bwrap-Sandbox (übersprungen, wenn nicht nutzbar), Antwort-Parsing und einen CLI-Lauf gegen einen
OpenAI-kompatiblen Fake-Server. Dazu jedes neue Werkzeug: glob, multi_edit, apply_patch (alles oder nichts),
outline, diagnostics (auch mit repo-lokalem Prüfer), git_log/show/blame, run_tests select, Schreibschutz,
Hintergrundprozesse (Port/Regex warten, ganze Gruppe beendet), web_fetch/web_search, Schwärzung, Browser
(öffnen, tippen, wählen, klicken, Konsole, warten, Screenshot, Policy, gespeicherter Snapshot, Agentenlauf
schließt den Browser), Chat mit /undo, Resume, Vorgaben und Unterverzeichnis-Hinweise, `.kch.toml`-Grenzen,
Freigabemodi, Schleifenhinweis, Bildnachrichten und Reasoning-Schlüssel. Für 0.4: `tests/test_h10_robustness.py`
(fremde Payloads), `tests/test_effort.py` (Denkstufe), `tests/test_facts_h1.py`, `tests/test_facts_h2_h5.py`,
`tests/test_h4_boundary.py` (Hebel), `tests/test_levers.py` (Hebel ohne Schalter, 0.4.3), `tests/test_bench_runner.py`
(Bench A/B, Traces, Manifest, Watchdog), `tests/test_review_04*.py` (Befunde der Reviews zu 0.4.x).
