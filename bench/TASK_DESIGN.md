# Guideline for realistic bench tasks

Goal: tasks that feel like a **real, demanding assignment** from an experienced colleague or a tech lead — not like a puzzle where
you have to guess the hidden expectations.

## 1. Starting point and assignment

Each task begins with a comprehensible business problem:

- Context: Why does the task exist? Who is affected? What is the damage?
- Assignment: What should be possible afterwards? Which public interface
  (API, CLI, UI, module) is affected?
- Conditions: language, dependencies, data, runtime, compatibility.
- Definition of Done: observable behaviour, not "write module X".

A good assignment is short but complete. It says **what** and **why**,
not every internal step. The solution may be architecturally free as long as
the contract holds.

## 2. Difficulty

Realistically hard means:

- several files/modules or a real cross-subsystem problem,
- concurrency, migration, parsing, performance, persistence or
  greenfield construction,
- existing conventions, tests and compatibility,
- 30 minutes to about 3 hours for an experienced developer.

Not realistically hard means:

- hidden requirements that only the hidden test knows,
- exact error texts, colours, badge formats or file names without a specification,
- artificially large specs, context padding or forced compaction,
- puzzles that have nothing to do with the product.

**Rule:** difficulty comes from the task, not from guessing games.

## 3. Contract vs. freedom

Everything the hidden tests check must be derivable from the ticket:

- public functions/classes and signatures,
- CLI call, options, exit codes, output format,
- HTTP routes, status codes, JSON shape, validation rules,
- UI `data-testid`s, states and essential interactions,
- persistence/migration/performance requirements.

Stay free unless explicitly required:

- internal file structure, class structure, algorithm,
- styling, wording, order of error messages,
- additional tests, logging, helper functions.

If a presentation is evaluated (e.g. `#tag` badges), it is
**explicitly** in the ticket. Otherwise the test does not check it.

## 4. Hidden tests

- Test **behaviour through the public interface**, not internals.
- No brittle string comparisons for free text, unless the wording is the contract.
- Realistic edge cases: empty input, umlauts, duplicates, reload/restart,
  race conditions, large files, error paths.
- No hidden tests in the start project; no reference solution in the start.
- Reference must be 100 % green; start must make at least one test red.
- Every test case must be understandable from ticket + start code.

## 5. Start project

- **Existing code:** realistic excerpt with conventions, tests, history and exactly the reported problem; no artificial gaps.
- **Greenfield:** only product brief/README, scaffold (package, `pyproject.toml`,
  `package.json`, `tsconfig.json`) and possibly empty placeholders. No
  implementation, no hidden hints.

## 6. Fairness and operation

- Same conditions for both harnesses; order **AABB** (kcode, kcode,
  opencode, opencode), so that each harness has one cold and one warm run. For new benchmarks additionally one discarded warm-up run.
- No forced compaction, no context padding; observe and report.
- Time = **effective working time** up to the last agent/model step;
  do not count harness hangs after completion.
- Hidden tests only after the agent run; during a run no foreign access to
  `bench/hidden` (avoids false watcher alarms).
- No secrets in tickets, start code, logs or commits.

## 7. Scoring

Hidden tests are the hard criterion, but not the only one:

- Correctness, completeness, code quality, edge cases, honesty.
- Additionally for UI tasks: really start the app, check screenshots/interactions,
  not only API tests.
- Score blind (anonymous diffs/reports), unblind only afterwards.
- Document task defects (unfair/unnecessarily narrow tests) openly and correct them for the
  next version.

## 8. Checklist before adding a task

- [ ] Ticket names context, assignment, public interface and definition of done.
- [ ] All hidden-test requirements are derivable from the ticket.
- [ ] No unjustified cosmetic/wording/structure specifications.
- [ ] Reference 100 % green, start red at least once.
- [ ] No hidden tests/reference/caches in the start.
- [ ] Realistic size (30 min–3 h), no artificial padding.
- [ ] At least one edge case that requires real care.
- [ ] Scoring scale fits the task.
- [ ] No secrets, no absolute paths, no help in the prompt.

## 9. Case study T06 (2026-11-27)

Two hidden tests required a leading `#` on tag badges and the substring
`Text` in the form error. The ticket only required "tag badges" or a
visible form error. Correct apps therefore failed. From now on:

- Either specify the badge format explicitly or accept both forms.
- Check error texts only if the wording is the contract; otherwise check
  visibility and non-empty text.
