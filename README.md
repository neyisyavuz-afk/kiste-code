# Kiste Code (`kcode`)

A coding agent for the terminal, made for **small models running locally**: roughly 20–40B dense models, or MoE
models with few active parameters, behind any OpenAI-compatible server (vLLM, llama.cpp, SGLang, Strata, …), with a
limited context window and one request at a time.

`kcode` is a fork of [Hermes-Agent](https://github.com/NousResearch/hermes-agent) by Nous Research (MIT), cut down
to the coding core. It takes over what small models are bad at – keeping the context lean, remembering where they are,
not drowning in tool output – and leaves the decisions to the model. It works in any project folder, with or without git.

> Formerly **kch** (KIste Coding Harness). Old config files, `.kch.toml`, `[kch]` tables and `KCH_*` variables
> still work; the `kch` command stays as an alias for now.

## Quickstart

You need Linux, Python ≥ 3.11, `git`, and a running model server with tool calling. Recommended: `rg` (ripgrep), `bwrap`
(bubblewrap, the shell sandbox) and Chrome or Chromium for the browser tools. Server options, `uv`, a development
install and what to do when something is missing: [`docs/installation.md`](docs/installation.md).

```bash
# 1. Install (update later: pipx reinstall kiste-code)
pipx install 'kiste-code[tui,browser] @ git+https://github.com/neyisyavuz-afk/kiste-code'

# 2. Name your model server
mkdir -p ~/.config/kcode && cat > ~/.config/kcode/config.toml <<'EOF'
[kcode]
default_model = "local"                  # the profile used when you name none

[models.local]
base_url = "http://127.0.0.1:8080/v1"    # your server's address, with /v1
model = "my-model"                       # the id the server lists; not sure: kcode model check names it
context_window = 32768                   # tokens the server really serves (-c, --max-model-len)
EOF
kcode model check                        # reachable? right model id? how much context?

# 3. Work
cd ~/projects/my-app
kcode                                    # full-screen interface in this folder
kcode run "Fix the bug in calc.add and add a test"   # one task without the interface, report at the end
kcode undo                               # take back what the last task in this folder changed
```

| Also | |
|---|---|
| `kcode chat` | plain dialogue with follow-up tasks, without the full-screen interface |
| `kcode --resume last` | continue the newest session of this folder in the interface; a session name instead of `last`: any other |
| `kcode resume last` | the same without the interface; `kcode resume last "…"` does one more task and ends |
| `kcode run "…" --json` | events as JSON lines for scripts; exit code 0 = done, 1 = done with open points, 2 = could not start, 3 = aborted |
| `kcode config` | what is in effect: settings, budgets, tools, permissions |
| `kcode run --help` | every option |

## Configuration

`~/.config/kcode/config.toml` holds your settings, one `[models.NAME]` table per model.
[`kcode.example.toml`](kcode.example.toml) shows the settings with comments and three complete profiles. Good to know:

- **Which profile:** `--profile NAME` for one session, `kcode model use NAME` for a project, `default_model` for the
  rest, `/model` in the interface. Another model always means a new session.
- **Context:** every budget derives from `context_window`; a smaller window compacts earlier. If the server serves less than
  you wrote, `kcode` says so and uses the real value.
- **Keys** come from the environment only: `api_key_env = "MY_KEY"`. A key written into a profile is refused.
- **Sampling** defaults to temperature 1.0, top_p 0.95, top_k 20: set the values of your model card.
- **Reasoning effort** (`off | low | medium | high | xhigh`, default `xhigh`) is your choice per profile, session (`--effort`) or task
  (`/effort`); `kcode` never changes it. It is sent to vLLM (`provider = "vllm"`) and, without a `provider`, to Qwen models.
  Every other server needs `reasoning_effort_via` in the profile; without it the interface shows "(not sent)".
- **A project's `.kcode.toml`** can only restrict: it cannot grant permissions or change the model.

**Permissions.** Normal development work runs without questions, in a sandbox when `bwrap` is installed. Real risks (sudo,
push, commit, deleting or writing outside the project, …) ask you. Shift-Tab switches between `ask`, `auto`
(default) and `plan` (read only); `all` (no questions except for sudo) needs `/mode all` or `--mode all`.
`--allow commit,push` permits single things for one session.

The profile we test with, how it is served, and measurements: [`docs/qwen4.md`](docs/qwen4.md).

## Tools (fixed for the whole run)

| Area | Tools |
|---|---|
| Read / find | `read_file` (paged), `search` (ripgrep; `symbol=NAME` lists definitions and references), `glob`, `outline` (symbols via AST / ctags) |
| Edit | `edit_file`, `multi_edit`, `apply_patch` (tolerant unified diff, all-or-nothing), `write_file` |
| Check | `run_tests` (counts and failing test ids first), `diagnostics` (ruff, pyright, mypy, eslint, tsc, cargo, go vet, shellcheck – whatever is installed) |
| Shell / processes | `shell` (sandboxed, approvals; a command still running after 3 min continues in the background and the model gets control back), `proc_start` / `proc_logs` / `proc_stop` for dev servers and handed-over commands |
| Git / GitHub | `git_status`, `git_diff`, `git_log`, `git_show`, `git_blame`, `github` (via `gh`) |
| Web / browser | `web_fetch`, `web_search` (only with a configured provider), `browser_*` (Playwright accessibility snapshots) |
| Working state | `notes_write`, `read_output` (paged, or `pattern=` for matching lines), `finish` |
| MCP | tools of configured MCP servers, loaded once at start ([`docs/mcp.md`](docs/mcp.md)) |

## What kcode does for small models

- **Lean context.** Large tool results are stored and shown as a head plus an exact `read_output(id, offset)`
  pointer; nothing is silently cut. Reading, searching and diffs are paged. New files are not echoed back.
- **Self-written notepad.** The model keeps its own Markdown working state (`notes_write`); `kcode` puts system
  facts next to it (task, changed files, test results). The notepad survives every compaction verbatim.
- **Self-compaction, no helper model.** Near the threshold (derived from the window) old tool output is
  offloaded first; only if that is not enough, the model updates its notepad and the context is rebuilt from
  system prompt, task, notepad, structural facts (diff stat, outline of changed files) and a recent tail.
  Reasoning is replayed unchanged. Your own messages are kept first, newest first, within a budget; older or very
  long ones are stored and named with a short core and the `read_output` call that returns the whole text.
- **Stable prompt and tool list.** System prompt and tool list are byte-identical for the whole run, so the
  server's prefix cache keeps working. Run-specific facts go into the task message.
- **Facts at the right moment instead of rules up front.** Test counts after every test run (also via the
  shell), AST facts after edits ("`test_x` is now defined 2× in the same scope"), corrective error messages that name the
  received and the allowed values.
- **Honest final check, exactly one correction round.** `finish` is answered by a deterministic check
  (claim vs. diff, syntax, conflict markers, last full test run green and current, duplicate tests). The model
  gets one chance to fix what it can; the second `finish` ends the task, any rest is reported as open.
- **Robust against local-model quirks.** Tool calls written as text, calls cut off at the token limit, broken arguments,
  reasoning in different fields, commands that hang: [`docs/quirks.md`](docs/quirks.md) lists what happens in each case.

## What kcode deliberately does not do

- **No hard step limits, no shell timeout by default.** Only an observed stall (many steps without any new
  result) stops a run – visibly and resumable. A command that hangs is not killed either: after
  `shell_background_s` (180 s, Hermes' foreground default) it keeps running as a background process and the model
  decides – wait (`proc_logs` with `wait_for="exit"`), read its log, or end it (`proc_stop`).
- **No change of the reasoning effort.** The level the human chose is sent as it is; only a
  `reasoning_effort_map` in the profile (also the human's choice) translates it.
- **No restriction of the model.** It is autonomous like Hermes: normal development work runs without
  questions; only real risks (sudo, force-push, writing outside the project, …) ask the human. Permissions
  come only from the human, never from repository files or tool output. What the sandbox protects and what it
  leaves open: [`docs/installation.md`](docs/installation.md#6-usage).
- **No helper models, no subagents, no skills, no long-term memory tool.** One GPU, one request at a time.
- **No dynamic tool sets, no per-step changes of sampling or reasoning effort** (prefix cache).
- **No automatic commits or pushes.** Changes stay in the working tree. `kcode undo` takes back what the last task wrote
  and staged, hunk by hunk; your edits before and after it stay. What you save in a file while a command of the task runs
  counts as the task's: undo names the files first, keeps a copy and prints the command that brings it back.

## Differences to Hermes

`kcode` keeps Hermes' agent loop, tool registry, tool-result storage, approval patterns, MCP client, checkpoints,
project-context files and its prompt_toolkit TUI, and drops everything a local single-GPU coding agent does not
need (gateway, cron, skills, subagents, auxiliary models, provider adapters). The full comparison:
[`docs/hermes-comparison.md`](docs/hermes-comparison.md).

## Status

**Beta, version 0.6.0**, Linux only; expect breaking changes before 1.0 ([`CHANGELOG.md`](CHANGELOG.md)). Developed against
Qwen 3.8 27B on vLLM (150k context) and Qwen 4 35B-A3B on Strata (262k). The core uses only the Python standard library;
the extras are `tui` (prompt_toolkit), `browser` (Playwright) and `mcp` (the official MCP SDK, [`docs/mcp.md`](docs/mcp.md)).

The test suite runs against fake model servers, without a GPU, in a clone:
`pip install -e '.[dev,tui,mcp,browser]' && python -m pytest -q`. A check against your real model:
[`docs/smoke.md`](docs/smoke.md). `bench/` contains the synthetic tasks and the A/B runner used during development; the
hidden acceptance tests that score a run are not part of this repository. Screens of the interface:
[`docs/tui-screens.md`](docs/tui-screens.md).

## License

MIT, see [`LICENSE`](LICENSE).
Copyright © 2025 Nous Research (Hermes-Agent, the upstream basis) and © 2026 neyisyavuz-afk (Kiste Code).
Ported parts name their Hermes origin in the source file header.
