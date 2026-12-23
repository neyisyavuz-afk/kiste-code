# Changelog

Notable changes to Kiste Code (kch before 0.6), condensed. Format loosely follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).
Every fix listed here comes with a regression test (`tests/test_review_04*.py`, `tests/test_livetest*.py`, …).

## 0.6.0 – 2026-12-23

### Name and language

- **New name: Kiste Code, command `kcode`** (was kch / KIste Coding Harness). Package `kiste-code`, Python module
  `kiste_code` (`python -m kiste_code`), config `~/.config/kcode/config.toml` with a `[kcode]` table, project files
  `.kcode.toml`, `.kcode.md` and `.kcode/commands/`, variables `KCODE_*`, runs under `~/.local/state/kcode`.
  The old names keep working: `~/.config/kch` and `~/.local/state/kch` are used while no `kcode` directory exists,
  `.kch.toml`, `[kch]`, `.kch.md`, `.kch/commands/` and `KCH_*` are read (the new name wins), and the `kch` command
  is an alias. `kch.example.toml` is now `kcode.example.toml`.
- **Everything is English now:** terminal UI, CLI messages, system prompt, tool descriptions, tool results and
  hints, report, and docs (`docs/README.de.md` is gone; `docs/hermes-vergleich.md` is `docs/hermes-comparison.md`).
  German input keeps working where kch reads it: `j`/`ja` for yes, permission sentences such as "du darfst
  committen", and reports, notepads and stored outputs of sessions saved by older versions. The prompts changed language:
  the measurements in `docs/qwen4.md` were taken with the German texts of 0.5.0.
- **Incompatible: status values of `--json` are English:** `status` is `completed`, `completed_with_open_points` or `aborted`
  (was `abgeschlossen`, `abgeschlossen_mit_offenen_punkten`, `abgebrochen`), the `source` of a permission is `task` (was
  `auftrag`). The exit codes are the same; sessions stored with the old values are continued as before.
- **Incompatible: `files` in the result of `--json`** names only what the task changed (commits included), like the report; files
  that were changed before the start used to be in it too.
- **Report headings** are English (`## Model report`, `## Hints`, `## Run data`, `Run directory:` …); the bench
  runner reads both forms.
- **Renamed keys** in `kch config` output: `_sources`, `_model` (`profile`), `_tools`, `_permissions`,
  `_instructions`, MCP report `tool`/`schema_chars`/`schema_tokens_approx`; model health levels `warning`/`error`.

### First steps, command line and terminal interface

- **A look at the server before a session** (`run`, `chat`, `resume`, every task of the TUI): nothing listening, a wrong address or
  a missing key ends at once with what to do, instead of a minute of silent retries; a busy or loading server or an unlisted
  model id is a warning. `base_url` without `http://`, without `/v1` or with `/chat/completions` is named with the right value. The
  context window the server names now also counts in headless runs. `kcode model check` without a name checks the active
  profile; HTTP errors no longer count as "ready".
- **"last" means the project you are in:** `kcode resume last` and `kcode undo` take the newest session of the current folder's
  project, subfolders included (`resume` falls back to the newest of all). `undo` skips a last task that changed nothing.
  A session is found by its name first; a path is one with a "/".
- **Slips are errors, not runs:** a missing `@file`, an empty task, a mistyped `/command` (exit 2). An unknown configuration key
  names the likely one, a TOML error its file.
- **Terminal interface:** background processes started in a sandboxed session survive the end of their task (they were killed
  with it); text wraps between words, PgUp/PgDn scroll by page from the first key on, header, status line and dialogs fit
  narrow windows, a long draft is shown whole; Ctrl-O shows commands and results in full, not only reasoning; keys typed
  while an approval appears do not answer it; a command typed right after Esc keeps its "/"; `/diff` shows new and staged
  files with their content; a
  refused `finish` says why; only a diff is colored as one; a corrected configuration counts without a restart.
- **Shift-Tab no longer passes "Allow all":** it switches between Ask, Auto-edit and Plan; Allow all needs `/mode all` or
  `--mode all`. From there Shift-Tab leads back to Auto-edit.
- **kill or a closed terminal window** ends background processes and the browser like `/exit`, also in `kcode run` and `chat`.
- **`kcode chat`** shows the short report of the TUI after each task (`/report`: the whole one).
- **Leaving means leaving:** quitting the TUI while a task runs (dialog, twice Ctrl-C, kill, closed window) ends the task
  with the step; it no longer goes on out of sight for up to 30 s. The session is stored as aborted.
- **Ctrl-C in `kcode run` and `kcode chat` aborts the task,** as `/help` says, also while a command runs (only the command
  ended, the task went on). What the command had printed is kept for a follow-up. In the TUI it still ends only the command.
- **Backends:** `backends.py` holds one manifest per server kind (endpoints, tool-call format, reasoning place); values in
  your configuration win. `kcode model use` checks reachability and sends one short chat request with a tool; on failure
  the previous profile stays. A reply cut at the short limit (a model that thinks first) is accepted with a note.
  `--no-check` skips the checks, `--yes` forces the switch, and a stopped local profile with a start command stays
  selectable.

### Sandbox and approvals

- **Sandbox and approvals reviewed;** what is protected and what is not is described in `docs/installation.md`, section 6.
  The same rules now apply to every kind of checkout; updating is recommended.
- **Approvals show the reason and the full text:** the reason comes first, then the command, the diff or the arguments. What a
  small window cannot hold is counted, the last line stays visible, and Ctrl-O shows all of it. The plain terminal marks
  every line of the command and repeats the reason above the input.
- **`sandbox_hide_env`** lists environment variables commands do not get, for example the token of an MCP server; `KCODE_*` and
  `KCH_*` never reach them. A project file may only add names.
- **Partial clones:** the Git tools name the command that fetches what is missing.
- **Instruction files and slash commands** of a project are read from the project itself; what several projects share belongs
  in your own configuration folder.
- **Commands are read the way bash reads them:** lines joined with a backslash, quotes, comments, heredocs, substitutions and
  blocks. Text in them that only looks like a command asks less often; a command kcode cannot read for sure asks and says why.
- **Fewer hindrances:** `$TMPDIR` is writable, the first `npm install`/`uv` in a fresh home works, a `~/.cache` that is a
  link works, text in a heredoc (`cat > README.md <<'EOF'`) is no command, a `|` in quotes splits none, searching for
  "sudo" or "push" needs no permission, `git merge --abort` and `git commit --dry-run` do not ask, `git worktree remove`
  asks only with `--force`, `docker run -v "$(pwd)":/app` counts as the project like `$PWD`, and the note about stopped
  background processes appears only when there were any.

### Tools

- **Edits with an inexact quote:** other indentation, tabs for blanks, copied line numbers and typographic characters are
  matched line by line, and the indentation of the new lines is translated. Where that is not clear, or the result has a
  syntax error the file did not have, the call is refused with the exact text. A deletion at the start of a line keeps the
  indentation of what stays. No edit goes to another path than the one
  written in the call.
- **Files keep their encoding,** byte order mark and line ends, also mixed ones; files that are not UTF-8 are edited in
  their own encoding instead of being refused, and the final check and the outline after a compaction read them so too.
- **`apply_patch`** reads diffs without line numbers and the `*** Begin Patch` form; a hunk with several possible places is
  refused with the header that names one.
- **Tool-call variants:** known aliases are accepted with a note. Real typos in a parameter name (edit distance 1, at
  most 2 for 8+ characters, same word parts) are accepted with a note only by the file reading, search and web tools,
  `proc_logs`, `read_output` and `finish`; every other tool, `notes_write` included, refuses the call and names the
  likely parameter. A list given as JSON text
  is read as that list, plain text as one entry; path lists refuse ambiguous text. Numbers are never guessed or rounded.
- **One refusal names every mistake of a call.** Parameter names and shapes of other harnesses are read with a note, their
  tool names answered with ours. `git_diff`, `git_log` and `git_show` refuse a wrong path instead of showing no change.
- **Commands and processes:** a full-screen editor (`vi`, `vim`, …) is refused at once with the tool that does the same,
  instead of waiting for keys nobody types; `proc_start` can wait for an address or a text.
- **Web, browser, MCP:** pages of local servers are never cached; links that open a new tab are followed; an MCP server that
  ended is started again with the next call (the failed call is not repeated). `diagnostics` works with every ESLint version.
- **Background waits:** waits watch the process group, end early if the event can no longer occur, and report progress.
- **Visible cuts:** more shortened lists and outputs say what was left out and how to get the rest.
- **Model-facing hints are checked against the real tools:** a contract test validates every call written in prompts,
  tool descriptions, hints and error texts, rejects unknown `snake_case` names and `name=value` pairs that the tool
  does not have, follows the "more" calls of paged answers without a gap, and runs the calls printed in a
  compaction boundary against what their line says. It does not judge whether a valid hint is good advice.
- **Rule hints once per segment:** loop, repeat, rewrite and edit advice is said once per context segment and again after
  a compaction.

### Model server, long sessions and compaction

- **A model server that stumbles no longer ends the session:** 408, 425, 429, every 5xx, an error inside a 200 reply or
  the event stream and a reply that is no JSON are sent again; `Retry-After` is kept, every wait is shown. A server that
  stays silent is asked once more, not six times.
- **A request refused for its length is a measurement:** the next one is sized with the prompt size and window the server
  names; a server that names none gets a smaller request instead of ending the task.
- **Reply limit:** the derived limit (`context_window // 7`) is doubled while the window has the room (up to about 21k
  tokens) and grows after a cut reply; a `max_reply_tokens` you set stays as it is. A reply that used its whole limit
  counts as cut whatever the server calls it, so half a file is never written.
- **Named `tool_choice`:** `auto` is used after any HTTP error of the endpoint except 401, 403 and 429 (so far only 400).
- **Notes turn room:** a notes reply cut at its limit gets one retry if the window leaves more room; a cut reply is never
  saved as notes.
- **Nothing gets lost around a compaction:** a crash, Ctrl-C or a refusal in the notes turn no longer compacts without
  notes, notes answered as plain text are kept, and so are a changed permission mode, open findings of the final check and
  answers to earlier tasks. Offloading alone is enough when it makes room for some steps. The session is stored right after.
- **A resumed session** follows `AGENTS.md` and `instructions_max_chars` as they are now, so shortening them helps a session
  that stopped for lack of room.
- **Several reads in one step** share the room fairly: each page ends on a whole line and names the call that goes on
  exactly there; so do shortened outputs.
- **Compaction keeps cores and your messages:** dropped tool results leave a short core line, most important first, in one
  character budget; the rest is a count plus a `read_output` call. Your task messages are kept first (newest first,
  within a budget of their own); those that do not fit are stored in full and named with a short core and a
  `read_output` call. A task text too long for the window keeps its beginning and end plus that call, so a compaction
  also gets below its target with long pasted texts, `@file` attachments and screenshots.
- **Notepad notes ask for results:** prompts request values, file:line and decisions instead of "file read".
- **Read register:** the boundary names the files and line ranges read so far, most recently read first, within a budget.
  Only complete lines that were shown count, gaps stay visible, and a changed file is dropped.

### Final check, tests and undo

- **Finish:** the values of `result` are `changed`, `no_change_needed` and `open` (the German ones are still read). A
  missing one, "done" or free text costs no step: kcode takes it from the working tree and the named blockers, and the
  text goes into the report. A finish behind a failed call of the same step waits, empty replies are no success. Files Git
  does not see (ignored, nested repositories) count as changes. The report of a follow-up tells earlier work of the
  session from changes that were there before.
- **Final check:** a rename or removal the task asks for is no finding, and a hint alone is no longer called an open point.
- **Test facts:** tests in JS/TS and Go and runs with a doubled `-q` are counted. A test selection that does not exist, or
  options pytest refuses, are "no test ran", not a red run. `run_tests` finds pytest tests that lie beside the code in the
  project root. "New test functions" counts from the start of the task, not from the last commit.
- **Follow-ups:** a question is no longer sent with "Implement it"; the closing sentence holds for questions and orders. In
  plan mode a read-only error no longer leads to the advice to ask for a permission.
- **Undo shows what it will do** to which file and asks, also as `/undo`; it keeps the state before it and prints the command
  that brings it back (the next undo then means the same task again). A file whose state cannot be stored first, for example
  because its folder became a link, is named and not touched. Undo names files that changed while a command of the task
  ran: what you saved there in that time cannot be told from the command's own writes. What the task had staged in Git is
  taken out of the index again, your own staging stays; changes of yours that its `git add -A` staged are named with the
  command that unstages them.
- **A session started in a subfolder of a repository** means the files of that folder: undo, the final check, the report and
  `files` in `--json` took the paths Git counts from the root of the repository, so undo could change a file of the same name
  further down. What a task changed in the rest of the repository is named and left alone.
- **An unreadable file** no longer keeps kcode from starting.

### Docs, bench and CI

- **Docs:** shorter README with a minimal configuration; the tested profile, its serving recipe and all measurements moved to
  [`docs/qwen4.md`](docs/qwen4.md), the table of model quirks to [`docs/quirks.md`](docs/quirks.md).
- **Live check** of the background handover, the notes turn with named `tool_choice` and its retry without
  reasoning against Qwen 4: [`docs/live-paths.md`](docs/live-paths.md).
- **Bench:** T06 and T12 can be scored without Playwright's browser download or a Node with built-in type
  stripping (`BENCH_CHROME`, `BENCH_NODE_TYPES`, see `bench/runner/README.md`); measured once each, plus two more
  runs of T05/T13/T15/T18 for the spread (`docs/qwen4.md`).
- **Bench runner:** arms are identified again; hidden tests that hang end after an hour.
- CI uses `actions/checkout` and `actions/setup-python` v7 (Node 24); `.gitleaks.toml` allows only the fake
  secrets of the redaction tests.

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
