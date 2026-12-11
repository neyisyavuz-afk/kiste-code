# MCP-Server und ToolHive in kch

kch kann Werkzeuge von MCP-Servern nutzen, so wie Hermes-Agent: stdio-Server (ein lokales Programm),
streamable HTTP und SSE, dazu Server, die ToolHive (`thv`) in Containern betreibt. Grundlage ist das offizielle
MCP-Python-SDK, dasselbe wie bei Hermes:

```bash
pip install -e '.[mcp]'      # mcp>=2.3 (wie Hermes), PyYAML nur für mcp_hermes
```

## Grundregeln

- **Einmal beim Start geladen.** Die MCP-Werkzeuge gehören zur festen Werkzeugliste des Laufs; sie ändert sich
  während des Laufs nicht (Prefix-Cache). Name im Modell: `mcp__<server>__<werkzeug>`.
- **Jedes Schema kostet Kontext in jedem Request.** `kch config` und `kch mcp test` zeigen je Werkzeug die
  Schema-Größe in Zeichen und Tokens (≈ 3 Zeichen/Token) und die Summe. Mit `tools.include` nur das freigeben,
  was der Agent wirklich braucht.
- **Große Ergebnisse** gehen wie jede Werkzeugausgabe in den gespeicherten Bereich (`T<n>`) und erscheinen als
  Vorschau mit `read_output`-Verweis.
- **Ein Server, der nicht startet, wird übersprungen**: Hinweis im Terminal, im Trace (`mcp_notes` der Ereignisse
  `start` bzw. `resume`) und im Bericht; der Lauf geht ohne ihn weiter. Auch ein fehlerhafter Eintrag aus Hermes'
  Datei wird nur übersprungen; kchs eigene Einträge werden beim Laden geprüft (Namen, Schlüssel, Werttypen).
- **Nur der Mensch konfiguriert Server.** `~/.config/kch/config.toml` (oder `--config`) legt sie an. Eine
  `.kch.toml` im Repository darf nur einschränken: `enabled = false`, `tools.include` (ein Werkzeug muss dann
  beiden Listen genügen, Globs auf beiden Seiten) und `tools.exclude` (ergänzt). Die Einschränkung gilt zuletzt, für
  jede Quelle (eigene Dateien, `--config`, `KCH_MCP_SERVERS`, Hermes). Einen Server hinzufügen oder
  `command`/`url` ändern kann ein Repository nicht.
- **Geheimnisse:** stdio-Server bekommen nur eine kleine Grundumgebung (`PATH`, `HOME`, `USER`, `LANG`, `LC_ALL`,
  `TERM`, `SHELL`, `TMPDIR`, `XDG_*`) plus ihr eigenes `env`; `KCH_API_KEY` u. ä. nie. `${VAR}` in allen Werten
  (`command`, `args`, `env`, `headers`, `url`, `cwd` …) wird aus der eigenen Umgebung des Menschen eingesetzt (Token nie
  in die Datei schreiben). Im Trace und in `kch config` stehen `env`/`headers` nur als `***`; `kch mcp list` zeigt
  die Einträge wie geschrieben, ohne eingesetzte Werte.
- **Isolation:** MCP-Server laufen nicht in kchs bwrap-Sandbox. Für Isolation ToolHive nehmen (Container,
  Netzwerk- und Dateirechte per Profil).

## Konfiguration

```toml
[kch.mcp_servers.github]               # stdio, Token aus der eigenen Umgebung
command = "github-mcp-server"
args = ["stdio", "--read-only"]
env = { GITHUB_PERSONAL_ACCESS_TOKEN = "${GITHUB_PERSONAL_ACCESS_TOKEN}" }
tools = { include = ["get_issue", "list_issues", "get_pull_request*", "search_code"] }

[kch.mcp_servers.docs]                 # streamable HTTP
url = "http://127.0.0.1:8080/mcp"
headers = { Authorization = "Bearer ${DOCS_TOKEN}" }

[kch.mcp_servers.zeit]                 # von ToolHive betrieben: URL wird bei jedem Start aus `thv list` geholt
thv = "zeit"
thv_start = "time"                     # läuft er nicht: thv start zeit bzw. thv run --name zeit time
```

Schlüssel je Server: `command`, `args`, `env`, `cwd`, `url`, `headers`, `transport` (`stdio` / `http` / `sse`;
sonst aus `command`/`url` erkannt, `…/sse` = SSE), `tools.include`/`tools.exclude` (Namen oder Globs),
`timeout` (Sekunden je Aufruf, Standard 300 wie Hermes, `0` = kein Limit), `connect_timeout` (Standard 60),
`enabled`, `thv`, `thv_start`, `cwd` (stdio; Standard: das Repository des Laufs). Servernamen: Buchstaben, Ziffern,
`_`, `-`. Remote-Streams haben kein eigenes Lese-Limit (ein stiller SSE-Stream bleibt verbunden); Fehlerausgaben der
Server und des SDK landen in `mcp-stderr.log` im Laufverzeichnis.

`mcp_hermes = true` übernimmt zusätzlich die `mcp_servers` aus Hermes' `~/.hermes/config.yaml` (nur gelesen,
nur dieser Abschnitt; gleichnamige kch-Einträge gewinnen).

## Befehle

GitHub: `kch mcp add-github` trägt den offiziellen [`github-mcp-server`](https://github.com/github/github-mcp-server)
ein – `--via binary` (im PATH), `docker` (`ghcr.io/github/github-mcp-server`), `thv` (ToolHive-Workload `github`) oder
`http` (entfernter Server `https://api.githubcopilot.com/mcp/`), Standard: das erste verfügbare. Immer nur lesend
(`--read-only`, `GITHUB_READ_ONLY=1` bzw. Header `X-MCP-Readonly`), außer mit `--write`, und mit kleiner `include`-Liste
(Issues, PRs, Code-Suche, Workflow-Läufe/Logs). Für die tägliche Arbeit reicht meist kchs eingebautes Werkzeug `github`
über `gh` (README, Abschnitt *GitHub*), das kein Schema eines fremden Servers in jeden Request bringt.

```bash
kch mcp list                                  # konfigurierte Server + laufende ToolHive-Server
kch mcp add-from-thv <workload> [--name n] [--include a,b]   # Eintrag in ~/.config/kch/config.toml
kch mcp test [server] [--call werkzeug --args '{"x": 1}']   # starten, Werkzeuge + Schema-Größen, Probeaufruf
                                              # (--call nur für freigegebene Werkzeuge eines Servers)
kch config                                    # zeigt _mcp mit Schema-Größen (--no-mcp: nicht starten;
                                              # startet nie einen ToolHive-Container)
```

## ToolHive

**ToolHive braucht Docker oder Podman.** `thv` betreibt jeden Server in einem Container; ohne Container-Laufzeit
bricht es mit „no container runtime available“ ab, und `kch mcp add-from-thv` findet keinen Server. Vorher
Docker oder Podman installieren (Podman rootless braucht `newuidmap`/`newgidmap` aus `uidmap`) und mit
`docker info` bzw. `podman info` prüfen. Ohne Container-Laufzeit funktionieren stdio-Server wie
`uvx mcp-server-time` weiter, nur ohne Container-Isolation.

```bash
thv run --name zeit time            # Server aus der Registry starten (Container)
thv list                            # läuft er? URL?
kch mcp add-from-thv zeit           # in kch eintragen
kch mcp test zeit --call get_current_time --args '{"timezone": "Europe/Berlin"}'
```

kch ruft dabei nur `thv list --format json` (für `add-from-thv` mit `--all`) und mit `thv_start` beim Laufstart
`thv start`/`thv run` auf; Isolation,
Netzwerk- und Dateirechte bleiben bei ToolHive.

## Empfohlene Server für einen 27B-Coding-Agenten

Nur, was dem Modell klar hilft und kchs eingebaute Werkzeuge nicht schon kann. Jede Zeile nennt, ob es hier
geprüft wurde.

| Server | Wozu | Lokal/offline | Hinweise | Stand hier |
|---|---|---|---|---|
| Sprachserver-Brücke: [`mcp-language-server`](https://github.com/isaacphi/mcp-language-server) (gopls, pyright, typescript-language-server) oder [Serena](https://github.com/oraios/serena) | Definition, Referenzen, Umbenennen über den Sprachserver – genauer als Textsuche in großen Repos | ja | Serena hat viele Werkzeuge: mit `include` auf `find_symbol`, `find_referencing_symbols`, `get_symbols_overview` beschränken | ungeprüft |
| SQLite: `mcp-server-sqlite` (`uvx mcp-server-sqlite --db-path …`, ToolHive `sqlite`) | Schema und Daten einer Projekt-Datenbank ansehen | ja | nur `read_query`, `list_tables`, `describe_table` freigeben; schreibende Werkzeuge weglassen | ungeprüft |
| GitHub: [`github-mcp-server`](https://github.com/github/github-mcp-server) (ToolHive `github`) | Issues und PRs lesen, Code suchen | nein (GitHub-API) | Token nur aus der eigenen Umgebung (`${GITHUB_PERSONAL_ACCESS_TOKEN}`), `--read-only`; mit `include` klein halten, das volle Schema ist groß | ungeprüft |
| Doku-Suche: Context7 (ToolHive `context7`) | aktuelle Bibliotheks-Doku nach Version | nein | sendet Anfragen an den Context7-Dienst; nur mit eigenem Schlüssel und wenn `web_fetch` nicht reicht | ungeprüft |
| `time` (ToolHive) | Zeitzonen – nur als Funktionsprobe für ToolHive | ja (Container) | – | **geprüft**: `thv run`, `kch mcp test`, Aufruf `get_current_time` |

Nicht empfohlen, weil kch es eingebaut hat: `git` (git_status/diff/log/show/blame, shell), `fetch` (`web_fetch`),
`filesystem` (Dateiwerkzeuge mit Repo-Grenze), Browser-Server (`browser_*`), „sequential thinking“ (das Modell denkt
selbst), Gedächtnis-Server (Notizblock). Nichts davon ist in kch gebündelt; jeder Server wird nur aktiv, wenn
der Mensch ihn einträgt.

## Tests

`tests/test_mcp.py` mit `tests/fake_mcp.py` (SDK-Server): stdio und streamable HTTP, Werkzeugliste, Aufruf,
Fehler als korrigierbare Antwort, großes Ergebnis gespeichert, Server, der nicht startet, Allowlist,
Projektdatei schränkt nur ein, keine kch-Schlüssel in der Server-Umgebung, ToolHive über ein falsches `thv`
im PATH und – wenn `thv` installiert ist und ein Server läuft – gegen einen echten ToolHive-Server
(sonst sauber übersprungen; `KCH_TEST_THV=<name>` wählt ihn).
