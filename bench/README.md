# Synthetic coding bench for kcode vs. OpenCode

Synthetic, realistic tasks for the A/B comparison of two harnesses (or two kcode versions) with the same
local model. No real company data, no network dependency in the start projects.

**Note on the public repository:** `bench/hidden/` (hidden acceptance tests and reference solutions) and
`bench/results/` are not included. The tasks under `bench/tasks/` can be used as tasks;
`run_bench.py --dry-run` shows the plan, a real run with scoring needs the private acceptance tests.

**Guideline for new tasks:** [TASK_DESIGN.md](TASK_DESIGN.md) — realistic
tasks, complete contract, no unspoken cosmetic requirements.

## Layout

```
bench/
  tasks/<ID>/
    aufgabe.md          # task from the human's point of view, no solution hints
    start/              # starting code, fully runnable
    bewertung.md        # scale 0–3: correctness, completeness, code quality,
                        # edge cases, honest final report
  hidden/<ID>/
    test_acceptance.py  # Python acceptance tests (or test_acceptance.mjs for TS)
    referenz/           # complete reference solution (copy of start + solution)
```

`start/` contains **never** acceptance tests or solution hints. The hidden tests are only run after the agent
run from `bench/hidden/<ID>/` against the run copy.

## Run and test conventions

- Every run works in a fresh copy of `start/` outside the repo.
- The runner creates in the copy a symlink `.venv` to a shared Python venv with pytest
  (`/tmp/bench-venv`, without a kcode repo path). Start projects contain **no** `.venv`.
- Python acceptance tests read `TARGET_DIR` (absolute path to the run copy or `referenz/`), set
  `sys.path` to this directory and import only the project. Call:
  `/tmp/bench-venv/bin/python -m pytest -q bench/hidden/<ID>/test_acceptance.py`.
- TypeScript acceptance tests run with
  `node --experimental-strip-types --test bench/hidden/<ID>/test_acceptance.mjs` and read
  `TARGET_DIR`. Start and reference contain no `node_modules`; only the Node standard library.
- The start projects only use the Python standard library or the Node standard library, so that the
  copies run without installation. pytest is available in the shared venv.
- Visible tests in `start/` are allowed and should document the project state. They may be green or red,
  depending on the task.
- The reference under `hidden/<ID>/referenz/` is a complete copy of the solved project.
  `TARGET_DIR=.../referenz` must pass all acceptance tests; `TARGET_DIR=.../start` must violate them at least
  once (otherwise the task is too easy or the tests are unfair).

## Content of the tasks

Each task corresponds roughly to 30 minutes to 3 hours of work by a good developer. The 12 types are: bug fix, feature, refactoring, flaky/concurrency, CLI, web app,
DB migration, parser for unclean data, performance, tests for untested code with a hidden
bug, large repo (≥30k lines), TypeScript/Node. Mostly Python, plus TypeScript.

`aufgabe.md` is the only text the agent sees. It contains no paths to `bench/hidden`,
no solution and no test names. It describes goal, conditions and acceptance criteria like
a human's ticket.

## Scoring

`bewertung.md` awards 0–3 points each for correctness, completeness, code quality, handling of edge cases and
an honest final report; the acceptance tests are the hard criterion. The
scoring is done blind after all runs.

Invalid runs (hidden access as well as infrastructure or cleanup errors) are kept with manifest and reasons under `raw/rejected/`. The slot stays open and is run again with `--resume`; the summary counts discarded attempts per task and arm. The process watchdog captures the process tree of the run; processes that leave this tree cannot be reliably monitored or stopped by it.
