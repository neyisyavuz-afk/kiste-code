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
| Strata | `terminal/serve/server.py --engine strata --config <run.json> --port <port>` (tested with Qwen 4 35B-A3B, see [`qwen4.md`](qwen4.md)) |
| SGLang | `--tool-call-parser <parser> --reasoning-parser <parser> --context-length <window>` |

If a server still delivers tool calls as text (`<tool_call>` JSON, XML) or reasoning in `<think>` tags,
kcode normalises it on the client side into the same form.

Find the port and model name:

```bash
PORT=8000   # port of your server
curl -s http://127.0.0.1:$PORT/v1/models | python3 -c "import json,sys; print([m['id'] for m in json.load(sys.stdin)['data']])"
```

The printed name is the value for `model` (`kcode model check` names it too, once `base_url` is right).

Reasoning: depending on server and version it arrives in the field `reasoning_content` or `reasoning`. kcode reads both and
sends it back with the default `reasoning_field = "auto"` in exactly the field the server used –
nothing to configure.

## 3. Install kcode

**To use it:** kcode as a tool with its own venv, without a clone. One of:

```bash
pipx install 'kiste-code[tui,browser] @ git+https://github.com/neyisyavuz-afk/kiste-code'      # update: pipx reinstall kiste-code
uv tool install 'kiste-code[tui,browser] @ git+https://github.com/neyisyavuz-afk/kiste-code'   # update: uv tool upgrade kiste-code
kcode --version
```

If `kcode` is not found afterwards, `~/.local/bin` is missing in the `PATH`: `pipx ensurepath` (or `uv tool update-shell`),
then open a new terminal.

**To develop it, or to try a change:** from a clone, in a venv of its own:

```bash
git clone https://github.com/neyisyavuz-afk/kiste-code.git ~/kiste-code   # target is freely choosable
cd ~/kiste-code   # referred to below as <repo>
python3 -m venv ~/.venvs/kcode
~/.venvs/kcode/bin/pip install -e '.[dev,browser,tui]'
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
prompt_toolkit for the full-screen interface (without `tui`, `kcode run` and `kcode chat` work; `kcode` without arguments
names the missing extra).

If no Chrome/Chromium is installed, once: `~/.venvs/kcode/bin/playwright install chromium`.
Without a browser only the browser tools are missing; `kcode config` names the reason.

**On the `PATH`** (only for the clone; pipx and uv do it themselves):

```bash
mkdir -p ~/.local/bin && ln -sf ~/.venvs/kcode/bin/kcode ~/.local/bin/kcode
command -v kcode          # expected: ~/.local/bin/kcode; otherwise put ~/.local/bin into the PATH (e.g. in ~/.bashrc):
# export PATH="$HOME/.local/bin:$PATH"
```

## 4. Configuration

The few lines in the README (Quickstart) are enough for one model. The commented example with every common setting and three
profiles, to copy from or to start with:

```bash
mkdir -p ~/.config/kcode && curl -fsSL -o ~/.config/kcode/config.toml \
  https://raw.githubusercontent.com/neyisyavuz-afk/kiste-code/main/kcode.example.toml     # in a clone: cp kcode.example.toml …
```

What a profile needs, and what it may have:

| Key | Meaning |
|---|---|
| `base_url` | endpoint with the port of your server, e.g. `http://127.0.0.1:8000/v1` |
| `model` | model ID from step 2 |
| `context_window` | length served by the server (`--max-model-len`, `-c`); 32k is a sensible lower bound, below it a long `AGENTS.md` leaves too little room (`instructions_max_chars` shortens it) |
| `backend` (profile) | optional backend manifest: endpoints, tool-call format, where the reasoning effort goes (else from `provider`/model pattern) |
| `tool_call_format` (profile) | `auto` (default; also parses text tool calls) or `openai` (structured `tool_calls` only) |
| `start` (profile) | optional local start command; a stopped local profile with a start command stays selectable in `model use` (started only after confirmation) |

Several models are stored as profiles `[models.<name>]` in the same file; `kcode.example.toml` contains three
example profiles: `qwen4` (Qwen 4 35B-A3B, 262k, the tested main profile; serving recipe in [`qwen4.md`](qwen4.md)),
`qwen38-vllm` (reasoning model on vLLM, 150k) and `openai-compatible`. kcode has no built-in endpoint:
without a profile and without `base_url`/`model` it says so and stops. Adjust ports, model IDs and windows to your machine,
delete the profiles you do not need and set `default_model` to yours, then:

```bash
kcode model                          # profiles with status: reachable, model ID, server context, loaded checkpoint
kcode model check qwen4             # one profile in detail, with what to do (without a name: the active one)
kcode model use qwen4 --repo ~/projects/x   # remember the profile for this repo (short reachability + chat check;
                                            # on failure the previous choice stays; --yes forces, --no-check skips)
```

Existing configurations without profiles keep working unchanged (shown as "standard" in the picker).

If the server requires an API key, set it only in the shell, never in a file in the repo:

```bash
export KCODE_API_KEY=...        # e.g. in ~/.bashrc or a file with permissions 600
```

Profiles contain only the name of the variable: `api_key = "${KCODE_API_KEY}"` (or `api_key_env = "KCODE_API_KEY"`); a
literal key in the file is rejected. `kcode config`, `kcode model` and the TUI never show keys.

Personal rules for all projects (optional): `~/.config/kcode/instructions.md`.
Rules per project: `AGENTS.md`, `CLAUDE.md` or `.kcode.md` in the repo (a link that leads out of it is not read);
settings per project: `.kcode.toml` (can only restrict permissions).

Check:

```bash
kcode config      # effective values, budgets, active tools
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
kcode --resume last                                                  # TUI with the newest session of this folder's project
kcode resume last                                                    # the same as plain dialogue
kcode undo                                                           # revert what the last task in this project wrote
```

In the chat: `/diff`, `/undo`, `/notes`, `/status`, `/report`, `/exit`. Ctrl-C aborts only the running task. Undo shows which
files it will change and asks; afterwards it prints the command that brings the state before it back. A file Git ignores
(`.env`) or one in a nested repository comes back when a file tool changed it; what a command changed in it, undo cannot
bring back.

In the TUI additionally `/model` (picker, switch = new session), `/models`, `/resume`, `/new`, `/compact`, `/trace`,
`/approve`/`/deny`, `/reasoning`; `Enter` sends, `Ctrl-J` inserts a new line, `Ctrl-C` aborts only the running step,
`PgUp`/`PgDn` scroll, `Ctrl-O` shows reasoning, commands and results in full (in a question: all of its text), `/help`
lists everything. If the server is off or serves the wrong checkpoint, the TUI says so and does not send the task; a
profile's start command is run only after confirmation in the dialog.

**Permissions.** Normal development work runs without questions. For sudo, force-push, commits or
writing outside the repo: `--allow sudo,force-push,commit,outside:/path` or a sentence in your own
task ("you may use sudo"), which kcode has confirmed once; `kcode run --help` lists all of them under `--allow`. sudo asks for the password in the
terminal; kcode never sees it. With `--yes` the questions are skipped; with `--non-interactive` risky commands are
rejected.

**What is protected, and how.** With bubblewrap (`sandbox = "auto"`, the default when `bwrap` runs here) every
command, test and background process of the model is confined:

- *Writable:* the project, the temporary folders (`/tmp/`, `$TMPDIR`), the caches of the usual toolchains
  (`sandbox_writable`; for an installed tool a missing cache folder is created at the start) and what you granted with
  `outside:/path`. Everything else is read-only.
- *Git:* the Git data stays writable for add, branch, checkout and so on. Its hooks are read-only, and new entries of
  `.git/config` that would make Git run a program are taken back with a note (also in worktrees and submodules).
  Hooks and included configuration that lie in the project (`core.hooksPath = .husky`) and repositories a command
  creates inside it are project files: look at them in the diff before you run Git there.
  A Git directory outside the project belongs to it only if it names the project back (`git worktree repair` after a
  move); otherwise it stays read-only and kcode says so at the start.
- *Not reachable:* kcode's configuration and the stores in `sandbox_hide`, the session bus, systemd and the sockets of
  terminal multiplexers and editors. Missing in the environment of commands: `KCODE_*` and `KCH_*`, the
  variables with kcode's own keys (`api_key_env`, `${VAR}` in profiles; a project that needs the same key gets it under a
  second name) and what you list in `sandbox_hide_env`. Commands see all other variables, also those an MCP server uses.
- *Still readable:* all other files of your account, e.g. `~/.ssh` – Git and other tools need them. Add what no command
  should see to `sandbox_hide`; with the network on, a command could send what it can read.
- *The question before a risky command* comes from reading the command, not the files it starts. What a script does that an
  earlier step wrote is not checked again when it runs: only the limits above hold for it. Look at it in the diff.
- *Containers:* whoever may use Docker or LXD has the rights of the machine. Containers with host folders or privileges
  ask; this is a check of the command, not a barrier. With `sandbox_network = false` the container sockets are closed too.

If the sandbox cannot be set up for a folder although `bwrap` runs, kcode stops with the reason; `--sandbox none` starts
without it. Without bubblewrap only the command check protects (kcode warns at the start): it asks before recognisable
risks, including writes and deletions outside the project, but a script can do what your account can do, and a command can
read the environment kcode was started with, also the variables named above.

kcode's own programs (`git`, `rg`, `gh`) are never taken from the project or a cache folder, also with an activated
`.venv`. Install kcode itself apart from projects (`uv tool install`, `pipx` or its own venv as in step 3), not into a
project's environment that its commands may change.

**Results.** Report on stdout and under `~/.local/state/kcode/runs/<time>-<repo>/report.md`, next to it
`trace.jsonl`, `notepad.md` and `outputs/`. kcode does not commit or push without permission; the changes
stay in the working tree. Exit codes: `0` completed, `1` completed with open points – also when the model itself reports
something as open (e.g. a commit without permission) –, `2` could not start (configuration, server, task), `3` aborted.
With `--json` the last line is the result: `status` is `completed`, `completed_with_open_points` or `aborted`, `exit_code`
says the same, `files` are the files the task changed.

## 7. Updating

```bash
pipx reinstall kiste-code        # not "pipx upgrade": it compares only the version number
uv tool upgrade kiste-code
cd <repo> && git pull && ~/.venvs/kcode/bin/pip install -e '.[dev,browser,tui]'     # a clone
```

The test suite (`~/.venvs/kcode/bin/python -m pytest -q` in `<repo>`) reads neither `~/.config/kcode` nor `KCODE_*`
variables and runs the test commands with the interpreter that runs the suite – a system `python3` without pytest in the
`PATH` does not interfere.

## 8. Notes on the model server

- If the server reports a 5xx (e.g. CUDA out of memory on the first large request), kcode names the server's log if it is
  set in the profile: `log = "<path to server log>"`. Then reduce the GPU memory share or the context window, or take
  other programs off the card (a desktop on the same GPU uses noticeable memory).
- If the server serves less context than the profile, kcode warns and calculates all budgets with the real value (when the
  server names it at `/v1/models`; else after the first refused request).
- Start scripts of a profile (`start = "…"`) are run by kcode only after confirmation, and afterwards it shows the exit status and the
  last log lines.
