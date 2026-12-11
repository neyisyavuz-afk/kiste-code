# KIste Coding Harness (`kch`)

A coding agent harness for **small models running locally**: roughly 20–40B dense models, or MoE models with
few active parameters, served through an OpenAI-compatible endpoint (vLLM, llama.cpp, SGLang, …) on a single
consumer GPU, with a limited context window and **one request at a time**.

`kch` is a fork of [Hermes-Agent](https://github.com/NousResearch/hermes-agent) by Nous Research (MIT), cut down
to the coding core and rebuilt around one question: *what does a small local model need from its harness?*
It takes over the things small models are bad at (keeping context lean, remembering where they are, not
drowning in tool output) and leaves the decisions to the model. It works in any project folder, with or without git.

> **Language note:** the terminal UI, system prompt, tool messages and the detailed docs are currently in
> **German**. The model works fine with that; an English UI is not there yet.

## Who it is for

- You run your own model on your own hardware and want an autonomous coding agent on top of it.
- Your model is good but small: it loses track in long contexts, gets confused by huge tool outputs,
  and has quirks (tool calls as text, truncated calls, reasoning in odd fields).
- You want an honest end-of-run report instead of a confident "all done".

## Requirements

| | |
|---|---|
| **Model class** | ~20–40B dense or MoE with few active parameters; reasoning ("thinking") models are supported, tool calling is required |
| **Serving** | any OpenAI-compatible `/v1/chat/completions` endpoint; vLLM, llama.cpp (`llama-server`), SGLang. One sequence at a time is enough – `kch` never sends parallel requests |
| **Context** | every budget is derived from `context_window`. The reference setup uses 150k tokens; 32k–200k windows work by the same rules, smaller windows simply compact earlier. Most real-world use so far has been at 150k |
| **Hardware** | whatever runs your model; the reference setup is a single 24 GB consumer GPU |
| **Host** | Linux, Python ≥ 3.11, `git`. Recommended: `rg` (ripgrep), `bwrap` (bubblewrap) for the shell sandbox, Chrome/Chromium for the browser tools |

The core uses only the Python standard library. Optional extras: `tui` (prompt_toolkit), `browser` (Playwright),
`mcp` (official MCP SDK).

## Quickstart

```bash
# 1. Install (as a tool; or clone and `pip install -e '.[tui,browser]'`)
pipx install 'kiste-coding-harness[tui,browser] @ git+https://github.com/neyisyavuz-afk/kiste-coding-harness'

# 2. Point it at your model server (edit base_url, model, context_window)
mkdir -p ~/.config/kch && curl -fsSL -o ~/.config/kch/config.toml \
  https://raw.githubusercontent.com/neyisyavuz-afk/kiste-coding-harness/main/kch.example.toml
kch model                      # checks every profile: reachable? model id? server context?

# 3. Work
cd ~/projects/my-app && kch    # full-screen TUI in this folder
kch run "Fix the bug in calc.add and add a test" --repo ~/projects/calc   # headless, report at the end
```

Other entry points: `kch chat` (REPL with follow-up tasks), `kch resume last`, `kch undo last`, `kch run --json`
(JSON lines for CI), `kch config` (effective settings, budgets, tools). Details: [`docs/installation.md`](docs/installation.md).

## Configuration and profiles

Configuration lives in `~/.config/kch/config.toml`; a project may add `<repo>/.kch.toml`, which can only
*restrict* (it cannot grant permissions, change the endpoint or set the reasoning effort). Each model is a profile:

```toml
[models.my-moe]
provider = "openai"                      # llama.cpp / SGLang / any OpenAI-compatible server
base_url = "http://127.0.0.1:8080/v1"
model = "local-moe"                      # the id your server reports at /v1/models
context_window = 65536                   # what the server really serves; all budgets derive from it
api_key_env = "KCH_API_KEY"              # keys only from the environment, never literally in a file
```

[`kch.example.toml`](kch.example.toml) contains commented example profiles: a reasoning model on vLLM with
150k context (Qwen 3.8 27B with `checkpoint_match`, the reference setup), a small MoE on `llama-server`, and a
generic OpenAI-compatible endpoint. Switch with `kch --profile NAME`, `kch model use NAME` or `/model` in the
TUI; a switch always starts a new session (no mixing of two models' history). If the server reports less context
than the profile, `kch` warns and uses the real value.

**Reasoning effort** (`off | low | medium | high | xhigh`) is a human setting per profile, session (`--effort`)
or task (`/effort`). `kch` never changes it on its own and never per step.

## Tools (fixed for the whole run)

| Area | Tools |
|---|---|
| Read / find | `read_file` (paged), `search` (ripgrep), `glob`, `outline` (symbols via AST / ctags) |
| Edit | `edit_file`, `multi_edit`, `apply_patch` (tolerant unified diff, all-or-nothing), `write_file` |
| Check | `run_tests` (counts and failing test ids first), `diagnostics` (ruff, pyright, mypy, eslint, tsc, cargo, go vet, shellcheck – whatever is installed) |
| Shell / processes | `shell` (sandboxed, approvals), `proc_start` / `proc_logs` / `proc_stop` for dev servers |
| Git / GitHub | `git_status`, `git_diff`, `git_log`, `git_show`, `git_blame`, `github` (via `gh`) |
| Web / browser | `web_fetch`, `web_search` (only with a configured provider), `browser_*` (Playwright accessibility snapshots) |
| Working state | `notes_write`, `read_output`, `finish` |
| MCP | tools of configured MCP servers, loaded once at start ([`docs/mcp.md`](docs/mcp.md)) |

## What kch does for small models

- **Lean context.** Large tool results are stored and shown as a head plus an exact `read_output(id, offset)`
  pointer; nothing is silently cut. Reading, searching and diffs are paged. New files are not echoed back.
- **Self-written notepad.** The model keeps its own Markdown working state (`notes_write`); `kch` puts system
  facts next to it (task, changed files, test results). The notepad survives every compaction verbatim.
- **Self-compaction, no helper model.** Near the threshold (derived from the window) old tool output is
  offloaded first; only if that is not enough, the model updates its notepad and the context is rebuilt from
  system prompt, task, notepad, structural facts (diff stat, outline of changed files) and a recent tail.
  Reasoning is replayed unchanged.
- **Stable prompt and tool list.** System prompt and tool list are byte-identical for the whole run, so the
  server's prefix cache keeps working. Run-specific facts go into the task message.
- **Facts at the right moment instead of rules up front.** Test counts after every test run (also via the
  shell), AST facts after edits ("`test_x` is now defined twice"), corrective error messages that name the
  received and the allowed values.
- **Honest final check, exactly one correction round.** `finish` is answered by a deterministic check
  (claim vs. diff, syntax, conflict markers, last full test run green and current, duplicate tests). The model
  gets one chance to fix what it can; the second `finish` ends the task, any rest is reported as open.
- **Robust against local-model quirks.** Tool calls emitted as text (`<tool_call>` JSON, XML) or reasoning in
  `<think>` tags are normalised; calls from a reply cut off at the token limit are never executed; broken
  arguments are repaired or stored as `{}` so the server does not reject the next request; reasoning is sent
  back in whatever field the server used.

## What kch deliberately does not do

- **No hard step limits, no shell timeout by default.** Only an observed stall (many steps without any new
  result) stops a run – visibly and resumable.
- **No restriction of the model.** It is autonomous like Hermes: normal development work runs without
  questions; only real risks (sudo, force-push, writing outside the project, …) ask the human. Permissions
  come only from the human, never from repository files or tool output.
- **No helper models, no subagents, no skills, no long-term memory tool.** One GPU, one request at a time.
- **No dynamic tool sets, no per-step changes of sampling or reasoning effort** (prefix cache).
- **No automatic commits or pushes.** Changes stay in the working tree; every task has a shadow checkpoint and
  `kch undo` reverts only what the task wrote, hunk by hunk, keeping human edits.

## Differences to Hermes

`kch` keeps Hermes' agent loop, tool registry, tool-result storage, approval patterns, MCP client, checkpoints,
project-context files and its prompt_toolkit TUI, and drops everything a local single-GPU coding agent does not
need (gateway, cron, skills, subagents, auxiliary models, provider adapters). The full comparison – adopted,
configurable, deliberately dropped, and why – is in [`docs/hermes-vergleich.md`](docs/hermes-vergleich.md) (German).

## Status

**Beta, version 0.4.5.** Developed against a local reasoning model on vLLM (150k context). The test suite runs
against fake model servers (no GPU needed): `pip install -e '.[dev,tui,mcp,browser]' && python -m pytest -q`.
Linux only. Expect breaking changes before 1.0. See [`CHANGELOG.md`](CHANGELOG.md).

`bench/` contains the synthetic tasks and the A/B runner used during development. The hidden acceptance tests
and reference solutions are not part of this repository; the runner needs them to score a run.

More documentation (German): [`docs/README.de.md`](docs/README.de.md) (full reference),
[`docs/installation.md`](docs/installation.md), [`docs/mcp.md`](docs/mcp.md), [`docs/tui-screens.md`](docs/tui-screens.md),
[`docs/smoke.md`](docs/smoke.md).

## License

MIT, see [`LICENSE`](LICENSE).
Copyright © 2025 Nous Research (Hermes-Agent, the upstream basis) and © 2026 neyisyavuz-afk (KIste Coding Harness).
Ported parts name their Hermes origin in the source file header.
