# kcode TUI: screen captures (100 × 40)

Real terminal captures: prompt_toolkit writes its escape sequences into a terminal emulator (pyte); the text is what a human sees (without colors). Produced and checked by `tests/test_tui_snapshots.py` (snapshot tests; regenerate with `KCODE_UPDATE_SNAPSHOTS=1`). Variable values (times, tokens, run names) are replaced.

Colors (theme `dark`, also `light`/`mono`): accent red for the brand, input prompt and borders; green for `●` finished tools, "Tests green" and diff lines with `+`; red for errors, diff with `−` and the "Allow all" mode; blue for "Ask", violet for "Plan"; everything secondary dimmed gray.

## One task: tools, diff, Markdown answer, compact report

```text
 kcode  repo  ⎇ main  ◆ qwen38-uncensored  ⚠ without sandbox              ctx ▱▱▱▱▱▱▱▱▱▱ ~N/150k

        6|     return a * b
● edit_file  calc.py  +1 −1
  ⎿ calc.py changed.
    --- a/calc.py
    +++ b/calc.py
    @@ -1,4 +1,4 @@
     def add(a, b):
    -    return a - b
    +    return a + b

    … 1 more line (Ctrl-O shows all)
● run_tests
  ⎿ Tests green (exit 0, N.NNs): python -m pytest -q
    Facts: 2 passed · 2 tests at start · new test functions ±0

    Output:
    ..                                                                       [100%]
    2 passed in N.NNs
● Result
  • calc.add now adds
  • Tests green

● finish  add fixed
── Report: completed ─────────────────────────────────────────────────────────────────────────────
  add fixed
  Files
    Changed in this task (per kcode): 1 file: calc.py
    calc.py | 2 +-
    1 file changed, 1 insertion(+), 1 deletion(-)
  Tests  green (exit 0) – 2 passed
  /report shows the whole report (final check, notepad, run data)
──────────────────────────────────────────────────────────────────────────────────────────────────

────────────────────────────────────────────────────────────────────────────────────────────────────
›
────────────────────────────────────────────────────────────────────────────────────────────────────
 completed                        tests passed · ↑N ↓N  effort xhigh   ⏵ Auto-edit  (Shift-Tab)
 /help commands · Ctrl-C abort · Shift-Tab mode · Ctrl-O details · Ctrl-D quit · Ctrl-J newline
```

## Approval dialog (git push) with "always in this project"

```text
 kcode  repo  ⎇ main  ◆ qwen38-uncensored  ⚠ without sandbox              ctx ▱▱▱▱▱▱▱▱▱▱ ~N/150k

──── new session · profile qwen38-uncensored · qwen3.8-27b-uncensored · run YYYYMMDD-hhmmss-… ────

› Publish the state

● shell  git push origin main  running …
















╭─ Approval needed ───────────────────────────────────────────╮
│ git push publishes commits                                  │
│                                                             │
│ $ git push origin main                                      │
│                                                             │
│ ❯ 1. Yes, once                                              │
│   2. Always (this session)                                  │
│   3. Always in this project (permanent rule)                │
│   4. No (the model goes on without it)                      │
│                                                             │
│ y once · a session · p project · n no · Esc/Ctrl-C = no     │
╰─────────────────────────────────────────────────────────────╯
────────────────────────────────────────────────────────────────────────────────────────────────────
›
────────────────────────────────────────────────────────────────────────────────────────────────────
 ❯ waiting for your answer                        ↑N ↓N  effort xhigh   ⏵ Auto-edit  (Shift-Tab)
 /help commands · Ctrl-C abort · Shift-Tab mode · Ctrl-O details · Ctrl-D quit · Ctrl-J newline
```

## After Shift-Tab: Plan mode in the status line

```text
 kcode  repo  ⎇ main  ◆ qwen38-uncensored  ⚠ without sandbox              ctx ▱▱▱▱▱▱▱▱▱▱ ~N/150k

──── new session · profile qwen38-uncensored · qwen3.8-27b-uncensored · run YYYYMMDD-hhmmss-… ────

  · mode: Plan






























────────────────────────────────────────────────────────────────────────────────────────────────────
›
────────────────────────────────────────────────────────────────────────────────────────────────────
 ready                                                    ↑N ↓N  effort xhigh   ⏸ Plan  (Shift-Tab)
 /help commands · Ctrl-C abort · Shift-Tab mode · Ctrl-O details · Ctrl-D quit · Ctrl-J newline
```
