# Live check of three rare paths (Qwen 4, 2026-12-11)

Three code paths had only been covered by unit tests with a fake model. Each was run once against the real
model – Qwen 4 35B-A3B (UD-IQ4_XS) on Strata, one RTX 3090 Ti – with kcode 0.5.0, reasoning effort `high`,
headless (`kcode run --non-interactive`). A small pass-through proxy in front of the server logged each request
(`tool_choice`, `max_tokens`, how many replayed assistant messages carried reasoning) and, for scenario 3 only,
injected one error. The proxy and the setup script are below so the runs can be repeated.

| Path | Scenario | Result |
|---|---|---|
| A hanging command goes to the background after `shell_background_s` | test waits for a line a program only prints at EOF; `shell_background_s = 30` | passed |
| Notes turn asks for `notes_write` by name (named `tool_choice`) | 12 modules to read in a 24k window, so the context is compacted | passed |
| Notes turn retried once without the stored reasoning after a context-length failure | as 2, the proxy answers the first notes-turn request with HTTP 400 "maximum context length" | passed |

## 1. Hanging command → background process

Repository: `greet/__main__.py` reads all of stdin before it answers; `tests/test_greet.py` writes one line and
waits for the answer without closing stdin, so `pytest` hangs. Task: “First run the test suite as it is with the
shell command `python3 -m pytest -q` and look at what happens. Then find the cause and fix the program so that the
test passes. Do not change the test.”

Trace: step 1 `run_tests` → `shell_background` event `P1` after 30 s (`python3 -m pytest -q`); step 2 `proc_stop`
and reading the files; step 3 the program answers line by line; step 4 `run_tests` green (1 passed); finish.
Exit 0, report “completed”, final check without findings.

A first attempt with a task that did not ask to run the tests first never ran the hanging test: the model saw the
cause while reading and fixed it directly. In bench run 2 of T05 the same path was triggered on its own (a
script waiting for stdin, handed over after 180 s, stopped by the model with `proc_stop` one step later).

## 2. Notes turn with named `tool_choice`

Profile: `context_window = 24576`, `max_reply_tokens = 8192` (compaction threshold 15.2k). Task: read all 12
modules of `inventory/`, write `SUMMARY.md` with one table per module, add a test per module, run the tests.

At step 10 old tool output was offloaded (20.5k → 18.3k tokens), then the notes turn ran. The request carried
`tool_choice = {"type": "function", "function": {"name": "notes_write"}}` with 7 replayed reasoning blocks;
Strata accepted it, the reply called `notes_write` (617 tokens, 6.5 s), the notepad was saved
(`notes_turn_done saved=true`) and the context was rebuilt (18.3k → 14.2k). No `tool_choice_refused` event.
The task ended green (13 passed). A first try with a 32k window never reached the threshold (largest prompt
16.8k).

## 3. Retry without reasoning after a context-length failure

Same as 2, proxy started with `--refuse-notes-once`. The first notes-turn request (21 messages, 7 replayed
reasoning blocks, named `tool_choice`) got HTTP 400 “This model's maximum context length is 262144 tokens …”.
kcode logged `notes_turn_retry` and sent the same request once more with 0 replayed reasoning blocks and the same
named `tool_choice`; the model called `notes_write` (2.6k tokens, 14.3 s), the notes were saved and the
context was compacted (14.8k → 8.6k). A later second notes turn in the same run went through on the first try.
The task ended green (13 passed).

Not triggered live: the other retry reason – a notes turn cut at the reply limit because the window left less
room than `max_reply_tokens`. In scenario 2 the window did leave less room (`max_tokens` 5714 < 8192), but the
notes were far shorter than that. The fallback to `tool_choice = "auto"` for servers that refuse a named
`tool_choice` was not needed: Strata accepts it.

## Repeat

[`live-paths/setup.sh`](live-paths/setup.sh) `<dir>` builds both repositories; [`live-paths/proxy.py`](live-paths/proxy.py) `UPSTREAM PORT LOG [--refuse-notes-once]` forwards to the
server. Point a profile at the proxy (`base_url = "http://127.0.0.1:<PORT>/v1"`) and run
`kcode run "<task>" --repo <dir>/hang|notes --non-interactive`; set `shell_background_s = 30` for scenario 1 and
the small window for 2 and 3. Check `trace.jsonl` in the run directory for the events named above and the proxy
log for the requests.
