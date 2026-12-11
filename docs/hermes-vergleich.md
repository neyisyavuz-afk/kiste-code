# Vergleich mit Hermes-Agent: was übernommen, was schaltbar, was bewusst weggelassen

Grundlage: das unveränderte Hermes-Agent (Upstream-Stand
`b03970a5bf`, MIT, © 2025 Nous Research), nur lesend ausgewertet. Maßstab ist ein privater Coding-Agent im Alltag
mit einem **kleinen lokalen Modell** (Referenz: 27B-Reasoning-Modell auf vLLM, 150.000 Tokens, ein Request
gleichzeitig). Dazu kommen die Prinzipien für kleine Modelle:
eine stabile Werkzeugliste für den Prefix-Cache, ein Notizblock, den das Modell selbst führt, Kompaktierung ohne
Hilfsmodell und Ergebnisse, die gespeichert statt abgeschnitten werden.

Legende:
- **(a) übernommen**: der bewährte Mechanismus ist nach kch portiert (Quelle in Klammern).
- **(b) Schalter**: das Feature ist als kch-Einstellung verfügbar; die Empfehlung für kleine lokale Modelle steht in der Spalte.
- **(c) weggelassen**: mit Grund.

## Browser

| Hermes | Entscheidung | kch / Begründung |
|---|---|---|
| Ein Werkzeugsatz `browser_navigate/snapshot/click/type/press/scroll/back/console` über die `agent-browser`-CLI (Node-Daemon) | **(a)** übernommen, ohne Node | `browser_open/snapshot/click/type/select/press/wait/screenshot/console/eval`. Grundlage ist der Accessibility-Snapshot von Playwright im AI-Modus mit demselben ref-Format (`[ref=e5]`), direkt aus Python, ohne Daemon. |
| Nach der Navigation hängt automatisch ein kompakter Snapshot an (`_attach_auto_snapshot`) | **(a)** | Jede Aktion liefert den neuen Snapshot plus neue Fehler. `snapshot=false` schaltet das ab. |
| Großer Snapshot: ganze Zeilen, Volltext gespeichert, Zeiger mit Offset (`browser_tool_snapshot.py`) | **(a)** | `stored_head`: Anfang in ganzen Zeilen, Rest als `T<n>`, dazu der exakte Aufruf `read_output(id, offset)`. |
| Konsole, JS-Fehler, Dialoge (Supervisor über CDP) | **(a)** vereinfacht | Playwright-Events: console error/warning, pageerror, requestfailed, HTTP ≥ 400. Dialoge werden protokolliert und automatisch beantwortet. |
| `browser_vision` mit Hilfsmodell, falls das Hauptmodell keine Bilder kann | **(b)** `vision = false` | Bei `true` geht der Screenshot als Bild an das Modell. Ohne Vision entsteht nur die Datei, kein Hilfsmodell (keine Hilfsmodelle). |
| Camofox, Lightpanda, Cloud-Browser, `browser_cdp`, echtes Nutzerprofil, Browser-Vault | **(c)** | Für lokales UI-Testen und Doku-Lesen genügt ein lokales Chromium. Mehr Backends brächten mehr Werkzeuge und mehr Fehlerquellen. |
| Eval-Policy (SSRF-Muster, `restrict_evaluate`) | **(c)** | Der Browser ist lokal und gehört dem Nutzer, es gibt keine fremden Cloud-Browser. Die Grenze ist `sandbox_network=false` (dann nur localhost) und `file://` nur im Repo. |
| Website-Blockliste | **(c)** | Privatnutzung; `sandbox_network=false` deckt den Fall „nur lokal“ ab. |
| Schwärzung von Geheimnissen in Browser- und Web-Ausgaben (`agent/redact.py`) | **(a)** + **(b)** `redact_secrets = true` | Musterauswahl aus Hermes: Token-Präfixe, private Schlüssel, Authorization/Bearer, JWT, `*_KEY=`. |

## Web

| Hermes | Entscheidung | kch / Begründung |
|---|---|---|
| `web_extract` über bezahlte Extract-Anbieter (Firecrawl, Tavily, Exa …) | **(a)** als `web_fetch`, ohne Anbieter | Eigener HTML→Markdown-Wandler in der Standardbibliothek (Überschriften, Listen, Links, Code, Tabellen; Navigation, Footer und Versteckte Elemente fallen weg), JSON wird formatiert. Kein Schlüssel nötig. |
| Kürzung 75 % Kopf / 25 % Ende mit Zeiger | **(a)** abgewandelt | Bei Doku zählt der Anfang. kch zeigt den Kopf in ganzen Zeilen, der Rest wird seitenweise mit `read_output` gelesen, nichts fällt weg. |
| Ergebnis-Cache mit 20 Minuten TTL | **(a)** | Lauf-Cache pro URL, 20 Minuten; `refresh=true` umgeht ihn. |
| `web_search` mit Auto-Erkennung vieler Anbieter | **(b)** `search_provider` = `searxng` / `brave` / `tavily` | Nur explizit eingeschaltet. Ohne Anbieter fehlt das Werkzeug, damit die Liste stabil bleibt und das Modell kein totes Werkzeug sieht. Schlüssel über `KCH_SEARCH_API_KEY`, auch `BRAVE_SEARCH_API_KEY` / `TAVILY_API_KEY` / `SEARXNG_URL` wie bei Hermes. |
| Keyless-Rescue (ddgs, MCP) | **(c)** | Braucht ein Fremdpaket, und Scraping von Suchmaschinen ist unzuverlässig. Für eine Suche ohne Schlüssel ist ein lokales SearXNG der saubere Weg. |

## Dateien, Patches, Diagnose

| Hermes | Entscheidung | kch / Begründung |
|---|---|---|
| `patch` mit Replace-Schema und 9 Fuzzy-Strategien | **(a)** teilweise | kch kennt exakt, Einrückung/Leerzeichen und neu Unicode-Angleichung (typografische Anführungszeichen, Gedankenstriche, NBSP; `UNICODE_MAP` aus `fuzzy_match.py`). Die Ähnlichkeitsstrategien (block_anchor, context_aware) sind **(c)** weggelassen: Sie treffen bei einem kleinen Modell zu leicht die falsche Stelle, und kch zeigt stattdessen die ähnlichste Stelle in der Fehlermeldung. |
| V4A-Patchformat (nur für OpenAI-Modelle beworben) | **(c)**, stattdessen unified diff | Kleine Modelle kennen das `git diff`-Format sicher. `apply_patch` arbeitet tolerant: falsche Zeilennummern sind egal, der Kontext entscheidet, alles oder nichts über mehrere Dateien. |
| Multi-Edit | **(a)** `multi_edit` | Mehrere Ersetzungen in einer Datei, atomar. |
| Stale-Write-Guard (kein Überschreiben ungelesener/geänderter Dateien) | **(a)** abgewandelt + **(b)** `write_guard = true` | Keine Sperre: `write_file` über eine ungelesene oder seit dem Lesen geänderte Datei schreibt, legt den vorherigen Inhalt als `T<n>` ab und sagt es (Diff prüfen). Siehe Abweichungen unten. |
| „Datei unverändert seit dem letzten Lesen“-Stummel | **(a)** | `read_file` mit gleichem Pfad/Offset/Limit auf unveränderten Inhalt antwortet „unverändert seit Schritt n“, solange die frühere Antwort im Kontext steht; nach Auslagerung oder Kompaktierung kommt der Inhalt wieder ganz. |
| Lint-Delta nach jedem Schreiben (nur neue Fehler melden) | **(a)** | Nach dem Schreiben prüft kch die Syntax. Ein Fehler, den es schon vorher gab, wird als solcher benannt und nicht als „ACHTUNG“ gemeldet. |
| LSP-Server (pyright, gopls, tsserver) mit Warte-Budget | **(c)** vorerst, stattdessen `diagnostics` | Dauerhafte Sprachserver kosten RAM und Startzeit und lassen sich schwer reproduzierbar testen. `diagnostics` ruft die vorhandenen CLI-Prüfer explizit auf (ruff, pyright, mypy, eslint, tsc, cargo check, go vet, shellcheck) und nimmt zuerst die aus `.venv`/`node_modules`. |
| `execute_code` (Python-Skript ruft Werkzeuge per RPC) | **(c)** | Eine zweite Ausführungsart neben `shell`. Ein kleines Modell profitiert mehr von einfachen, einzelnen Werkzeugen, und die Shell-Sandbox gilt so für alles. |
| Werkzeug-Schleifenwächter (Warnung nach 2 gleichen Fehlern) | **(a)** + **(b)** `loop_hint_after = 2` | Ein Hinweis in der Werkzeugantwort, kein harter Abbruch (keine Abbruchgrenzen ohne geschützte Ressource). |

## Prozesse, Freigaben, Undo

| Hermes | Entscheidung | kch / Begründung |
|---|---|---|
| Hintergrundprozesse (`terminal(background)`, `process_manage poll/log/wait/kill`) | **(a)** als `proc_start/proc_logs/proc_stop` | Eigene Prozessgruppe pro Prozess, Log-Datei im Laufverzeichnis, `wait_for` mit Regex oder Port. Am Laufende wird genau die eigene Gruppe beendet, nie über Namen (kein pkill). Prozesse laufen in derselben Sandbox und mit derselben Befehlsprüfung wie `shell`. |
| Prozess-Checkpoint auf Platte, Watch-Patterns, stdin-Write | **(c)** | Ein Lauf ist ein Prozess, nach seinem Ende läuft nichts weiter. Interaktive stdin-Prozesse sind für den Coding-Alltag selten. |
| Freigabemodi `manual / smart / off`, `/yolo`, `deny`- und `allowlist`-Globs | **(a)** + **(b)** `approval = ask/yes/deny`, `allow_commands`, `deny_commands` | `--yes` entspricht yolo. `deny_commands` gilt auch mit `yes`. In der Rückfrage gibt es „a = immer für diesen Befehl“ (Grund + getroffene Befehlswörter, also nicht Push mit Commit). |
| Smart-Approval mit Hilfsmodell als Wächter | **(c)** | Kein Hilfsmodell, und auf einer einzigen GPU gibt es nur einen Request gleichzeitig. |
| Checkpoints in einem Schatten-Git (`GIT_DIR`/`GIT_WORK_TREE`/`GIT_INDEX_FILE`), `/rollback` | **(a)** abgewandelt | Vor jedem Auftrag (run, chat, resume) entsteht ein Schnappschuss im Schatten-Git unter `~/.local/state/kch/checkpoints`, dazu ein Journal je Auftrag: Dateiwerkzeuge tragen ihren angewandten Plan ein (Bytes, Modus, auch außerhalb des Repos und in ignorierten Dateien), Shell/Tests/Prozesse den beobachteten Unterschied. `/undo` bzw. `kch undo [lauf]` nimmt das Journal hunkweise zurück (Modus inklusive), menschliche Änderungen bleiben; nicht Erfasstes und Schreibfehler werden benannt, der Eintrag bleibt dann stehen. Index, Refs und Stash des Projekts bleiben unberührt. |

## Sitzung, Gedächtnis, Vorgaben

| Hermes | Entscheidung | kch / Begründung |
|---|---|---|
| Sitzungen in SQLite mit Volltextsuche, `--resume`/`--continue` | **(a)** schlank | `kch chat` (REPL mit `/undo /diff /notes /status /report`), `kch resume <lauf|last>` und `/resume` in der TUI (Picker der letzten Sitzungen). Die Sitzung liegt als `session.json` im Laufverzeichnis, keine Datenbank. |
| Interaktive CLI auf prompt_toolkit (`hermes_cli/cli_tui_mixin.py`, `cli_tui_runtime_mixin.py`): mehrzeilige Eingabe (Enter sendet, Strg-J/Alt-Enter Zeile), Verlauf, Slash-Autocomplete (`commands_completion.py`), Overlays als umrandete Panels über der Eingabe (Freigabe, Modell-Picker, Bestätigung) mit ↑/↓, 1–9, Enter, Esc, Strg-C-Reihenfolge (Overlay → Entwurf → laufenden Schritt unterbrechen → zweimal: beenden) | **(a)** als Extra `[tui]`, jetzt angeglichen | `kch` ohne Argumente im Terminal. Gleiche Bibliothek wie Hermes; portiert (MIT-Hinweis in `kch/tui/panels.py`, `commands.py`, `app.py`): `_Panel`, Panelbreite/-umbruch, Viewport des Pickers, Approval-Layout (Befehl und Auswahl immer sichtbar, Beschreibung wird zuerst gekürzt), Completer-Logik. Abweichung: Vollbild mit eigenem Gesprächsbereich (Hermes schreibt in den Terminal-Scrollback), weil Kopfzeile, Diff-/Bericht-Ansichten und eingeklappte Denk-Blöcke einen festen Bereich brauchen. Die Ink-TUI `ui-tui` (Node) ist **(c)**: kein Node-Zwang. |
| `hermes model` / Modell-Picker (`auth_model_picker.py`, `cli_model_switch_mixin.py`) | **(a)** schlank | `kch model [list|check|use|start]` und `/model`: Profile `[models.<name>]` statt Provider-Katalog und OAuth; dazu Health über `/v1/models`, Server-Kontext und geladener Checkpoint (ehrlich bei Aliasen auf einem Port). Ein Wechsel startet eine neue Sitzung (Hermes tauscht den Agenten in der Sitzung) – Prinzip: kein Vermischen von Verlauf und Reasoning zweier Modelle. |
| Projektkontext: genau ein Typ (`.hermes.md` → `AGENTS.md` → `CLAUDE.md` → `.cursorrules`), Obergrenze 6 % des Fensters, Kürzung 70/20 mit Zeiger | **(a)** | Reihenfolge `.kch.md` → `AGENTS.md` → `CLAUDE.md` → `.cursorrules`. Dazu `~/.config/kch/instructions.md` als persönliche Vorgaben (statt SOUL.md). Beides steht einmal im Systemprompt, der Prefix-Cache bleibt stabil. |
| Unterverzeichnis-`AGENTS.md` in Werkzeugantworten statt im Systemprompt | **(a)** | Beim ersten Zugriff auf ein Verzeichnis hängt dessen `AGENTS.md`/`CLAUDE.md` einmal an die Werkzeugantwort. |
| `memory`-Werkzeug (MEMORY.md/USER.md, eingefrorener Schnappschuss) | **(c)**, ersetzt durch Notizblock + `instructions.md` | Arbeitsstand führt das Modell im Notizblock. Dauerhafte Vorlieben schreibt der Mensch in `instructions.md`. Ein selbstschreibendes Langzeitgedächtnis wäre bei einem kleinen Modell eine Fehlerquelle über Sitzungen hinweg. |
| Skills (`skills_list`, `skill_view`, `skill_manage`) | **(c)** | Kostet zusätzliche Werkzeuge und Prompt-Index, und gute Projektvorgaben erreichen dasselbe. Für wiederkehrende Abläufe genügen `AGENTS.md` bzw. `@auftrag.md`. |
| Subagenten (`delegate_task`) | **(c)** | Eine GPU, ein Request gleichzeitig: Subagenten würden nur seriell laufen und Kontext doppelt aufbauen. |

## Kontext, Caching, Modellanbindung

| Hermes | Entscheidung | kch / Begründung |
|---|---|---|
| Kompaktierung per Hilfsmodell-Zusammenfassung bei ~0,75 des Fensters, Lean-Tail | **(c)** für die Zusammenfassung; die Schwelle ist gleich | kch kompaktiert ohne Hilfsmodell. Das Modell schreibt seinen Notizblock selbst fort (Notes-Turn), dazu kommen Keep-Recent-Tail und Auslagerung. Die Schwelle 113.572/150.000 ≈ 0,76 entspricht der von Hermes. |
| Satz „Werkzeuge bleiben voll aktiv“ in der Grenzmeldung (nach beobachteten Erzähl-Turns ohne Werkzeug) | **(a)** | Steht in der Grenzmeldung nach der Kompaktierung. |
| Alte Werkzeugausgaben im kompaktierten Bereich leeren | **(a)**, besser | kch speichert sie (`[ausgelagert: T12 … read_output(...)]`), nichts geht verloren. |
| Tool-Result-Storage (`<persisted-output>`, Vorschau, Budget pro Ergebnis/Turn) | **(a)**, war schon da | `inline_result_chars` und das Turn-Budget sind aus dem Fenster abgeleitet. |
| Reasoning-Replay deterministisch auf dem Schlüssel, den die Route liest (`reasoning_content` bzw. `reasoning`) | **(b)** `reasoning_field = auto | reasoning_content | reasoning | both` | Standard `auto`: kch liest beide Felder und sendet das Reasoning in dem Feld zurück, in dem der Server es geliefert hat. Fest einstellbar für Sonderfälle. |
| Streaming mit Notausgang `streaming: false` bei qwen3_xml-Tool-Call-Lecks | **(a)** in der TUI, **(b)** `stream = auto | on | off` | Die TUI streamt Reasoning, Text und Werkzeugaufrufe live (SSE, `stream_options.include_usage` für die gemessene Kontextauslastung); headless bleibt es aus. Die Deltas setzt kch zu genau der Antwort zusammen, die der Server ohne Streaming liefern würde, und parst sie mit demselben Code: gleiche Requests, gleiches Replay (Test `test_streamed_session_is_byte_identical_to_non_streamed`). Notausgang wie bei Hermes: `stream = "off"`. |
| `auxiliary.*` mit `enable_thinking=false` für Nebenaufgaben | **(c)** | kch hat keine Nebenaufgaben, die ein Modell brauchen. |
| Prompt-Caching (`cache_ttl`, Anthropic) | **(c)** | vLLM nutzt automatisch den Prefix-Cache. kch hält dafür Systemprompt und Werkzeugliste über den ganzen Lauf byte-gleich. |
| MCP-Client (`tools/mcp_tool*.py` auf dem offiziellen SDK) | **(a)** | Gleiches SDK; übernommen sind Schema-Normalisierung, Namen `mcp__server__tool` (64 Zeichen), include/exclude mit Globs, Prüfung der Beschreibungen, sichere Umgebung für stdio, `${VAR}`, eine Hintergrund-Schleife mit einer Task je Server. Weggelassen: OAuth, Sampling/Elicitation, Ressourcen-/Prompt-Hilfswerkzeuge, Neuverbinden und `list_changed` während des Laufs. Dazu ToolHive (`thv`) und `kch mcp`. Siehe [`mcp.md`](mcp.md) |
| Gateway, Cron, Kanban, TTS/Bild | **(c)** | Nicht Teil eines Coding-Agenten für den privaten Alltag. |

## Abweichungen von Hermes

Maßstab: kch verhält sich wie das unveränderte Hermes – ein autonomer Coding-Agent – und weicht nur
dort ab, wo ein Prinzip für kleine Modelle es begründet. Was ohne solche Begründung abwich, ist angeglichen.

| kch weicht von Hermes ab bei … | weil (Prinzip) |
|---|---|
| Kompaktierung: das Modell schreibt seinen Notizblock selbst fort (Notes-Turn mit Systemfakten), Keep-Recent-Tail, keine Zusammenfassung durch ein Hilfsmodell | das Modell führt seinen Stand selbst; keine externen Zusammenfassungen; eine GPU, ein Request |
| Werkzeugergebnisse werden gespeichert und mit Vorschau/Paging gezeigt (`T<n>`, `read_output`), auch bei Auslagerung | nichts abschneiden, was das Modell noch braucht (Tool-Result-Storage) |
| Budgets (Schwelle, Antwort, Tail, Turn-Budget) aus dem gemessenen Fenster abgeleitet | Token-Budgets aus dem echten Fenster |
| Werkzeugliste und Systemprompt über den ganzen Lauf bytegleich, kein dynamisches Toolset | Prefix-Cache |
| feste Endkontrolle (K1, K3–K5, K8; Hinweise K10, K11 nur bei Auftragsbezug; K0 headless ohne `finish`) als Antwort auf `finish`, genau eine Korrektur je Auftrag für `finish` und Klartext-Abschluss | deterministisch prüfen, nie Schleifen |
| `finish` mit `blockers` (Auftrag offen) und `hints` (Abschluss nicht gehindert) | Blocker vs. Hinweise |
| Undo hunk-weise über Schatten-Git-Checkpoints, menschliche Änderungen bleiben | hunk-weises Undo mit Checkpoints |
| Erlaubnisse nur aus Text des Menschen, `--allow` oder Konfiguration, nie aus Repo-Dateien/Werkzeugausgaben (`Shell.check`, Gate; abgelehnte Aktionen im Bericht) | Erlaubnisse nur vom Menschen |
| abgeschnittene/kaputte Werkzeugaufrufe werden nie ausgeführt, Argumente repariert, Reasoning-Replay im Feld des Servers | Robustheit gegen Eigenheiten lokaler Modelle |
| `write_file` über eine ungelesene/geänderte Datei: wird geschrieben, alter Inhalt gespeichert, Hinweis (Hermes lehnt ab) | gespeichert statt verworfen; weniger Reibung als Hermes, nichts geht verloren |
| Löschen im Repository und unter `/tmp` Selbstangelegtes fragt nicht (Hermes fragt bei jedem `rm -r`) | Grundsatz „Sicherheit darf normale Arbeit nicht behindern“; jeder Auftrag hat eine Undo-Schattenkopie. Weniger Fragen als Hermes, keine zusätzliche Reibung |
| Shell ohne festes Zeitlimit (Hermes: 180 s Standard, Vordergrund höchstens 600 s); optional `timeout_s` je Aufruf bzw. `shell_timeout_s`, Fortschrittsmeldung, Strg-C beendet nur den Befehl | ein Coding-Agent muss lange Builds und Tests laufen lassen; keine Grenzen ohne geschützte Ressource: Hänger an der Ursache verhindern (kein stdin, kein Terminal, nicht-interaktive Umgebung) statt Arbeit abzubrechen |
| `a = immer` gilt für die Sitzung, nicht dauerhaft auf Platte; Dauerfreigaben über `allow_commands`/`grants` | Erlaubnisse nur vom Menschen, sichtbar in seiner Konfiguration |
| kein Smart-Approval mit Hilfsmodell | eine GPU, ein Request gleichzeitig |
| MCP-Werkzeuge werden einmal beim Start geladen; kein Nachladen bei `list_changed`, kein Neuverbinden während des Laufs (ein ausgefallener Server antwortet mit Fehler) | stabile Werkzeugliste / Prefix-Cache |
| MCP-Server nur aus der Konfiguration des Menschen; ein Repository darf sie nur einschränken | Erlaubnisse nur vom Menschen |

**An Hermes angeglichen:**

- Ein „nein“ wird nicht mehr gespeichert (vorher: „bereits abgelehnt“ für dasselbe Löschziel im Auftrag). Wie bei
  Hermes sagt die Ablehnung dem Modell, den Befehl nicht zu wiederholen, nicht umzuformulieren und dasselbe nicht auf
  anderem Weg zu versuchen; versucht es ihn trotzdem, fragt kch erneut.
- Freigaben gelten für das Löschziel in jeder Schreibweise (Anführungszeichen, `${X}`/`$X`, `//`, `./` am Anfang,
  normalisierte Pfade), so wie Hermes Befehle vor dem Abgleich normalisiert. Verschiedene Ziele werden nie
  zusammengelegt (`${X}_alt`/`$X_alt`, `./$X`/`$X`, `/` am Ende); für Lösch-Globs merkt sich `a` nichts.
- Das feste 900-s-Zeitlimit der Shell ist entfallen (siehe Tabelle).

**Angeglichen (TUI und Modellwahl):** `kch` startet wie `hermes` ohne Unterbefehl in die interaktive
Oberfläche (prompt_toolkit wie Hermes' CLI, Extra `[tui]`), mit Streaming, Slash-Autocomplete, Freigabe-Overlay und
Modell-Picker. Geblieben sind nur die begründeten Abweichungen: Modellwechsel = neue Sitzung; Freigaben mit demselben
j/a/N-Modell wie im Terminal; Startbefehle lokaler Dienste nur nach Bestätigung; ehrliche Checkpoint-Anzeige.

## Abweichungen und Angleichungen in 0.4.4

| kch weicht von Hermes ab bei … | weil (Prinzip) |
|---|---|
| Kein festes Schrittbudget (wie Hermes: `max_iterations` unbegrenzt), aber ein **beobachteter Stillstand** hält den Auftrag sichtbar an: `stall_steps` (Standard 30) Modellschritte hintereinander ohne neues Ergebnis (gleiche Aufrufe mit gleichen Antworten oder Fehlern). Antworten, die wiederholt am Antwortlimit abbrechen (`length_stop` 3, `cut_call_stop` 5), ebenso. Alles konfigurierbar, 0 = aus; `max_steps`/`correction_steps` bleiben als Budget des Menschen (Standard 0 = keins) | keine dummen Grenzen; eine Grenze schützt eine Ressource (hier GPU-Zeit gegen Endlosschleifen) und scheitert sichtbar mit Fortsetzungsweg (`kch resume`) |
| `kch run` (headless): eine Antwort ohne `finish` bekommt dieselbe Endkontrolle wie `finish` (eine Korrektur je Auftrag); ohne jede Änderung bleibt eine bloße Behauptung offen (K0). Leere/unlesbare Antworten nach zwei Hinweisen beenden den Auftrag als abgebrochen statt als Erfolg. Interaktiv bleibt Klartext ein normales Ende oder eine Frage (wie Hermes) | kein grüner Scheinabschluss, wenn niemand liest |
| Testnachweis: grün nur mit lesbarer grüner Zusammenfassung; exit 0 ohne Zusammenfassung heißt „Ergebnis unbelegt“ (Hinweis, kein Blocker). Ein Lauf, während dessen bestehende Dateien geändert wurden, belegt nur den Stand davor. Nachweise gelten je Auftrag | ehrliche Fakten statt Exitcode-Glauben |
| Diagnose-Prüfer, `ctags` und Hintergrundprozesse laufen über dieselbe Rechteentscheidung wie die sichtbare Shell (Regeln, Plan-Modus); ein verweigerter Prüfer erscheint als übersprungener Schritt | Erlaubnisse nur vom Menschen, ein Rechtepfad |
| `sandbox = "bwrap"` und `sandbox_network = false` scheitern beim Start sichtbar, wenn die Isolation hier technisch fehlt (vorher stiller Lauf ohne) | ausdrücklich verlangte Grenzen gelten oder scheitern sichtbar |
| Browser (Playwright) läuft auf einem eigenen, langlebigen Thread der Sitzung | Playwright-Threadvertrag über mehrere TUI-Aufträge |

**In 0.4.4 an Hermes angeglichen bzw. Reibung entfernt:** keine Pflicht-Startnotiz und kein „immer ein Werkzeug“ im
Systemprompt (Notizblock bei längerer Arbeit; reine Auskunft ohne Ritual); Prüfen „passend zum Auftrag“ statt „run_tests
bis grün“ (bei schon vorher roter Suite genügt der gezielte grüne Nachweis, eine grüne Teilauswahl ist sonst nur ein
Hinweis); K11 und die feste Breite 390×844 nur, wenn der Auftrag eine schmale/mobile Ansicht verlangt; Werkzeugbeschreibungen
empfehlen statt verbieten (Shell bleibt für Bytes, Zeilenlängen, Massenoperationen); `edit_file` mit
`old_string == new_string` ist ein Erfolg ohne Schreiben; Zahlen werden nie still gerundet (2.5 → Fehler mit Hinweis).
Ein Repository (`.kch.toml`) darf Denkstufe und Request-Körper (`reasoning_effort*`, `extra_body`) nicht setzen; die
Denkstufe bleibt die des Menschen, ein geerbtes `enable_thinking=false` neben `xhigh` wird nicht gesendet, und
die Stufe geht unverändert zum Server (seit 0.5 ohne `high → xhigh` für Qwen-Modelle; eine Abbildung nur über
`reasoning_effort_map` im Profil).
