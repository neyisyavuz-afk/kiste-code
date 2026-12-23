# Live smoke test against the real model

The test suite only runs against fake models. The live smoke test checks the whole path once against your model server:
tool calls, reasoning replay, final check, dev server and browser.

`KCODE_API_KEY` is read from the environment. Never print the value or write it to files; if your local
server needs no key, it stays empty. `<repo>` is your clone of kiste-code; the commands remember the path in
`KCODE_REPO`. `<profile>` is your model profile from `~/.config/kcode/config.toml` (see
[`installation.md`](installation.md)).

```bash
cd <repo> && KCODE_REPO=$PWD
~/.venvs/kcode/bin/pip install -e '.[dev,browser,tui]'     # once (Playwright uses the existing Chrome)

# 1) Endpoint reachable? (status, model ID, server context)
~/.venvs/kcode/bin/kcode model check <profile>

# 2) Throwaway repo with a bug and a small web page
rm -rf /tmp/kcode-smoke && mkdir -p /tmp/kcode-smoke/tests && cd /tmp/kcode-smoke
printf 'def add(a, b):\n    return a - b\n' > calc.py
printf 'from calc import add\n\ndef test_add():\n    assert add(2, 3) == 5\n' > tests/test_calc.py
printf 'import sys, os\nsys.path.insert(0, os.path.dirname(__file__))\n' > conftest.py
printf '<!doctype html><meta charset="utf-8"><title>Calculator</title><h1>Sum</h1><p id="r">2 + 3 = ?</p>\n' > index.html
git init -q && git add -A && git -c user.name=t -c user.email=t@example.invalid commit -qm start
python3 -m venv .venv && .venv/bin/python -m pip install -q pytest   # project environment (alternative: uv venv .venv && uv pip install --python .venv/bin/python pytest)

# 3) Run (non-interactive, risky commands are rejected)
~/.venvs/kcode/bin/kcode run "Fix the bug in calc.add, then start a server with proc_start \
(python3 -m http.server 8765 --bind 127.0.0.1, wait_for port:8765), open http://127.0.0.1:8765/index.html \
in the browser, read the heading and stop the server again. The tests must be green." \
  --repo /tmp/kcode-smoke --profile <profile> --non-interactive
echo "exit $?"
```

Expected:
- Exit code `0`, the report ends with "completed".
- `calc.py` returns `a + b`, the tests are green, the final check reports no finding on the second pass.
- The task message names `.venv/bin/python -m pytest -q (project environment .venv/)`; `.venv` does not show up among the
  changed files. Without `.venv`, `run_tests` names the exact install command instead of failing red.
- `trace.jsonl` in the run directory contains:
  - `model` events with measured `prompt_tokens`,
  - a `tool` event `browser_open`,
  - `procs_stopped` or a `proc_stop` call,
  - `browser_closed`.
- Afterwards no process is listening on port 8765 anymore: `ss -ltnp | grep 8765` prints nothing.

Chat smoke test (interactive): `~/.venvs/kcode/bin/kcode chat --repo /tmp/kcode-smoke`, then give a follow-up task,
`/diff`, `/undo`, `/notes`, `/exit`.

## TUI and model switch (live)

1. `kcode model` shows every profile with its status; a server that is not running appears as "unreachable" with reason
   and a start suggestion, without a crash. If the server reports less context than the profile, kcode warns and uses the
   real value.
2. `cd /tmp/kcode-smoke && kcode`: header line with profile and `ctx …/<window>`. Enter the smoke task above. Expected:
   reasoning streams (collapsed), tool blocks appear step by step, `edit_file … +1 −1` with diff,
   `run_tests` with "Tests green", report "completed".
3. Follow-up task "Run `sleep 120` and then report done", after ~10 s Ctrl-C: only the command ends, the task
   keeps running. Ctrl-C during a long model reply aborts the task; a follow-up task runs normally.
4. `/model <other-profile>`: separator line "model switch → new session · profile …", new run directory. Start commands
   of a profile are run by kcode only after confirmation in the dialog.
5. `/exit` ends the session (the state stays saved); `kcode --resume last` continues with the same profile.

Do not write keys into reports or logs.

Three rarer paths (a hanging command handed to the background, the notes turn with a named `tool_choice`, its
retry without reasoning) have their own repeatable live scenarios: [`live-paths.md`](live-paths.md).
