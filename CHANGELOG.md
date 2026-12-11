# Changelog

Notable changes to kch, condensed. Format loosely follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).
Every fix listed here comes with a regression test (`tests/test_review_04*.py`, `tests/test_livetest*.py`, …).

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
  the isolation is not available. One version source (`kch.__version__`), checked in CI.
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
  tests, layout facts for `browser_open`/`browser_screenshot` (`viewport`), `read_file` answers "unchanged since step N"
  while the earlier answer is still in context.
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
