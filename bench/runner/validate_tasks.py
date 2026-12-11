#!/usr/bin/env python3
"""Validate every task: layout, no hidden tests in start, reference green, start red."""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

if __package__:
    from .run_bench import hidden_env
else:
    from run_bench import hidden_env

ROOT = Path(__file__).resolve().parents[2]
BENCH = ROOT / 'bench'
KCH_PY = Path('/tmp/bench-venv/bin/python')
TASKS = ['T01-bugfix-billing', 'T02-feature-workflow', 'T03-refactor-ingest',
         'T04-flaky-queue', 'T05-cli-csv', 'T06-web-notes',
         'T07-db-migration', 'T08-parser-contacts', 'T09-perf-events',
         'T10-tests-ledger', 'T11-bigrepo-routing', 'T12-ts-tasklog']


def run_test(task, target):
    hidden = BENCH / 'hidden' / task
    py = hidden / 'test_acceptance.py'
    js = hidden / 'test_acceptance.mjs'
    env = dict(os.environ, **hidden_env(), TARGET_DIR=str(target))
    if py.is_file():
        cmd = [str(KCH_PY), '-m', 'pytest', '-q', str(py)]
    elif js.is_file():
        cmd = ['node', '--experimental-strip-types', '--test', str(js)]
    else:
        return {'rc': 2, 'passed': 0, 'failed': 1, 'total': 1, 'out': 'no acceptance tests'}
    p = subprocess.run(cmd, cwd=str(ROOT), env=env, capture_output=True, text=True)
    out = (p.stdout or '') + (p.stderr or '')
    passed = failed = 0
    for pat in (r'(\d+)\s+passed', r'^# pass (\d+)'):
        for m in re.finditer(pat, out, re.M):
            passed = max(passed, int(m.group(1)))
    for pat in (r'(\d+)\s+failed', r'^# fail (\d+)'):
        for m in re.finditer(pat, out, re.M):
            failed = max(failed, int(m.group(1)))
    for m in re.finditer(r'(\d+)\s+errors?', out):
        failed += int(m.group(1))
    if not passed and not failed:
        failed = 1 if p.returncode else 0
        passed = 0 if p.returncode else 1
    return {'rc': p.returncode, 'passed': passed, 'failed': failed,
            'total': passed + failed, 'out': out[-3000:]}


def main():
    failures = []
    lines = []
    for task in TASKS:
        td = BENCH / 'tasks' / task
        hd = BENCH / 'hidden' / task
        problems = []
        for rel in ('aufgabe.md', 'bewertung.md', 'start'):
            if not (td / rel).exists():
                problems.append(f'missing {rel}')
        if not (hd / 'referenz').is_dir():
            problems.append('missing referenz')
        if not ((hd / 'test_acceptance.py').is_file() or (hd / 'test_acceptance.mjs').is_file()):
            problems.append('missing test_acceptance')
        if (td / 'aufgabe.md').is_file():
            text = (td / 'aufgabe.md').read_text(encoding='utf-8', errors='replace')
            for needle in ('bench/hidden', 'TARGET_DIR', 'referenz/', '/home/'):
                if needle in text:
                    problems.append(f'aufgabe.md contains {needle!r}')
        if (td / 'start').is_dir():
            for p in (td / 'start').rglob('test_acceptance*'):
                problems.append(f'hidden test in start: {p.relative_to(td)}')
        if problems:
            failures.append((task, problems))
            print(f'{task}: LAYOUT FAIL {problems}', file=sys.stderr)
            continue
        ref = run_test(task, hd / 'referenz')
        start = run_test(task, td / 'start')
        ok_ref = ref['rc'] == 0 and ref['failed'] == 0 and ref['passed'] > 0
        ok_start = start['rc'] != 0 or start['failed'] > 0
        if not ok_ref:
            problems.append(f'referenz not green ({ref["passed"]}/{ref["total"]})')
        if not ok_start:
            problems.append(f'start passes all tests ({start["passed"]}/{start["total"]})')
        lines.append({'task': task, 'reference': {k: ref[k] for k in ('rc', 'passed', 'failed', 'total')},
                      'start': {k: start[k] for k in ('rc', 'passed', 'failed', 'total')}})
        print(f'{task}: referenz {ref["passed"]}/{ref["total"]} rc={ref["rc"]}; '
              f'start {start["passed"]}/{start["total"]} rc={start["rc"]}', flush=True)
        if problems:
            failures.append((task, problems))
    Path('/tmp/bench-validate').mkdir(parents=True, exist_ok=True)
    Path('/tmp/bench-validate/results.json').write_text(json.dumps(lines, indent=2) + '\n', encoding='utf-8')
    if failures:
        print('\nFAILURES:', file=sys.stderr)
        for task, problems in failures:
            print(f'  {task}: {problems}', file=sys.stderr)
        return 1
    print('\nall tasks valid')
    return 0


if __name__ == '__main__':
    sys.exit(main())
