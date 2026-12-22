# Installation

This guide sets up `kcode` on a Linux machine where a small model runs behind an OpenAI-compatible server
(vLLM, llama.cpp, SGLang …). Reference profile of the docs: a 27B reasoning model on vLLM with a context of 150,000
tokens; other models and windows work the same way, all budgets derive from `context_window`.

## 1. Requirements

- Linux, Python ≥ 3.11, `git`
- recommended: `rg` (ripgrep) for fast search, `bwrap` (bubblewrap) for the shell sandbox; `nsenter`
  (util-linux, usually present) for `--no-network` with a local dev server and browser
- for the browser tools: an installed Chrome or Chromium (kcode does not download a browser itself)
- a running model server with an OpenAI-compatible API and tool calling

Check:

```bash
python3 --version; git --version; rg --version | head -1; bwrap --version
which google-chrome chromium chromium-browser 2>/dev/null
```

## 2. Model server

The server must emit tool calls (and, for reasoning models, separate the reasoning). kcode never sends parallel requests;
one sequence or one slot is enough, the whole KV cache can belong to that one request.

| Server | Important options (example) |
|---|---|
| vLLM | `--enable-auto-tool-choice --tool-call-parser <parser for the model> --reasoning-parser <parser> --max-model-len <window> --max-num-seqs 1` (for Qwen: `qwen3_coder` or `qwen3`) |
| llama.cpp | `llama-server -m model.gguf --jinja -c <window> -np 1` (`--jinja` enables tool calls via the chat template) |
| Strata | `terminal/serve/server.py --engine strata --config <run.json> --port <port>` (tested with Qwen 4 35B-A3B, see README) |
| SGLang | `--tool-call-parser <parser> --reasoning-parser <parser> --context-length <window>` |

If a server still delivers tool calls as text (`<tool_call>` JSON, XML) or reasoning in `<think>` tags,
kcode normalises it on the client side into the same form.

Find the port and model name:

```bash
PORT=8000   # port of your server
curl -s http://127.0.0.1:$PORT/v1/models | python3 -c "import json,sys; print([m['id'] for m in json.load(sys.stdin)['data']])"
```

The printed name is the value for `model`.

Reasoning: depending on server and version it arrives in the field `reasoning_content` or `reasoning`. kcode reads both and
sends it back with the default `reasoning_field = "auto"` in exactly the field the server used –
nothing to configure.

## 3. Install kcode

```bash
git clone https://github.com/neyisyavuz-afk/kiste-code.git ~/kiste-code   # target is freely choosable
cd ~/kiste-code   # referred to below as <repo>
python3 -m venv ~/.venvs/kcode
~/.venvs/kcode/bin/pip install -e '.[dev,browser,tui]'
```

**Only use, do not develop:** kcode as a tool with its own venv, without a clone (update with `upgrade`):

```bash
uv tool install --from 'git+https://github.com/neyisyavuz-afk/kiste-code' 'kiste-code[tui,browser]'
pipx install 'kiste-code[tui,browser] @ git+https://github.com/neyisyavuz-afk/kiste-code'   # or
kcode --version   # update: uv tool upgrade kiste-code  or  pipx upgrade kiste-code
```

If `python3 -m venv` fails ("ensurepip is not available" / "The virtual environment was not created
successfully"), the venv package of the distribution is missing. One of the alternatives:

```bash
sudo apt install python3-venv            # or python3.14-venv for exactly this version (Debian/Ubuntu)
# or without a system package, using uv (https://docs.astral.sh/uv/):
uv venv --python 3.12 ~/.venvs/kcode && uv pip install --python ~/.venvs/kcode/bin/python -e '.[dev,browser,tui]'
# or with an older existing Python that ships venv:
python3.12 -m venv ~/.venvs/kcode && ~/.venvs/kcode/bin/pip install -e '.[dev,browser,tui]'
```

kcode itself only needs Python ≥ 3.11 and the standard library; `[dev,browser,tui]` brings pytest, Playwright and
prompt_toolkit for the full-screen interface (without `tui` there is only `kcode run/chat/…`; `kcode` without arguments then
names the missing extra).

If no Chrome/Chromium is installed, once: `~/.venvs/kcode/bin/playwright install chromium`.
Without a browser only the browser tools are missing; `kcode config` names the reason.

**On the `PATH`** (so that `kcode` starts without a path – the TUI is exactly this one-command start):

```bash
mkdir -p ~/.local/bin && ln -sf ~/.venvs/kcode/bin/kcode ~/.local/bin/kcode
command -v kcode          # expected: ~/.local/bin/kcode; otherwise put ~/.local/bin into the PATH (e.g. in ~/.bashrc):
# export PATH="$HOME/.local/bin:$PATH"
```

## 4. Configuration

```bash
mkdir -p ~/.config/kcode
cp <repo>/kcode.example.toml ~/.config/kcode/config.toml
```

In `~/.config/kcode/config.toml` check or adjust at least:

| Key | Meaning |
|---|---|
| `base_url` | endpoint with the port of your server, e.g. `http://127.0.0.1:8000/v1` |
| `model` | model ID from step 2 |
| `context_window` | length served by the server (`--max-model-len`, `-c`) |
| `backend` (profile) | optional backend manifest: endpoints, tool-call format, where the reasoning effort goes (else from `provider`/model pattern) |
| `tool_call_format` (profile) | `auto` (default; also parses text tool calls) or `openai` (structured `tool_calls` only) |
| `start` (profile) | optional local start command; a stopped local profile with a start command stays selectable in `model use` (started only after confirmation) |

Several models are stored as profiles `[models.<name>]` in the same file; `kcode.example.toml` contains three
example profiles: `qwen4` (Qwen 4 35B-A3B, 262k, the tested main profile; serving recipe in the README),
`qwen38-vllm` (reasoning model on vLLM, 150k) and `openai-compatible`. kcode has no built-in endpoint:
without a profile and without `base_url`/`model` a task stops with a clear message. Adjust ports, model IDs and windows to your machine, delete profiles you do not need, then:

```bash
kcode model                          # profiles with status: reachable, model ID, server context, loaded checkpoint
kcode model check qwen4             # details and a start suggestion
kcode model use qwen4 --repo ~/projects/x   # remember the profile for this repo (short reachability + chat check;
                                            # on failure the previous choice stays; --yes forces, --no-check skips)
```

Existing configurations without profiles keep working unchanged (shown as "default" in the picker).

If the server requires an API key, set it only in the shell, never in a file in the repo:

```bash
export KCODE_API_KEY=...        # e.g. in ~/.bashrc or a file with permissions 600
```

Profiles contain only the name of the variable: `api_key = "${KCODE_API_KEY}"` (or `api_key_env = "KCODE_API_KEY"`); a
literal key in the file is rejected. `kcode config`, `kcode model` and the TUI never show keys.

Personal rules for all projects (optional): `~/.config/kcode/instructions.md`.
Rules per project: `AGENTS.md`, `CLAUDE.md` or `.kcode.md` in the repo; settings per project: `.kcode.toml`
(can only restrict permissions).

Check:

```bash
~/.venvs/kcode/bin/kcode config      # effective values, budgets, active tools
```

## 5. First run

The smoke test from [`smoke.md`](smoke.md) checks the whole path: fix a bug, tests, dev server,
browser, final check. Expected: exit code `0`.

**Test environment of the projects.** `run_tests` uses the project's interpreter for pytest: `.venv/bin/python`,
`venv/`, `env/`, `UV_PROJECT_ENVIRONMENT` or the Poetry environment; otherwise `python3` (or kcode's own Python),
if it has pytest. If pytest is missing, `run_tests` runs nothing and names the exact install command in the
project environment (e.g. `.venv/bin/python -m pip install pytest`). It is easiest if every test repo has its own
`.venv` with pytest and the project dependencies.

## 6. Usage

```bash
kcode                                                                # TUI in the current Git repo (needs a terminal)
kcode --profile qwen4                                                # TUI with this profile (also KCODE_PROFILE)
kcode --cli                                                          # classic REPL (= kcode chat)
kcode run "Fix … and add a test" --repo ~/projects/x                 # one task, report at the end
kcode run @task.md --repo .                                          # task from a file
kcode chat --repo ~/projects/x                                       # dialogue with follow-up tasks
kcode resume last                                                    # continue the last session
kcode undo                                                           # revert what the last task wrote
```

In the chat: `/diff`, `/undo`, `/notes`, `/status`, `/report`, `/exit`. Ctrl-C aborts only the running task.

In the TUI additionally `/model` (picker, switch = new session), `/models`, `/resume`, `/new`, `/compact`, `/trace`,
`/approve`/`/deny`, `/reasoning`; `Enter` sends, `Ctrl-J` inserts a new line, `Ctrl-C` aborts only the running step,
`Ctrl-O` expands the reasoning, `/help` shows everything. If a profile does not start (server off, wrong checkpoint), the
TUI shows the reason and the start command; it is run only after confirmation in the dialog.

**Permissions.** Normal development work runs without questions. For sudo, force-push, commits or
writing outside the repo: `--allow sudo,force-push,commit,outside:/path` or a sentence in your own
task ("you may use sudo"), which kcode has confirmed once. sudo asks for the password in the terminal;
kcode never sees it. With `--yes` the questions are skipped; with `--non-interactive` risky commands are
rejected.

**Results.** Report on stdout and under `~/.local/state/kcode/runs/<time>-<repo>/report.md`, next to it
`trace.jsonl`, `notepad.md` and `outputs/`. kcode does not commit or push without permission; the changes
stay in the working tree. Exit code `1` means "completed with open points" – also when the model itself
reports something as open (e.g. a commit without permission).

## 7. Updating

```bash
cd <repo> && git pull && ~/.venvs/kcode/bin/pip install -e '.[dev,browser,tui]'
```

The test suite (`~/.venvs/kcode/bin/python -m pytest -q` in `<repo>`) reads neither `~/.config/kcode` nor `KCODE_*`
variables and runs the test commands with the interpreter that runs the suite – a system `python3` without pytest in the
`PATH` does not interfere.

## 8. Notes on the model server

- If the server reports a 5xx (e.g. CUDA out of memory on the first large request), kcode names the server's log if it is
  set in the profile: `log = "<path to server log>"`. Then reduce the GPU memory share or the context window, or take
  other programs off the card (a desktop on the same GPU uses noticeable memory).
- If the server serves less context than the profile, kcode warns and calculates all budgets with the real value.
- Start scripts of a profile (`start = "…"`) are run by kcode only after confirmation, and afterwards it shows the exit status and the
  last log lines.
