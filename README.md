# Kiste Code (`kcode`)

> Formerly **kch** (KIste Coding Harness). Old config files, `.kch.toml`, `[kch]` tables and `KCH_*` variables
> still work; the `kch` command stays as an alias for now.

A coding agent harness for **small models running locally**: roughly 20–40B dense models, or MoE models with
few active parameters, served through an OpenAI-compatible endpoint (vLLM, llama.cpp, SGLang, Strata, …) on a
single consumer GPU, with a limited context window and **one request at a time**.

The tested main profile is **Qwen 4 35B-A3B** (MoE, ~3B active parameters) on one 24 GB GPU with a 262k window –
see [Qwen 4 35B-A3B: the tested profile](#qwen-4-35b-a3b-the-tested-profile).

`kcode` is a fork of [Hermes-Agent](https://github.com/NousResearch/hermes-agent) by Nous Research (MIT), cut down
to the coding core and rebuilt around one question: *what does a small local model need from its harness?*
It takes over the things small models are bad at (keeping context lean, remembering where they are, not
drowning in tool output) and leaves the decisions to the model. It works in any project folder, with or without git.

## Who it is for

- You run your own model on your own hardware and want an autonomous coding agent on top of it.
- Your model is good but small: it loses track in long contexts, gets confused by huge tool outputs,
  and has quirks (tool calls as text, truncated calls, reasoning in odd fields).
- You want an honest end-of-run report instead of a confident "all done".

## Requirements

| | |
|---|---|
| **Model class** | ~20–40B dense or MoE with few active parameters; reasoning ("thinking") models are supported, tool calling is required |
| **Serving** | any OpenAI-compatible `/v1/chat/completions` endpoint; vLLM, llama.cpp (`llama-server`), SGLang. One sequence at a time is enough – `kcode` never sends parallel requests |
| **Context** | every budget is derived from `context_window`; smaller windows simply compact earlier. Tested: 262k (Qwen 4 35B-A3B) and 150k (Qwen 3.8 27B on vLLM) |
| **Hardware** | whatever runs your model; the tested setups use a single 24 GB consumer GPU |
| **Host** | Linux, Python ≥ 3.11, `git`. Recommended: `rg` (ripgrep), `bwrap` (bubblewrap) for the shell sandbox, Chrome/Chromium for the browser tools |

The core uses only the Python standard library. Optional extras: `tui` (prompt_toolkit), `browser` (Playwright),
`mcp` (official MCP SDK).

## Quickstart

```bash
# 1. Install (as a tool; or clone and `pip install -e '.[tui,browser]'`)
pipx install 'kiste-code[tui,browser] @ git+https://github.com/neyisyavuz-afk/kiste-code'

# 2. Point it at your model server (edit base_url, model, context_window of a profile).
#    kcode has no built-in endpoint: without a profile or [kcode] base_url/model it stops with a clear message.
mkdir -p ~/.config/kcode && curl -fsSL -o ~/.config/kcode/config.toml \
  https://raw.githubusercontent.com/neyisyavuz-afk/kiste-code/main/kcode.example.toml
kcode model                      # checks every profile: reachable? model id? server context?

# 3. Work
cd ~/projects/my-app && kcode    # full-screen TUI in this folder
kcode run "Fix the bug in calc.add and add a test" --repo ~/projects/calc   # headless, report at the end
```

Other entry points: `kcode chat` (REPL with follow-up tasks), `kcode resume last`, `kcode undo last`, `kcode run --json`
(JSON lines for CI), `kcode config` (effective settings, budgets, tools). Details: [`docs/installation.md`](docs/installation.md).

## Configuration and profiles

Configuration lives in `~/.config/kcode/config.toml`; a project may add `<repo>/.kcode.toml`, which can only
*restrict* (it cannot grant permissions, change the endpoint or set the reasoning effort). Each model is a profile:

```toml
[models.my-model]
provider = "openai"                      # llama.cpp / Strata / SGLang / any OpenAI-compatible server
base_url = "http://127.0.0.1:8080/v1"
model = "my-model"                       # the id your server reports at /v1/models
context_window = 65536                   # what the server really serves; all budgets derive from it
api_key_env = "KCODE_API_KEY"              # keys only from the environment, never literally in a file
```

`backend = "vllm"` selects a backend manifest (endpoints, tool-call format, where reasoning effort goes; else resolved from `provider` or a model-name pattern); `tool_call_format = "openai"` forces structured `tool_calls` instead of `auto`. `kcode model use NAME` runs a short reachability check and one chat request with a tool call; if it fails the previous choice stays (`--yes` forces, `--no-check` skips the check; a stopped local profile with a start command stays selectable).

[`kcode.example.toml`](kcode.example.toml) contains commented example profiles: **Qwen 4 35B-A3B** with 262k context
(the tested main profile, below), a 27B reasoning model on vLLM with 150k context (Qwen 3.8 27B with
`checkpoint_match`), and a generic OpenAI-compatible endpoint. Switch with `kcode --profile NAME`, `kcode model use NAME` or `/model` in the
TUI; a switch always starts a new session (no mixing of two models' history). If the server reports less context
than the profile, `kcode` warns and uses the real value.

**Reasoning effort** (`off | low | medium | high | xhigh`) is a human setting per profile, session (`--effort`)
or task (`/effort`). `kcode` never changes it on its own and never per step.

## Qwen 4 35B-A3B: the tested profile

Qwen 4 35B-A3B is a mixture-of-experts model with ~35B parameters, of which ~3B are active per token; it is a
reasoning model with native tool calling. `kcode` is tested with it as its main profile (`qwen4` in
[`kcode.example.toml`](kcode.example.toml)).

**License.** Qwen 4 35B-A3B is released under the **Apache License 2.0** (no separate Qwen community license, no
commercial-use restriction in the license text), see the
[model card](https://huggingface.co/Qwen/Qwen4-35B-A3B) and its
[LICENSE](https://huggingface.co/Qwen/Qwen4-35B-A3B/blob/main/LICENSE). `kcode` does not ship the model; you download
it yourself under its license.

### Serving recipe (tested: one RTX 3090 Ti, 24 GB, host with 128 GB RAM)

The tested server is [Strata](https://github.com/Niko1221/Strata) (MIT) ≥ v0.2.27 with the Unsloth GGUF
[`unsloth/Qwen4-35B-A3B-GGUF`](https://huggingface.co/unsloth/Qwen4-35B-A3B-GGUF), quantization **UD-IQ4_XS**
(20.5 GB). Build Strata with `-DSTRATA_GEOMETRY=q4_lite` and convert the GGUF as described in Strata's
`docs/QWEN4_35B.md` (trunk view + pack). Run configuration (paths shortened):

```json
{
  "exe": "build/strata",
  "args": ["--pack", "pack-trunk40", "--native", "Qwen4-35B-A3B-UD-IQ4_XS-trunk40.gguf",
           "--ple-gguf", "<file with per_layer_token_embd>", "--ple-io", "ram",
           "--kv", "int8", "--max-context", "262144", "--vram-reserve-mib", "64",
           "--expert-profile", "expert-profile-40x256.bin", "--expert-cache", "10240",
           "--spec", "2", "--prefill", "512"],
  "model_name": "qwen4-35b-a3b",
  "undeclared_tool_calls": "call",
  "sampling": {"temperature": 1.0, "top_p": 0.95, "top_k": 20}
}
```

```bash
terminal/.venv/bin/python terminal/serve/server.py --engine strata --config qwen4.json --port 8080
```

| | |
|---|---|
| Quantization | UD-IQ4_XS weights; the n-gram table (`per_layer_token_embd`, "engram") stays in host RAM (`--ple-io ram`, 11.5 GB as bundled, 21.8 GB as the separate Q8_0 file) or is read from SSD (`--ple-io direct`, decode measured ~10–20 % slower), never in VRAM |
| Tool calls / reasoning | handled by the server's Qwen 4 chat template: OpenAI `tool_calls`, reasoning in `reasoning_content`. `undeclared_tool_calls: call` passes a call with a wrong tool name to the client, so `kcode` can answer it with the nearest real name |
| Context | `--max-context 262144` with int8 KV: only 10 of 40 layers keep a KV cache (~10.5 KB per token in int8, ~2.6 GiB at 256k) |
| VRAM | ~24.0 GB of 24 GB at 262k with all 10,240 experts resident (`--expert-cache 10240`, measured 24,023–24,087 MiB with MTP drafting); with less VRAM use `--expert-cache auto` (experts partly in RAM, slower). Vision, if wanted, runs on the CPU |
| Speed (measured on this card, 8k–246k prompts) | prefill ~2,900–3,350 tok/s; decode ~195–235 tok/s as above, ~240–300 tok/s with MTP drafting (a converted MTP pack via `--mtp …` and `--spec 4`, see Strata's docs) |
| Sampling | model card defaults: temperature 1.0, top_p 0.95, top_k 20 |
| Reasoning effort | the Qwen 4 template knows `xhigh`, `high` (its default), `low` and thinking off; there is no `medium` (llama-server rejects it, Strata maps it itself) |

**llama.cpp** (`llama-server`, b12969 or newer; tested b12977) serves the same GGUF and was measured on the same card, but
it is slower at long context (decode ~100–165 tok/s with MTP) and fits only 150k with MTP drafting in 24 GB:

```bash
llama-server -m Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf -ot per_layer_token_embd=CPU \
  --jinja -np 1 -ngl 999 -fa on -c 150000 -ctk q8_0 -ctv q8_0 -ub 512 \
  --temp 1.0 --top-p 0.95 --top-k 20 --alias qwen4-35b-a3b --port 8080
```

Set `context_window = 150000` in the profile for this variant. Without MTP drafting 262k fits with `-ub 512`. `kcode`
itself was benchmarked on Strata only (below).

**vLLM** was not tested with Qwen 4: at the time of testing no 4-bit checkpoint of it fitted into 24 GB.

### Profile values and why

```toml
[models.qwen4]
provider = "openai"
base_url = "http://127.0.0.1:8080/v1"
model = "qwen4-35b-a3b"
context_window = 262144
max_reply_tokens = 41000        # room for the notes turn before a compaction
keep_recent_tokens = 20000      # (scaled with the window: ~35k at 262k)
temperature = 1.0
top_p = 0.95
top_k = 20
reasoning_effort = "high"       # the human's choice: high or xhigh
reasoning_effort_via = "chat_template_kwargs"
```

- **`max_reply_tokens = 41000`:** before each compaction the model rewrites its notepad (the notes turn). Qwen 4
  spends up to ~32k tokens on that turn, almost all of it reasoning. The default reply budget (`window // 7`,
  37,449 tokens at 262k) leaves almost no margin; 41,000 does, and moves the compaction threshold to
  262,144 − 26,214 − 41,000 = **194,930** tokens. `inline_result_chars` stays at 12,000 and the notepad has no
  size limit.
- **`reasoning_effort = "high"`:** the human's choice (`xhigh` works too). `kcode` sends the level unchanged; it never
  raises or lowers it on its own.

### Context size

262k is possible on one 24 GB card (see the table above), but coding tasks rarely need it.
At 131k the context is rebuilt more often; measured on two long tasks (one run each, see below) with no loss:
T13 solved at both sizes (215 s with one compaction vs. 320 s with none), T15 21/22 vs. 19/22 hidden tests
(590 s with three compactions vs. 385 s with none). Every notes turn wrote its notes (1.5–2.3k tokens, 19–24 s).
The largest prompt of any task at 262k was 153k tokens. So: 262k if it fits (no compaction for tasks of this
size), 131k is enough; the sample is too small to claim one is better.

### Measured with kcode

One run per task, 2026-12-11. Hardware: one RTX 3090 Ti (24 GB), Ryzen 9 5900X, 128 GB RAM. `kcode` 0.5.0,
profile `qwen4` above (262k, `max_reply_tokens = 41000`, reasoning effort `high`, sandbox on), Qwen 4 35B-A3B
UD-IQ4_XS on Strata. Tasks: the 18 tasks of [`bench/tasks`](bench/tasks) that can be scored here (T06 and T12 could not be scored on
this host at first; see below); scored by hidden acceptance tests that are not part of this
repository, so these numbers cannot be reproduced from the repository alone. T14 needs a browser: scored with the
system Chrome instead of Playwright's bundled Chromium. One sample per task – read the table as a description of
this run, not as a rate.

| Task | Result (hidden tests) | Time | Model requests | Prompt / completion tokens | Largest prompt |
|---|---|---|---|---|---|
| T01 bugfix | solved 22/22 | 115 s | 29 | 0.93M / 23k | 48k |
| T02 feature | solved 14/14 | 95 s | 20 | 0.49M / 21k | 37k |
| T03 refactor | solved 16/16 | 225 s | 45 | 1.92M / 43k | 75k |
| T04 flaky test | solved 8/8 | 210 s | 33 | 1.17M / 22k | 52k |
| T05 CLI | solved 13/13 | 485 s | 69 | 5.50M / 89k | 122k |
| T07 DB migration | solved 13/13 | 205 s | 43 | 2.33M / 46k | 81k |
| T08 parser | solved 11/11 | 255 s | 48 | 2.75M / 55k | 85k |
| T09 performance | solved 6/6 | 95 s | 30 | 0.65M / 15k | 33k |
| T10 tests | solved 41/41 | 65 s | 19 | 0.36M / 13k | 29k |
| T11 big repo | partial 41/45 | 105 s | 22 | 0.61M / 24k | 41k |
| T13 consolidation | solved 21/21 | 320 s | 66 | 5.49M / 66k | 141k |
| T14 service + UI | solved 21/21 | 260 s | 32 | 1.56M / 49k | 70k |
| T15 onboarding | partial 19/22 | 385 s | 69 | 6.19M / 83k | 131k |
| T16 fulfillment | solved 22/22 | 165 s | 27 | 1.41M / 38k | 76k |
| T17 billing ledger | partial 24/25 | 325 s | 67 | 6.42M / 84k | 146k |
| T18 correlation | partial 20/21 | 600 s | 87 | 8.49M / 125k | 153k |
| T19 gateway | solved 22/22 | 165 s | 35 | 1.94M / 41k | 81k |
| T20 control tower | partial 18/23 | 350 s | 56 | 3.60M / 72k | 97k |

In total 13 of 18 tasks solved, 5 partly; 352 of 366 hidden tests pass; 74 minutes for all 18 (median 218 s).
Prompt tokens are summed over all requests (the server's prefix cache serves most of them). No task reached the
compaction threshold at 262k, and no command had to be handed over to the background in this run (in an earlier
run with 0.4.5, a hanging test blocked T05 for over an hour; see the changelog for 0.5.0).

**T06 and T12**, scored later the same day once the bench could run them (Playwright with the system Chrome for
T06; type stripping with amaro for a Node build without it for T12, see [`bench/runner/README.md`](bench/runner/README.md)),
one run each: T06 web notes solved 9/9 (375 s, 54 requests, largest prompt 81k), T12 TypeScript CLI solved 21/21
(140 s, 20 requests, 47k).

### Spread over three runs (four long tasks)

T05, T13, T15 and T18 – the four tasks with the most requests in the table above – ran two more times on
2026-12-11 with the same profile and settings (runs 2 and 3 with the final 0.5.0 commit; run 1 is the table
above). n = 3 per task: this shows how much one run can differ, it is not a rate.

| Task | Hidden tests (run 1 / 2 / 3) | Time | Model requests | Largest prompt |
|---|---|---|---|---|
| T05 CLI | 13/13 · 13/13 · 13/13 | 235–565 s | 36–69 | 70–122k |
| T13 consolidation | 21/21 · 21/21 · 21/21 | 180–320 s | 36–66 | 94–141k |
| T15 onboarding | 19/22 · 20/22 · 2/22 | 285–385 s | 9–69 | 33–131k |
| T18 correlation | 20/21 · 21/21 · 21/21 | 220–600 s | 23–87 | 68–153k |

8 of 12 runs solved their task, 3 solved it in part (1–3 hidden tests open), 1 did not; time per task varies by a
factor of up to 2.7 between runs. The one outlier, T15 run 3, stopped after 9 requests: three replies in a row consisted only of
reasoning (15–30k tokens each, no text and no tool call), and kcode ended the task visibly after the third
(“3× in a row no usable answer”, exit 3, session resumable) instead of looping. In run 2 of T05 a test script that waited
for stdin hung; after `shell_background_s` (180 s) kcode handed it over as background process `P1`, and the model
stopped it with `proc_stop` in the next step and went on.

All numbers above were measured with 0.5.0, whose prompts and tool texts were still German. A first sample with
the English texts (one run each, same profile): T01 solved 22/22 (40 s), T09 6/6 (55 s), T10 41/41 (30 s),
T12 21/21 (140 s). That is too few runs for a comparison; the full set has not been rerun in English yet.

## Known quirks of small local models (seen with Qwen 4) and what kcode does about them

Each point names the code that handles it.

| Quirk | What kcode does | Code |
|---|---|---|
| **Tool calls written as text** instead of OpenAI `tool_calls`: `<tool_call>{json}</tool_call>`, the Qwen XML form `<function=…><parameter=…>`, or that XML without the wrapper at the end of a reply | parsed into real calls; XML parameter values stay text and are converted by the tool's schema type | [`kiste_code/model.py`](kiste_code/model.py) `parse_text_tool_calls`, `reply_from_payload`; [`kiste_code/tools.py`](kiste_code/tools.py) `_coerce_arg` |
| **Tool-call markup that cannot be parsed** (broken format left in the text) | not taken as the final answer: the model gets a format hint (up to 2 times); headless runs stop visibly if replies stay unusable | `kiste_code/model.py` `has_tool_markup`; [`kiste_code/agent.py`](kiste_code/agent.py) `_work` (`NUDGES`) |
| **Calls cut off at the token limit** (`finish_reason = length`) | a cut call is never executed (it could be half a file); the model is told to split the write. 5 cut replies in a row (`cut_call_stop`) stop the task visibly | `kiste_code/agent.py` `_work`, `_run_tools(truncated=True)` |
| **Reasoning that never ends** (replies cut at the limit without any call) | the model gets "[Reply cut off: reply limit of N tokens reached] Continue and call the next tool; split large content." (`LENGTH_CONTINUE`); after 3 cut replies in a row (`length_stop`) the task stops visibly instead of looping | `kiste_code/agent.py` `_work` |
| **Broken JSON arguments** (raw newlines inside strings, a list instead of an object) | tolerant parse; anything unusable is stored as `{}` so the replayed history never makes the server reject the next request (HTTP 400), and the model gets the exact JSON error position | `kiste_code/model.py` `normalize_arguments`, `load_arguments`; `kiste_code/tools.py` `Registry.parse` |
| **Invented tool or parameter names** (`file_path` for `path`, `todo_write`, …) | common aliases are mapped; only real typos (edit distance 1, at most 2 for names of 8+ characters, no added/removed word or `_` part) are read as a parameter, and side-effecting tools never accept a typo; otherwise the error names the allowed values and the nearest match ("Did you mean …?") | `kiste_code/tools.py` `Registry.parse`, `PARAM_ALIASES`, `TOOL_SUGGESTIONS`, `_suggest` |
| **Reasoning in different places**: `reasoning_content`, `reasoning`, or `<think>…</think>` inside the content | all three are read; reasoning is replayed unchanged in the field the server itself used (`reasoning_field = "auto"`) | `kiste_code/model.py` `reply_from_payload`, `wire_messages` |
| **Empty or reasoning-only replies** | answered with a short hint (up to 2 times) instead of being taken as the result | `kiste_code/agent.py` `_work` (`NUDGES`) |
| **Repeating the same failing call** | after 2 identical failures a hint; 30 steps in a row without any new result (`stall_steps`) stop the task visibly and resumable | `kiste_code/agent.py` `_run_tools` (`loop_hint_after`), `_work` (`stall_steps`) |
| **Long context**: small models lose track and the window fills with tool output | budgets derive from `context_window`; large results are stored with a `read_output` pointer; near the threshold old tool output is offloaded first, then the model rewrites its notepad and the context is rebuilt (no helper model) | [`kiste_code/context.py`](kiste_code/context.py) `offload_old_results`; `kiste_code/agent.py` `_manage_context`, `_make_room`, `_notes_turn`; [`kiste_code/config.py`](kiste_code/config.py) `trigger_tokens` |
| **Long notes turn** (Qwen 4: up to ~32k tokens before a compaction) | the reply budget is a profile setting (`max_reply_tokens`, see above); a notes turn cut at the limit is not applied (it could overwrite the notepad with half a text); cut because the window had less room than the budget, it is retried once without the stored reasoning | `kiste_code/config.py` `reply_tokens`; `kiste_code/agent.py` `_notes_turn` |
| **Text instead of the notes call** | the notes turn asks for `notes_write` by name (named `tool_choice`); an endpoint that refuses it (HTTP 400) gets `auto` | `kiste_code/model.py` `OpenAIChatModel.complete`; `kiste_code/agent.py` `_notes_turn` |
| **Commands that hang** (a test whose subprocess waits for output that never comes) | not killed: after `shell_background_s` (180 s) the command keeps running as background process `P<n>`, the model gets the output so far, the log and `proc_logs`/`proc_stop` | [`kiste_code/sandbox.py`](kiste_code/sandbox.py) `Shell._wait`; [`kiste_code/procs.py`](kiste_code/procs.py) `adopt`, `handed_over` |
| **Server serves less context than configured** / request refused for its length | kcode switches to the served window for all budgets, makes room once and sends a smaller request – never the same one again | `kiste_code/agent.py` `_call_recovering`, `use_window` |
| **Streamed tool-call parts without `index`** (some servers) | parts are assigned to the right call without merging two calls | `kiste_code/model.py` `_call_index` |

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
- **Robust against local-model quirks.** Tool calls emitted as text (`<tool_call>` JSON, XML) or reasoning in
  `<think>` tags are normalised; calls from a reply cut off at the token limit are never executed; broken
  arguments are repaired or stored as `{}` so the server does not reject the next request; reasoning is sent
  back in whatever field the server used.

## What kcode deliberately does not do

- **No hard step limits, no shell timeout by default.** Only an observed stall (many steps without any new
  result) stops a run – visibly and resumable. A command that hangs is not killed either: after
  `shell_background_s` (180 s, Hermes' foreground default) it keeps running as a background process and the model
  decides – wait (`proc_logs` with `wait_for="exit"`), read its log, or end it (`proc_stop`).
- **No change of the reasoning effort.** The level the human chose is sent as it is; only a
  `reasoning_effort_map` in the profile (also the human's choice) translates it.
- **No restriction of the model.** It is autonomous like Hermes: normal development work runs without
  questions; only real risks (sudo, force-push, writing outside the project, …) ask the human. Permissions
  come only from the human, never from repository files or tool output.
- **No helper models, no subagents, no skills, no long-term memory tool.** One GPU, one request at a time.
- **No dynamic tool sets, no per-step changes of sampling or reasoning effort** (prefix cache).
- **No automatic commits or pushes.** Changes stay in the working tree; every task has a shadow checkpoint and
  `kcode undo` reverts only what the task wrote, hunk by hunk, keeping human edits.

## Differences to Hermes

`kcode` keeps Hermes' agent loop, tool registry, tool-result storage, approval patterns, MCP client, checkpoints,
project-context files and its prompt_toolkit TUI, and drops everything a local single-GPU coding agent does not
need (gateway, cron, skills, subagents, auxiliary models, provider adapters). The full comparison – adopted,
configurable, deliberately dropped, and why – is in [`docs/hermes-comparison.md`](docs/hermes-comparison.md).

## Status

**Beta, version 0.5.0.** Developed against local reasoning models: Qwen 3.8 27B on vLLM (150k) and Qwen 4 35B-A3B on Strata (262k). The test suite runs
against fake model servers (no GPU needed): `pip install -e '.[dev,tui,mcp,browser]' && python -m pytest -q`.
Linux only. Expect breaking changes before 1.0. See [`CHANGELOG.md`](CHANGELOG.md).

`bench/` contains the synthetic tasks and the A/B runner used during development. The hidden acceptance tests
and reference solutions are not part of this repository; the runner needs them to score a run.

More documentation: [`docs/installation.md`](docs/installation.md), [`docs/mcp.md`](docs/mcp.md), [`docs/tui-screens.md`](docs/tui-screens.md),
[`docs/smoke.md`](docs/smoke.md).

## License

MIT, see [`LICENSE`](LICENSE).
Copyright © 2025 Nous Research (Hermes-Agent, the upstream basis) and © 2026 neyisyavuz-afk (Kiste Code).
Ported parts name their Hermes origin in the source file header.
