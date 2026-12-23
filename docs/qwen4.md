# Qwen 4 35B-A3B: the tested profile

Qwen 4 35B-A3B is a mixture-of-experts model with ~35B parameters, of which ~3B are active per token; it is a
reasoning model with native tool calling. `kcode` is tested with it as its main profile (`qwen4` in
[`kcode.example.toml`](../kcode.example.toml)).

**License.** Qwen 4 35B-A3B is released under the **Apache License 2.0** (no separate Qwen community license, no
commercial-use restriction in the license text), see the
[model card](https://huggingface.co/Qwen/Qwen4-35B-A3B) and its
[LICENSE](https://huggingface.co/Qwen/Qwen4-35B-A3B/blob/main/LICENSE). `kcode` does not ship the model; you download
it yourself under its license.

## Serving recipe (tested: one RTX 3090 Ti, 24 GB, host with 128 GB RAM)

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

## Profile values and why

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

## Context size

262k is possible on one 24 GB card (see the table above), but coding tasks rarely need it.
At 131k the context is rebuilt more often; measured on two long tasks (one run each, see below) with no loss:
T13 solved at both sizes (215 s with one compaction vs. 320 s with none), T15 21/22 vs. 19/22 hidden tests
(590 s with three compactions vs. 385 s with none). Every notes turn wrote its notes (1.5–2.3k tokens, 19–24 s).
The largest prompt of any task at 262k was 153k tokens. So: 262k if it fits (no compaction for tasks of this
size), 131k is enough; the sample is too small to claim one is better.

## Measured with kcode

One run per task, 2026-12-11. Hardware: one RTX 3090 Ti (24 GB), Ryzen 9 5900X, 128 GB RAM. `kcode` 0.5.0,
profile `qwen4` above (262k, `max_reply_tokens = 41000`, reasoning effort `high`, sandbox on), Qwen 4 35B-A3B
UD-IQ4_XS on Strata. Tasks: the 18 tasks of [`bench/tasks`](../bench/tasks) that can be scored here (T06 and T12 could not be scored on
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
T06; type stripping with amaro for a Node build without it for T12, see [`bench/runner/README.md`](../bench/runner/README.md)),
one run each: T06 web notes solved 9/9 (375 s, 54 requests, largest prompt 81k), T12 TypeScript CLI solved 21/21
(140 s, 20 requests, 47k).

## Spread over three runs (four long tasks)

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
