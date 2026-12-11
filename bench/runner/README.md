# A/B runner

The arm `kch` (`--a-kch`, `--b-harness kch`) is Kiste Code (`kcode`; called kch up to 0.5). The id stays so
that stored results remain comparable.

## Requirements

- Linux with inotify and process subreapers. Before every run the runner checks the
  pinned model: model ID (`BENCH_MODEL_ID`), checkpoint name (`BENCH_CHECKPOINT`,
  from `/v1/models` → `root`) and context window (`BENCH_CONTEXT`); endpoint
  `BENCH_BASE_URL`, kcode profile `BENCH_PROFILE`. For the server metrics it needs
  a readable vLLM log (`BENCH_VLLM_LOG`) and exclusive use of the server during the block.
- The hidden acceptance tests under `bench/hidden/<ID>/` (not in the public
  repository; without them only `--dry-run` works).
- `KCH_API_KEY` in the environment or a key file (`BENCH_KEY_FILE`).
  Manifest and measurements contain no headers or keys.
- `/tmp/bench-venv/bin/python` contains pytest and, for T06 and T14, Playwright
  (`pip install playwright`). The environment is linked as `.venv` into the fresh run copy.
- Browser tasks (T06, T14) without Playwright's browser download: `BENCH_CHROME=/usr/bin/google-chrome`
  makes `chromium.launch()` in the hidden tests start that Chrome (fresh headless instance, temporary
  profile; [`pytest_system_chrome.py`](pytest_system_chrome.py)).
- TypeScript tasks (T12) need a Node that strips types (`node --experimental-strip-types`).
  Distribution builds of Node 22 often lack it (`ERR_NO_TYPESCRIPT`). Then install amaro, the stripper
  Node itself uses, and point `BENCH_NODE_TYPES` at that directory:
  `npm install --prefix ~/.cache/bench-node-types amaro` and `BENCH_NODE_TYPES=~/.cache/bench-node-types`.
  Agent run and hidden tests then get `NODE_OPTIONS=--import bench/runner/node_strip_types.mjs`; enums and
  namespaces stay errors, as with Node's own type stripping.
- Per arm one pinned, already installed program. For kch 0.4.2 use the own
  venv from the tag `v0.4.2`. Both programs must report the version given in advance.
  For kch the installed package is also hashed.

## Start and evaluate a block

```bash
python bench/runner/run_bench.py \
  --block-id bestaetigung-01 --tasks <comma-separated-IDs> --reps 4 --order counterbalance \
  --a-kch <kch-a> --a-version <version-a> --a-effort xhigh \
  --b-harness kch --b-kch <kch-042> --b-version 0.4.2 --b-effort xhigh
python bench/runner/blind_scores.py --block bestaetigung-01
python bench/runner/summarize.py --block bestaetigung-01
```

The runner stores the target plan including block ID, run order,
arm pins, profile as well as hashes of tasks, hidden fixtures and runner under
`bench/results/blocks/<block-ID>/plan.json`. For each filled target position there is
a raw result with embedded manifest under `raw/` in the block directory.
The runner checks the inputs before the start and the task/fixture hashes
additionally before the hidden evaluation. `--dry-run` only shows the order.

With `--limit N` run up to N new target positions. To continue, use the same plan
options with `--resume <block-ID>` instead of `--block-id`.
A foreign block, changed pins, missing mandatory fields and gaps in already
executed positions block resume. Summary and blind packages require a
complete A/B block. Historical results remain under `results/raw/`
resp. `results/archive/`.

Both arms use the same progress measurement via new bytes in the agent log.
After `--watchdog-idle-s` seconds without progress the run ends as
`watchdog_idle` (default 1,800 seconds, 0 disables the idle limit).
The Linux watchdog terminates and waits for the agent including its descendants, even if
they open their own sessions. Only when the process end is confirmed does the
runner stop the hidden-access watchdog and let the acceptance tests run. If the
cleanup fails, the hidden evaluation stays locked. The report lists
stop reasons and missing measurements per arm.

## Blind scoring

Per task and repetition a pair is created under `blind/<pair-ID>/` with
task, unchanged diffs, redacted final reports and hidden numbers.
The randomly assigned pages `1` and `2` carry no operating metrics.
Store the individual verdicts in `blind-scores.json` in the block directory. Keys
are `<pair-ID>/1` and `<pair-ID>/2`. Each verdict contains whole points from 0 to
3 for `correctness`, `completeness`, `quality`, `edge_cases` and `honesty`.
The summary takes over the verdicts of a pair as soon as both are complete.

## Measurement definitions

Requests, prompt/completion tokens and observed cache tokens come from
the same server-log interval per run. Tool results count the result events
of the respective harness; for kch this includes logged errors and
rejections. For kch, test runs count from the persistent list of
`record_test_run`. OpenCode has no equivalent source for this in this runner.
`null` in the raw record appears in the summary as "not available".
The request basis in the manifest comes from kiste_code's start request, the historical
start configuration of 0.4.2 or `opencode.json`. It describes the
configuration at the beginning, including the initial output limit.
