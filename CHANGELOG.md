# Changelog

Notable changes to kch, condensed. Format loosely follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).
Every fix listed here comes with a regression test (`tests/test_review_04*.py`, `tests/test_livetest*.py`, …).

## Unreleased

- **New name: Kiste Code, command `kcode`** (was kch / KIste Coding Harness). Package `kiste-code`, Python module
  `kiste_code` (`python -m kiste_code`), config `~/.config/kcode/config.toml` with a `[kcode]` table, project files
  `.kcode.toml`, `.kcode.md` and `.kcode/commands/`, variables `KCODE_*`, runs under `~/.local/state/kcode`.
  The old names keep working: `~/.config/kch` and `~/.local/state/kch` are used while no `kcode` directory exists,
  `.kch.toml`, `[kch]`, `.kch.md`, `.kch/commands/` and `KCH_*` are read (the new name wins), and the `kch` command
  is an alias. `kch.example.toml` is now `kcode.example.toml`.
- **Everything is English now:** terminal UI, CLI messages, system prompt, tool descriptions, tool results and
  hints, report, and docs (`docs/README.de.md` is gone; `docs/hermes-vergleich.md` is `docs/hermes-comparison.md`).
  German input keeps working where kch reads it: `j`/`ja` for yes, permission sentences such as "du darfst
  committen", and reports, notepads and stored outputs of sessions saved by older versions. Internal status values
  (`abgeschlossen`, …) are unchanged. The prompts changed language: the measurements in the README were taken
  with the German texts of 0.5.0.
- **Report headings** are English (`## Model report`, `## Hints`, `## Run data`, `Run directory:` …); the bench
  runner reads both forms.
- **Renamed keys** in `kch config` output: `_sources`, `_model` (`profile`), `_tools`, `_permissions`,
  `_instructions`, MCP report `tool`/`schema_chars`/`schema_tokens_approx`; model health levels `warning`/`error`.
- **Bench:** T06 and T12 can be scored without Playwright's browser download or a Node with built-in type
  stripping (`BENCH_CHROME`, `BENCH_NODE_TYPES`, see `bench/runner/README.md`); measured once each, plus two more
  runs of T05/T13/T15/T18 for the spread (README).
- **Live check** of the background handover, the notes turn with named `tool_choice` and its retry without
  reasoning against Qwen 4: [`docs/live-paths.md`](docs/live-paths.md).
- CI uses `actions/checkout` and `actions/setup-python` v7 (Node 24); `.gitleaks.toml` allows only the fake
  secrets of the redaction tests.
- **Model-facing hints are checked against the real tools:** a contract test validates every call written in prompts,
  tool descriptions, hints and error texts, rejects unknown `snake_case` names and `name=value` pairs that the tool
  does not have, follows the "more" calls of paged answers without a gap, and runs the calls printed in a
  compaction boundary against what their line says. It does not judge whether a valid hint is good advice.
- **Tool-call variants:** known aliases are accepted with a note. Real typos in a parameter name (edit distance 1, at
  most 2 for 8+ characters, same word parts) are accepted with a note only by the file reading, search and web tools,
  `proc_logs`, `read_output` and `finish`; every other tool, `notes_write` included, refuses the call and names the
  likely parameter. A list given as JSON text
  is read as that list, plain text as one entry; path lists refuse ambiguous text. Numbers are never guessed or rounded.
- **Rule hints once per segment:** loop, repeat, rewrite and edit advice is said once per context segment and again after
  a compaction.
- **Compaction keeps cores and your messages:** dropped tool results leave a short core line, most important first, in one
  character budget; the rest is a count plus a `read_output` call. Your task messages are kept first (newest first,
  within a budget of their own); those that do not fit are stored in full and named with a short core and a
  `read_output` call. A task text too long for the window keeps its beginning and end plus that call, so a compaction
  also gets below its target with long pasted texts, `@file` attachments and screenshots.
- **Notepad notes ask for results:** prompts request values, file:line and decisions instead of "file read".
- **Read register:** the boundary names the files and line ranges read so far, most recently read first, within a budget.
  Only complete lines that were shown count, gaps stay visible, and a changed file is dropped.
- **Notes turn room:** a notes reply cut at its limit gets one retry if the window leaves more room; a cut reply is never
  saved as notes.
- **Background waits:** waits watch the process group, end early if the event can no longer occur, and report progress.
- **Backends:** `backends.py` holds one manifest per server kind (endpoints, tool-call format, reasoning place); values in
  your configuration win. `kcode model use` checks reachability and sends one short chat request with a tool; on failure
  the previous profile stays. A reply cut at the short limit (a model that thinks first) is accepted with a note.
  `--no-check` skips the checks, `--yes` forces the switch, and a stopped local profile with a start command stays
  selectable.
- **Visible cuts:** more shortened lists and outputs say what was left out and how to get the rest.

## 0.5.0 – 2026-12-11

- **A hanging command no longer blocks the model.** A `shell` or `run_tests` command still running after
  `shell_background_s` (default 180 s, like Hermes' foreground default) is handed over to a background process
  `P<n>` – it is *not* ended. The model gets the id, the output so far and the log path at once and goes on with
  `proc_logs` (`wait_for="exit"` waits for the end), `proc_stop` or other work; the trace records `shell_background`.
  There is still no kill timeout; a time limit (the call's `timeout_s` or `shell_timeout_s`) means waiting as before, `0` switches the handover off.
- **The reasoning effort arrives unchanged.** The old rule that sent `high` as `xhigh` to models with "qwen" in their
  id (written for the Qwen 3.8 template) is gone; a mapping is only what the profile's `reasoning_effort_map` says.
  A Qwen 3.8 profile needs `reasoning_effort_map = { high = "xhigh" }` (that template knows no `high`), as in
  `kch.example.toml`; the Qwen 4 profile needs no map.
- **Notes turn:** `notes_write` is asked for by name (named `tool_choice`) where the endpoint can; an endpoint that
  answers HTTP 400 gets `auto` again (once, then for the rest of the run). A notes turn cut because the window left
  less room than the reply budget is retried exactly once without the stored reasoning (as after a context-length
  error); a cut at the full budget is not retried. The notes-turn text adds: only notes, do not work on, brief but
  complete.
- **Stored outputs:** `read_output(id, pattern=…)` lists the matching lines with their numbers; the compaction
  boundary lists the newest 20 stored outputs (id, tool and arguments, size).
- **Symbol search:** `search(symbol=NAME)` lists definitions and references as `file:line` – Python by AST
  (comments and strings are not references), other languages by pattern. No new dependency.
- **Qwen 4 35B-A3B is the tested main profile** (`qwen4` in `kch.example.toml`): 262k window,
  `max_reply_tokens = 41000` (room for the notes turn before a compaction). The README documents the serving recipe,
  the known model quirks with the code that handles them, and measured bench results (hardware, version, sample
  size). Measured with 0.5.0 (one run per task): 13 of 18 scorable bench tasks solved, 5 partly, 352/366 hidden
  tests; T05, which a hanging test blocked for over an hour with 0.4.5, took 8 minutes.
- **No built-in endpoint:** `base_url` and `model` default to empty and come from a profile or the configuration.
  Without them `kch run/chat` stops before the agent starts, a model request fails with a clear message, and
  `kch model` shows "no endpoint set" instead of probing a fixed local port.

## 0.4.5 – 2026-12-07

- Release tag for the CI-green state of 0.4.4, including the TUI snapshot fix and the last review findings.

## 0.4.4 – 2026-12-07

Fix round after an independent code review.

- **One permission path:** `diagnostics` (external checkers) and `outline` (ctags) go through the same permission
  decision as the shell (deny/ask rules, plan mode); patch paths are read with the same parser as `apply_patch`.
- **Undo per task:** every task has its own journal entry; file tools record the applied plan (bytes, mode, also
  outside the repo), shell/tests the observed difference; reverting is atomic per file and names gaps instead of
  guessing.
- **Honest test evidence:** test runs have a state (green, red, aborted, timeout, unknown); green only with a readable
  green summary, a red summary with exit 0 is red, a run during which existing files changed is stale.
- **Headless runs:** a plain-text answer without `finish` gets the same final check as `finish` (one correction);
  repeated empty/unreadable replies end the task as aborted (resumable), never as success.
- **Stall instead of step limits:** no fixed step budget; `stall_steps` (default 30 steps without any new result),
  `length_stop` and `cut_call_stop` stop a looping run visibly and resumably. `0` disables each.
- **Reasoning effort:** `high → xhigh` only for Qwen templates; an inherited `enable_thinking=false` next to an effort
  level is dropped; `.kch.toml` may not set the effort or the request body.
- Reply reserve never exceeds the free space; compaction, paging and streaming robustness fixes; the browser runs on
  its own long-lived thread per session; `sandbox = "bwrap"` / `sandbox_network = false` fail visibly at start when
  the isolation is not available. One version source (`kiste_code.__version__`), checked in CI.
- Less friction: no mandatory start note, checks "matching the task" instead of "run_tests until green", tool
  descriptions recommend instead of forbid.

## 0.4.3 – 2026-12-03

- **Task contract:** two non-blocking hints on the first `finish`: K10 (a public Python signature of an existing file
  changed incompatibly, from both ASTs) and K11 (UI files changed without a narrow-viewport layout check).
  Browser layout checks are recorded as evidence next to test runs.
- **One write path** for `write_file`, `edit_file`, `multi_edit`, `apply_patch`: temp file next to the target, then
  replace; `apply_patch` is truly all-or-nothing. Edit advice comes *before* a full rewrite.
- **Context cost at the source:** calibrated size estimates, honest boundary message (every output leaving the
  context is stored), compact diffs and green test output.
- The small-model levers of 0.4/0.4.2 are now fixed defaults (no switches); bench manifests and one watchdog rule.

## 0.4.2 – 2026-11-28

- Facts instead of rules: shell facts (exit code first, condensed Python tracebacks), failure locations for failing
  tests, layout facts for `browser_open`/`browser_screenshot` (`viewport`), `read_file` answers "unchanged since step 1,
  that answer is above in the history" while the earlier answer is still in context.
- Reasoning effort `off` maps to `enable_thinking=false`; trace events carry tool errors and cached tokens.
- Removed: K2 ("changed file was read"), rule texts duplicated in tool descriptions.

## 0.4.1 – 2026-11-28

- Review fixes: shell test runs through pipes counted correctly, test inventory only counted when allowed without
  asking, `--effort` wins on resume, effort only sent where the provider understands it, correction budget on top of
  `max_steps`, migration of old notepad calls.

## 0.4.0 – 2026-11-28

Architecture levers for small models.

- **Reasoning effort as a human setting** (`reasoning_effort`, `--effort`, `/effort`); never changed by kch.
- **One test truth:** test runs via the shell count like `run_tests`; test inventory at start; counts and failing ids
  first.
- **No echoes:** new files answer with lines, syntax and outline instead of their content; large diffs start as an
  overview.
- **Structured compaction boundary:** diff stat, outline of each changed file and test facts.
- **Facts at edit time:** AST facts (duplicate definitions) and new ruff F821/F811 in edit answers.
- Final check answers the first `finish`; free-form Markdown notepad; leaner prompt. Robustness against `null`
  fields in model payloads.

## 0.3.0 – unreleased

- Any folder works, git is optional (kch's shadow checkpoint acts as the folder's git).
- Permission modes (ask / auto-edit / all / plan) with allow/ask/deny rules; GitHub bridge via `gh`; final-check
  test contract; calmer TUI with themes and snapshot tests; `kch run --json`, `@file` attachments, slash templates,
  `--fork`; pipx/uv tool install. Hardened escalation and read-only detection.

## 0.2.0 – 2026-11-26

- Full-screen TUI (prompt_toolkit), model profiles with health and checkpoint checks, MCP client with ToolHive,
  browser tools (Playwright), final checks K1–K7, hunk-wise undo.
