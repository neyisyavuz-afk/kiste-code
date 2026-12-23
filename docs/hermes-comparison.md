# Comparison with Hermes-Agent: what was adopted, what is switchable, what was deliberately left out

Basis: the unchanged Hermes-Agent (upstream state
`b03970a5bf`, MIT, © 2025 Nous Research), evaluated read-only. The yardstick is a private coding agent in everyday use
with a **small local model** (reference: 27B reasoning model on vLLM, 150,000 tokens, one request
at a time). In addition come the principles for small models:
a stable tool list for the prefix cache, a notepad that the model keeps itself, compaction without
a helper model, and results that are stored instead of cut off.

Legend:
- **(a) adopted**: the proven mechanism is ported to kcode (source in brackets).
- **(b) switch**: the feature is available as a kcode setting; the recommendation for small local models is in the column.
- **(c) left out**: with reason.

## Browser

| Hermes | Decision | kcode / reason |
|---|---|---|
| One tool set `browser_navigate/snapshot/click/type/press/scroll/back/console` via the `agent-browser` CLI (Node daemon) | **(a)** adopted, without Node | `browser_open/snapshot/click/type/select/press/wait/screenshot/console/eval`. The basis is Playwright's accessibility snapshot in AI mode with the same ref format (`[ref=e5]`), directly from Python, without a daemon. |
| After navigation a compact snapshot is attached automatically (`_attach_auto_snapshot`) | **(a)** | Every action returns the new snapshot plus new errors. `snapshot=false` turns this off. |
| Large snapshot: whole lines, full text stored, pointer with offset (`browser_tool_snapshot.py`) | **(a)** | `stored_head`: beginning in whole lines, rest as `T<n>`, plus the exact call `read_output(id, offset)`. |
| Console, JS errors, dialogs (supervisor via CDP) | **(a)** simplified | Playwright events: console error/warning, pageerror, requestfailed, HTTP ≥ 400. Dialogs are logged and answered automatically. |
| `browser_vision` with a helper model if the main model cannot take images | **(b)** `vision = false` | With `true` the screenshot goes to the model as an image. Without vision only the file is created, no helper model (no helper models). |
| Camofox, Lightpanda, cloud browsers, `browser_cdp`, real user profile, browser vault | **(c)** | For local UI testing and reading docs a local Chromium is enough. More backends would bring more tools and more sources of error. |
| Eval policy (SSRF patterns, `restrict_evaluate`) | **(c)** | The browser is local and belongs to the user, there are no foreign cloud browsers. The boundary is `sandbox_network=false` (then only localhost) and `file://` only in the repo. |
| Website block list | **(c)** | Private use; `sandbox_network=false` covers the case "local only". |
| Masking of secrets in browser and web output (`agent/redact.py`) | **(a)** + **(b)** `redact_secrets = true` | Pattern selection from Hermes: token prefixes, private keys, Authorization/Bearer, JWT, `*_KEY=`. |

## Web

| Hermes | Decision | kcode / reason |
|---|---|---|
| `web_extract` via paid extract providers (Firecrawl, Tavily, Exa …) | **(a)** as `web_fetch`, without a provider | Own HTML→Markdown converter in the standard library (headings, lists, links, code, tables; navigation, footer and hidden elements are dropped), JSON is formatted. No key needed. |
| Truncation 75 % head / 25 % tail with pointer | **(a)** modified | For docs the beginning counts. kcode shows the head in whole lines, the rest is read page by page with `read_output`, nothing is dropped. |
| Result cache with 20-minute TTL | **(a)** | Run cache per URL, 20 minutes; `refresh=true` bypasses it. |
| `web_search` with automatic detection of many providers | **(b)** `search_provider` = `searxng` / `brave` / `tavily` | Only switched on explicitly. Without a provider the tool is missing, so the list stays stable and the model sees no dead tool. Key via `KCODE_SEARCH_API_KEY`, also `BRAVE_SEARCH_API_KEY` / `TAVILY_API_KEY` / `SEARXNG_URL` as in Hermes. |
| Keyless rescue (ddgs, MCP) | **(c)** | Needs a third-party package, and scraping search engines is unreliable. For a search without a key a local SearXNG is the clean way. |

## Files, patches, diagnostics

| Hermes | Decision | kcode / reason |
|---|---|---|
| `patch` with replace schema and 9 fuzzy strategies | **(a)** partly | kcode matches exactly, with indentation/whitespace and new Unicode normalisation (typographic quotes, dashes, NBSP; `UNICODE_MAP` from `fuzzy_match.py`). The similarity strategies (block_anchor, context_aware) are **(c)** left out: with a small model they too easily hit the wrong spot, and kcode instead shows the most similar spot in the error message. |
| V4A patch format (only advertised for OpenAI models) | **(c)**, unified diff instead | Small models know the `git diff` format reliably. `apply_patch` works tolerantly: wrong line numbers do not matter, the context decides, all or nothing across several files. |
| Multi-edit | **(a)** `multi_edit` | Several replacements in one file, atomic. |
| Stale-write guard (no overwriting of unread/changed files) | **(a)** modified + **(b)** `write_guard = true` | No lock: `write_file` over an unread file or one changed since it was read writes, stores the previous content as `T<n>` and says so (check the diff). See deviations below. |
| "File unchanged since last read" stub | **(a)** | `read_file` with the same path/offset/limit on unchanged content answers "unchanged since step n" as long as the earlier answer is in the context; after offloading or compaction the content comes back in full. |
| Lint delta after each write (report only new errors) | **(a)** | After writing, kcode checks the syntax. An error that already existed beforehand is named as such and not reported as "WARNING". |
| LSP servers (pyright, gopls, tsserver) with a wait budget | **(c)** for now, `diagnostics` instead | Persistent language servers cost RAM and start-up time and are hard to test reproducibly. `diagnostics` explicitly calls the existing CLI checkers (ruff, pyright, mypy, eslint, tsc, cargo check, go vet, shellcheck) and takes those from `.venv`/`node_modules` first. |
| `execute_code` (Python script calls tools via RPC) | **(c)** | A second kind of execution alongside `shell`. A small model benefits more from simple, single tools, and the shell sandbox then applies to everything. |
| Tool loop guard (warning after 2 identical failures) | **(a)** + **(b)** `loop_hint_after = 2` | A hint in the tool response, not a hard abort (no abort limits without a protected resource). |

## Processes, approvals, undo

| Hermes | Decision | kcode / reason |
|---|---|---|
| Background processes (`terminal(background)`, `process_manage poll/log/wait/kill`) | **(a)** as `proc_start/proc_logs/proc_stop` | Own process group per process, log file in the run directory, `wait_for` with regex or port. At the end of the run exactly the own group is ended, never by name (no pkill). Processes run in the same sandbox and with the same command check as `shell`. |
| Process checkpoint on disk, watch patterns, stdin write | **(c)** | A run is one process, nothing continues after it ends. Interactive stdin processes are rare in everyday coding. |
| Approval modes `manual / smart / off`, `/yolo`, `deny` and `allowlist` globs | **(a)** + **(b)** `approval = ask/yes/deny`, `allow_commands`, `deny_commands` | `--yes` corresponds to yolo. `deny_commands` also applies with `yes`. The prompt offers "a = always (session)" (reason + matched command words, so not push with commit). |
| Smart approval with a helper model as guard | **(c)** | No helper model, and on a single GPU there is only one request at a time. |
| Checkpoints in a shadow git (`GIT_DIR`/`GIT_WORK_TREE`/`GIT_INDEX_FILE`), `/rollback` | **(a)** modified | Before every task (run, chat, resume) a snapshot is taken in the shadow git under `~/.local/state/kcode/checkpoints`, plus a journal per task: file tools record their applied plan (bytes, mode, also outside the repo and in ignored files), shell/tests/processes record the observed difference. `/undo` or `kcode undo [run]` reverts the journal hunk by hunk (mode included), human changes before and after the task stay (what changed while a command ran counts as the task's and is named before); anything not recorded and write errors are named, and the entry then stays. The state before the undo is kept, with the command that brings it back. What the task staged is taken out of the project's index, other entries, refs and stash remain untouched. |

## Session, memory, rules

| Hermes | Decision | kcode / reason |
|---|---|---|
| Sessions in SQLite with full-text search, `--resume`/`--continue` | **(a)** lean | `kcode chat` (REPL with `/undo /diff /notes /status /report`), `kcode resume <run|last>` and `/resume` in the TUI (picker of the latest sessions). The session lives as `session.json` in the run directory, no database. |
| Interactive CLI on prompt_toolkit (`hermes_cli/cli_tui_mixin.py`, `cli_tui_runtime_mixin.py`): multi-line input (Enter sends, Ctrl-J/Alt-Enter new line), history, slash autocomplete (`commands_completion.py`), overlays as framed panels above the input (approval, model picker, confirmation) with ↑/↓, 1–9, Enter, Esc, Ctrl-C order (overlay → draft → interrupt running step → twice: quit) | **(a)** as extra `[tui]`, now aligned | `kcode` without arguments in the terminal. Same library as Hermes; ported (MIT notice in `kiste_code/tui/panels.py`, `commands.py`, `app.py`): `_Panel`, panel width/wrapping, viewport of the picker, approval layout (command and choice always visible, description is shortened first), completer logic. Deviation: full screen with its own conversation area (Hermes writes into the terminal scrollback), because the header line, diff/report views and collapsed reasoning blocks need a fixed area. The Ink TUI `ui-tui` (Node) is **(c)**: no Node requirement. |
| `hermes model` / model picker (`auth_model_picker.py`, `cli_model_switch_mixin.py`) | **(a)** lean | `kcode model [list|check|use|start]` and `/model`: profiles `[models.<name>]` instead of a provider catalogue and OAuth; plus health via `/v1/models`, server context and loaded checkpoint (honest with aliases on one port). A switch starts a new session (Hermes swaps the agent within the session) – principle: no mixing of history and reasoning of two models. |
| Project context: exactly one type (`.hermes.md` → `AGENTS.md` → `CLAUDE.md` → `.cursorrules`), upper limit 6 % of the window, truncation 70/20 with pointer | **(a)** | Order `.kcode.md` → `AGENTS.md` → `CLAUDE.md` → `.cursorrules`. Plus `~/.config/kcode/instructions.md` as personal rules (instead of SOUL.md). Both appear once in the system prompt, the prefix cache stays stable. |
| Subdirectory `AGENTS.md` in tool responses instead of the system prompt | **(a)** | On first access to a directory, its `AGENTS.md`/`CLAUDE.md` is attached once to the tool response. |
| `memory` tool (MEMORY.md/USER.md, frozen snapshot) | **(c)**, replaced by notepad + `instructions.md` | The model keeps the working state in the notepad. Lasting preferences are written by the human into `instructions.md`. A self-writing long-term memory would be a source of errors across sessions for a small model. |
| Skills (`skills_list`, `skill_view`, `skill_manage`) | **(c)** | Costs additional tools and a prompt index, and good project rules achieve the same. For recurring workflows `AGENTS.md` or `@task.md` is enough. |
| Subagents (`delegate_task`) | **(c)** | One GPU, one request at a time: subagents would only run serially and build up context twice. |

## Context, caching, model connection

| Hermes | Decision | kcode / reason |
|---|---|---|
| Compaction via helper-model summary at ~0.75 of the window, lean tail | **(c)** for the summary; the threshold is the same | kcode compacts without a helper model. The model rewrites its notepad itself (notes turn), plus keep-recent tail and offloading. The threshold 113,572/150,000 ≈ 0.76 corresponds to Hermes'. |
| Sentence "all tools are still available" in the limit message (after observed narrative turns without a tool) | **(a)** | Appears in the limit message after compaction. |
| Clear old tool output in the compacted area | **(a)**, better | kcode stores it (`[offloaded: T12 – … chars, … lines, … Read with read_output(id='T12', …)]`), nothing is lost. |
| Tool result storage (`<persisted-output>`, preview, budget per result/turn) | **(a)**, already present | `inline_result_chars` and the turn budget are derived from the window. |
| Reasoning replay deterministically on the key the route reads (`reasoning_content` or `reasoning`) | **(b)** `reasoning_field = auto | reasoning_content | reasoning | both` | Default `auto`: kcode reads both fields and sends the reasoning back in the field the server delivered it in. Can be set fixed for special cases. |
| Streaming with emergency exit `streaming: false` for qwen3_xml tool-call leaks | **(a)** in the TUI, **(b)** `stream = auto | on | off` | The TUI streams reasoning, text and tool calls live (SSE, `stream_options.include_usage` for the measured context utilisation); headless it stays off. kcode assembles the deltas into exactly the reply the server would deliver without streaming, and parses it with the same code: same requests, same replay (test `test_streamed_session_is_byte_identical_to_non_streamed`). Emergency exit as in Hermes: `stream = "off"`. |
| `auxiliary.*` with `enable_thinking=false` for side tasks | **(c)** | kcode has no side tasks that need a model. |
| Prompt caching (`cache_ttl`, Anthropic) | **(c)** | vLLM uses the prefix cache automatically. kcode keeps system prompt and tool list byte-identical for the whole run for it. |
| MCP client (`tools/mcp_tool*.py` on the official SDK) | **(a)** | Same SDK; adopted are schema normalisation, names `mcp__server__tool` (64 characters), include/exclude with globs, checking of descriptions, safe environment for stdio, `${VAR}`, one background loop with one task per server. Left out: OAuth, sampling/elicitation, resource/prompt helper tools, reconnecting and `list_changed` during a run. Plus ToolHive (`thv`) and `kcode mcp`. See [`mcp.md`](mcp.md). |
| Gateway, cron, kanban, TTS/image | **(c)** | Not part of a coding agent for private everyday use. |

## Deviations from Hermes

Yardstick: kcode behaves like the unchanged Hermes – an autonomous coding agent – and deviates only
where a principle for small models justifies it. What deviated without such a justification has been aligned.

| kcode deviates from Hermes in … | because (principle) |
|---|---|
| Compaction: the model rewrites its notepad itself (notes turn with system facts), keep-recent tail, no summary by a helper model | the model keeps its own state; no external summaries; one GPU, one request |
| Tool results are stored and shown with preview/paging (`T<n>`, `read_output`), also when offloaded | do not cut anything the model still needs (tool result storage) |
| Budgets (threshold, reply, tail, turn budget) derived from the measured window | token budgets from the real window |
| Tool list and system prompt byte-identical over the whole run, no dynamic toolset | prefix cache |
| Fixed final check (K1, K3–K5, K8; hints K10, K11 only when relevant to the task; K0 headless without `finish`) as answer to `finish`, exactly one correction per task for `finish` and plain-text completion | check deterministically, never loop |
| `finish` with `blockers` (task open) and `hints` (completion not prevented) | blockers vs. hints |
| Undo hunk by hunk via shadow-git checkpoints, human changes stay | hunk-wise undo with checkpoints |
| Permissions only from the human's text, `--allow` or configuration, never from repo files/tool output (`Shell.check`, gate; rejected actions in the report) | permissions only from the human |
| Truncated/broken tool calls are never executed, arguments repaired, reasoning replay in the server's field | robustness against quirks of local models |
| `write_file` over an unread/changed file: is written, old content stored, notice (Hermes refuses) | stored instead of discarded; less friction than Hermes, nothing is lost |
| Deleting in the repository and under `/tmp` of self-created things does not ask (Hermes asks on every `rm -r`) | principle "safety must not hinder normal work"; every task has an undo shadow copy. Fewer questions than Hermes, no additional friction |
| Shell without a fixed time limit (Hermes: 180 s default, foreground at most 600 s); optional `timeout_s` per call or `shell_timeout_s`, progress message, Ctrl-C ends the command (in `run` and `chat` the task with it) | a coding agent must let long builds and tests run; no limits without a protected resource: prevent hangs at the cause (no stdin, no terminal, non-interactive environment) instead of aborting work |
| `a = always` applies to the session, not permanently on disk; permanent approvals via `allow_commands`/`grants` | permissions only from the human, visible in their configuration |
| No smart approval with a helper model | one GPU, one request at a time |
| MCP tools are loaded once at start; no reloading on `list_changed`, no reconnecting during a run (a failed server answers with an error) | stable tool list / prefix cache |
| MCP servers only from the human's configuration; a repository may only restrict them | permissions only from the human |

**Aligned with Hermes:**

- A "no" is no longer stored (previously: "already rejected" for the same deletion target in the task). As in
  Hermes, the rejection tells the model not to repeat the command, not to rephrase it and not to try the same thing
  by another route; if it tries anyway, kcode asks again.
- Approvals apply to the deletion target in every spelling (quotes, `${X}`/`$X`, `//`, leading `./`,
  normalised paths), just as Hermes normalises commands before matching. Different targets are never merged
  (`${X}_alt`/`$X_alt`, `./$X`/`$X`, trailing `/`); for delete globs `a` remembers nothing.
- The fixed 900-second time limit of the shell has been removed (see table).

**Aligned (TUI and model choice):** like `hermes` without a subcommand, `kcode` starts the interactive
interface (prompt_toolkit like Hermes' CLI, extra `[tui]`), with streaming, slash autocomplete, approval overlay and
model picker. Only the reasoned deviations remain: model switch = new session; approvals with the same y/a/N scheme as in the terminal; start commands of local services only after confirmation; honest checkpoint display.

## Deviations and alignments in 0.4.4

| kcode deviates from Hermes in … | because (principle) |
|---|---|
| No fixed step budget (as in Hermes: `max_iterations` unlimited), but an **observed stall** stops the task visibly: `stall_steps` (default 30) model steps in a row without a new result (same calls with the same replies or errors). Replies that repeatedly hit the reply limit (`length_stop` 3, `cut_call_stop` 5) likewise. All configurable, 0 = off; `max_steps`/`correction_steps` remain as the human's budget (default 0 = none) | no dumb limits; a limit protects a resource (here GPU time against endless loops) and fails visibly with a way to continue (`kcode resume`) |
| `kcode run` (headless): a reply without `finish` gets the same final check as `finish` (one correction per task); without any change a bare claim stays open (K0). Empty/unreadable replies after two hints end the task as aborted instead of as success. Interactively, plain text remains a normal end or a question (as in Hermes) | no green fake completion when nobody reads |
| Test evidence: green only with a readable green summary; exit 0 without a summary means "result unverified" (notice, not a blocker). A run during which existing files were changed only proves the state before that. Evidence applies per task | honest facts instead of trusting exit codes |
| Diagnostic checkers, `ctags` and background processes run under the same permission decision as the visible shell (rules, plan mode); a refused checker appears as a skipped step | permissions only from the human, one permission path |
| `sandbox = "bwrap"` and `sandbox_network = false` fail visibly at start if the isolation is technically missing here (previously a silent run without it) | explicitly requested limits apply or fail visibly |
| Browser (Playwright) runs on its own long-lived thread of the session | Playwright thread contract across several TUI tasks |

**Aligned with Hermes in 0.4.4 or friction removed:** no mandatory start note and no "always a tool" in the
system prompt (notepad for longer work; pure information without ritual); checking "matching the task" instead of "run_tests
until green" (if the suite was already red before, the targeted green proof suffices; a green partial selection is otherwise only a
notice); K11 and the fixed width 390×844 only when the task asks for a narrow/mobile view; tool descriptions
recommend instead of forbid (shell remains for bytes, line lengths, mass operations); `edit_file` with
`old_string == new_string` is a success without writing; numbers are never silently rounded (2.5 → error with a notice).
A repository (`.kcode.toml`) may not set the reasoning effort or request body (`reasoning_effort*`, `extra_body`); the
reasoning effort remains the human's, an inherited `enable_thinking=false` next to `xhigh` is not sent, and
the level goes unchanged to the server (since 0.5 without `high → xhigh` for Qwen models; a mapping only via
`reasoning_effort_map` in the profile).
