# MCP servers and ToolHive in kcode

kcode can use tools from MCP servers, just like Hermes-Agent: stdio servers (a local program),
streamable HTTP and SSE, plus servers that ToolHive (`thv`) runs in containers. The basis is the official MCP Python SDK,
the same as with Hermes:

```bash
pip install -e '.[mcp]'      # in a clone; mcp>=2.3 (as Hermes), PyYAML only for mcp_hermes
pipx install --force 'kiste-code[tui,browser,mcp] @ git+https://github.com/neyisyavuz-afk/kiste-code'   # installed with pipx
```

## Basic rules

- **Loaded once at start.** The MCP tools belong to the fixed tool list of the run; it does not change
  during the run (prefix cache). Name as seen by the model: `mcp__<server>__<tool>`.
- **Every schema costs context in every request.** `kcode config` and `kcode mcp test` show the schema size per tool in characters and tokens (≈ 3 characters/token) and the total. Use `tools.include` to release only what the agent really needs.
- **Large results** go, like any tool output, into the stored area (`T<n>`) and appear as a preview with a `read_output` reference.
- **A server that does not start is skipped**: notice in the terminal, in the trace (`mcp_notes` of the events `start` or `resume`) and in the report; the run continues without it. A faulty entry from Hermes' file is also just skipped; kcode's own entries are checked on load (names, keys, value types).
- **Only the human configures servers.** `~/.config/kcode/config.toml` (or `--config`) defines them. A
  `.kcode.toml` in the repository may only restrict: `enabled = false`, `tools.include` (a tool must then satisfy
  both lists, globs on both sides) and `tools.exclude` (added to). The restriction applies last, for
  every source (own files, `--config`, `KCODE_MCP_SERVERS`, Hermes). A repository cannot add a server or
  change `command`/`url`.
- **Secrets:** stdio servers only get a small base environment (`PATH`, `HOME`, `USER`, `LANG`, `LC_ALL`,
  `TERM`, `SHELL`, `TMPDIR`, `XDG_*`) plus their own `env`; `KCODE_API_KEY` and the like never. `${VAR}` in all values
  (`command`, `args`, `env`, `headers`, `url`, `cwd` …) is filled in from the human's own environment (never write a token into the file). In the trace and in `kcode config`, `env`/`headers` appear only as `***`; `kcode mcp list` shows
  the entries as written, without the filled-in values.
  Commands see your environment, so also such a variable. If you do not want that, use a variable of its own for the
  server and list its name in your configuration: `sandbox_hide_env = ["GITHUB_MCP_TOKEN"]` (names, also with `*`; a
  project may only add to the list). The server still gets the value.
- **Isolation:** MCP servers do not run in kcode's bwrap sandbox and keep their own network, also with
  `sandbox_network = false`. For isolation use ToolHive (containers, network and file rights per profile).
- **Programs from the project:** a stdio server starts in the repository. `npx`, `python -m` and the like prefer what lies
  there, so for a server that does not belong to the project give an absolute `command` or set `cwd` to another folder.

## Configuration

```toml
[kcode.mcp_servers.github]               # stdio, token from your own environment
command = "github-mcp-server"
args = ["stdio", "--read-only"]
env = { GITHUB_PERSONAL_ACCESS_TOKEN = "${GITHUB_PERSONAL_ACCESS_TOKEN}" }
tools = { include = ["get_issue", "list_issues", "get_pull_request*", "search_code"] }

[kcode.mcp_servers.docs]                 # streamable HTTP
url = "http://127.0.0.1:8080/mcp"
headers = { Authorization = "Bearer ${DOCS_TOKEN}" }

[kcode.mcp_servers.time]                 # run by ToolHive: URL is fetched from `thv list` at every start
thv = "time"
thv_start = "time"                     # if it is not running: thv start time or thv run --name time time
```

Keys per server: `command`, `args`, `env`, `cwd`, `url`, `headers`, `transport` (`stdio` / `http` / `sse`;
otherwise detected from `command`/`url`, `…/sse` = SSE), `tools.include`/`tools.exclude` (names or globs),
`timeout` (seconds per call, default 300 as in Hermes, `0` = no limit), `connect_timeout` (default 60),
`enabled`, `thv`, `thv_start`, `cwd` (stdio; default: the repository of the run). Server names: letters, digits,
`_`, `-`. Remote streams have no read limit of their own (a silent SSE stream stays connected); error output
of the servers and of the SDK ends up in `mcp-stderr.log` in the run directory.

`mcp_hermes = true` additionally takes over the `mcp_servers` from Hermes' `~/.hermes/config.yaml` (read only,
only this section; kcode entries with the same name win).

## Commands

GitHub: `kcode mcp add-github` adds the official [`github-mcp-server`](https://github.com/github/github-mcp-server)
– `--via binary` (in the PATH), `docker` (`ghcr.io/github/github-mcp-server`), `thv` (ToolHive workload `github`) or
`http` (remote server `https://api.githubcopilot.com/mcp/`); default: the first one available. Always read-only
(`--read-only`, `GITHUB_READ_ONLY=1` or the header `X-MCP-Readonly`), except with `--write`, and with a small `include`
list (issues, PRs, code search, workflow runs/logs). For daily work kcode's built-in `github` tool is usually enough (it uses `gh`, once you are logged in with `gh auth login`); it does not put the schema of a foreign server into every request.

```bash
kcode mcp list                                  # configured servers + running ToolHive servers
kcode mcp add-from-thv <workload> [--name n] [--include a,b]   # entry in ~/.config/kcode/config.toml
kcode mcp test [server] [--call tool --args '{"x": 1}']   # start, tools + schema sizes, test call
                                              # (--call only for approved tools of a server)
kcode config                                    # shows _mcp with schema sizes (--no-mcp: do not start;
                                              # never starts a ToolHive container)
```

## ToolHive

**ToolHive needs Docker or Podman.** `thv` runs every server in a container; without a container runtime it
aborts with "no container runtime available", and `kcode mcp add-from-thv` finds no server. Install Docker or Podman
beforehand (rootless Podman needs `newuidmap`/`newgidmap` from `uidmap`) and check with
`docker info` or `podman info`. Without a container runtime, stdio servers such as
`uvx mcp-server-time` keep working, only without container isolation.

```bash
thv run --name time time            # start a server from the registry (container)
thv list                            # is it running? URL?
kcode mcp add-from-thv time           # register it in kcode
kcode mcp test time --call get_current_time --args '{"timezone": "Europe/Berlin"}'
```

For this kcode only calls `thv list --format json` (for `add-from-thv` with `--all`) and, with `thv_start`, at run start
`thv start`/`thv run`; isolation,
network and file rights remain with ToolHive.

## Recommended servers for a 27B coding agent

Only what clearly helps the model and what kcode's built-in tools cannot already do. Each row states whether it
was tested here.

| Server | Purpose | Local/offline | Notes | Status here |
|---|---|---|---|---|
| Language server bridge: [`mcp-language-server`](https://github.com/isaacphi/mcp-language-server) (gopls, pyright, typescript-language-server) or [Serena](https://github.com/oraios/serena) | definition, references, renaming via the language server – more precise than text search in large repos | yes | Serena has many tools: restrict with `include` to `find_symbol`, `find_referencing_symbols`, `get_symbols_overview` | untested |
| SQLite: `mcp-server-sqlite` (`uvx mcp-server-sqlite --db-path …`, ToolHive `sqlite`) | view schema and data of a project database | yes | release only `read_query`, `list_tables`, `describe_table`; leave out write tools | untested |
| GitHub: [`github-mcp-server`](https://github.com/github/github-mcp-server) (ToolHive `github`) | read issues and PRs, search code | no (GitHub API) | token only from your own environment (`${GITHUB_PERSONAL_ACCESS_TOKEN}`), `--read-only`; keep it small with `include`, the full schema is large | untested |
| Docs search: Context7 (ToolHive `context7`) | current library docs by version | no | sends requests to the Context7 service; only with your own key and if `web_fetch` is not enough | untested |
| `time` (ToolHive) | time zones – only as a functional test of ToolHive | yes (container) | – | **tested**: `thv run`, `kcode mcp test`, call `get_current_time` |

Not recommended, because kcode already has it built in: `git` (git_status/diff/log/show/blame, shell), `fetch` (`web_fetch`),
`filesystem` (file tools with a repo boundary), browser servers (`browser_*`), "sequential thinking" (the model thinks
itself), memory servers (notepad). None of this is bundled in kcode; each server only becomes active when
the human adds it.

## Tests

`tests/test_mcp.py` with `tests/fake_mcp.py` (SDK server): stdio and streamable HTTP, tool list, call,
errors as correctable responses, large result stored, a server that does not start, allowlist,
project file restricts only, no kcode keys in the server environment, ToolHive via a wrong `thv`
in the PATH and – if `thv` is installed and a server is running – against a real ToolHive server
(otherwise cleanly skipped; `KCODE_TEST_THV=<name>` selects it).
