"""Facts at the right time (H1, H2, H5 of the review for small models): numbers and structure kcode
can read deterministically, put into the answers where the model needs them – never a rule, never a refusal.

* Test facts (H1): one test truth. A test run counts whether it came through ``run_tests`` or through the
  shell (pytest, npm/pnpm/yarn test, go test, cargo test or the project's test command – and only with a
  summary line kcode can read). The counts, the failed test ids with their first cause, the number of tests
  at the session's start (pytest ``--collect-only``) and the test functions this task added (AST).
* Edit facts (H5): after an edit of a Python file, what its AST says now and did not say before (a function
  or test defined twice in one scope: the first definition never runs) and, if ruff is installed, new
  undefined names / redefinitions (F821/F811).
* Outlines (H2, H4): the symbols of a file with their lines, instead of echoing its content.
"""
from __future__ import annotations

import ast
import re
import shutil
import subprocess
from pathlib import Path
from typing import Callable, Optional

TEST_FILE = re.compile(r'(^|/)(test_[^/]*|[^/]*_test|[^/]*\.(test|spec)\.[cm]?[jt]sx?)$|(^|/)(tests?|__tests__)/|_test\.go$')
FAILED_SHOWN = 30  # failed ids named in one answer; the count is always exact

# ---- test runs ----------------------------------------------------------------------------------
# A shell command that runs tests: the runner, wherever it stands in the command (``cd x && pytest -q``).
# Only at the start of a part of the command (^, ;, &&, ||, |, a subshell), after variables and wrappers such as
# ``uv run``/``timeout 60``: ``grep -rn pytest docs/`` runs no tests.
_RUNNER = re.compile(r'(?:^|[;&|(])\s*(?:[A-Za-z_]\w*=\S*\s+)*'
                     r'(?:(?:timeout\s+(?:-\S+\s+)*\S+|time|nice|env|exec|(?:uv|poetry|pipenv|pdm|hatch|rye)\s+run)\s+)*'
                     r'(?:(?:\S*/)?(?:py\.test|pytest|vitest|jest)(?=\s|$|[;&|)])'
                     r'|(?:\S*/)?python[\d.]*\s+(?:-[A-Za-ln-z]\S*\s+(?:[^-\s;&|]\S*\s+)?)*-m\s+(?:pytest|unittest)\b'
                     r'|(?:npm|pnpm|yarn)\s+(?:run\s+)?test\b|go\s+test\b|cargo\s+test\b'
                     r'|npx\s+(?:-\S+\s+)*(?:vitest|jest)\b|(?:pnpm|yarn)\s+(?:exec\s+|dlx\s+)?(?:vitest|jest)\b'
                     r'|node\s+(?:-\S+\s+)*--test\b|make\s+(?:-\S+\s+)*test\b|tox(?=\s|$|[;&|)]))')
_PYTEST_LINE = re.compile(r'\b\d+ (passed|failed|errors?|skipped|deselected|xfailed|xpassed)\b|\bno tests ran\b')
_PYTEST_TIME = re.compile(r'\bin [\d.]+s\b')
_COUNT = re.compile(r'(\d+)\s+(passed|failed|skipped|errors?|xfailed|xpassed|deselected|passing|failing|pending|'
                    r'ignored|total|todo)\b', re.I)
_KEY = {'passing': 'passed', 'failing': 'failed', 'pending': 'skipped', 'ignored': 'skipped', 'todo': 'skipped',
        'error': 'errors', 'errors': 'errors'}
_CARGO = re.compile(r'^test result: \w+\. (\d+) passed; (\d+) failed; (\d+) ignored', re.M)
_JEST = re.compile(r'^\s*Tests:\s+(.+?)\s*$', re.M)
_VITEST = re.compile(r'^\s*Tests\s+(.+?\(\d+\))\s*$', re.M)
_MOCHA = re.compile(r'^\s+(\d+) (passing|failing|pending)\b', re.M)
_TAP = re.compile(r'^# (pass|fail|skipped|todo) (\d+)\s*$', re.M)
_UNITTEST_RAN = re.compile(r'^Ran (\d+) tests? in [\d.]+s\s*\n+\s*(OK|FAILED)(?: \(([^)]*)\))?', re.M)
_GO_PKG = re.compile(r'^(ok|FAIL|---)\s+\S+', re.M)
_GO_TEST = re.compile(r'^\s*--- (PASS|FAIL|SKIP): (\S+)', re.M)
_PYTEST_DOTS = re.compile(r'^(?:\S+\.py )?([.FEsxX]+) +\[ *(\d+)%\]$', re.M)  # its progress lines
_DOTS = {'.': 'passed', 'F': 'failed', 'E': 'errors', 's': 'skipped', 'x': 'xfailed', 'X': 'xpassed'}


def is_test_command(command: str, configured: str = '') -> bool:
    """A shell command that runs the project's tests (the configured/detected test command or a known runner)."""
    text, own = command.strip(), (configured or '').strip()
    return bool(own) and (text == own or text.startswith(own + ' ')) or bool(_RUNNER.search(text))


def runner_args(command: str) -> str:
    """What follows the runner in its part of a shell command (where test selectors stand; not ``| tail -5``)."""
    match = None
    for match in _RUNNER.finditer(command):
        pass
    return re.split(r'[;&|)]', command[match.end():], maxsplit=1)[0] if match else command


_CARGO_VALUE = {'-p', '--package', '-j', '--jobs', '--features', '-F', '--target', '--manifest-path', '--profile',
                '--color', '--message-format', '--target-dir', '--exclude', '-Z', '--config', '--test-threads',
                '--test', '--bin', '--example', '--bench', '--format', '--skip', '--logfile'}


def cargo_filter(command: str) -> bool:
    """``cargo test name`` / ``cargo test -- name``: a positional filter picks tests (a part, not the whole)."""
    match = None
    for match in _RUNNER.finditer(command):
        pass
    if not match or not re.search(r'cargo\s+test$', match.group(0)):
        return False
    rest = runner_args(command).split()
    skip = False
    for word in rest:
        if skip:
            skip = False
        elif word == '--':
            continue
        elif word.startswith('-'):
            skip = word in _CARGO_VALUE
        else:
            return True
    return False


_CD = re.compile(r'(?:^|[;&|(]\s*)cd(?:\s|$)')


def cd_before_runner(command: str) -> bool:
    """``cd sub && pytest``: the runner starts in another directory (a part of the tests, not the whole)."""
    match = None
    for match in _RUNNER.finditer(command):
        break
    return bool(match) and bool(_CD.search(command[:match.start() + 1]))


def _add(counts: dict, key: str, value: int) -> None:
    key = _KEY.get(key.lower(), key.lower())
    if key in ('deselected', 'total'):
        counts[key] = counts.get(key, 0) + value
    elif key in ('passed', 'failed', 'skipped', 'errors', 'xfailed', 'xpassed'):
        counts[key] = counts.get(key, 0) + value


def parse_counts(output: str) -> dict:
    """The counts of a test run from its summary line(s); {} = no summary kcode can read (then nothing is
    recorded for a shell command). pytest, cargo, jest, vitest, mocha, node --test (TAP), go test."""
    tail = output[-20000:]
    lines = tail.splitlines()
    counts: dict = {}
    for line in reversed(lines[-60:]):  # pytest: "1 failed, 2 passed in 0.12s" (with or without =====)
        if _PYTEST_LINE.search(line) and _PYTEST_TIME.search(line):
            for n, key in _COUNT.findall(line):
                _add(counts, key, int(n))
            if 'no tests ran' in line:
                counts.setdefault('passed', 0)
            return counts
    found = _UNITTEST_RAN.findall(tail)
    if found:  # python -m unittest: "Ran 5 tests in 0.01s" + "OK (skipped=1)" / "FAILED (failures=1, errors=1)"
        for ran, _state, detail in found:
            parts = dict((k.strip(), int(v)) for k, v in re.findall(r'([\w ]+)=(\d+)', detail or ''))
            failed, errors = parts.get('failures', 0), parts.get('errors', 0)
            skipped = parts.get('skipped', 0)
            xfailed, xpassed = parts.get('expected failures', 0), parts.get('unexpected successes', 0)
            _add(counts, 'passed', int(ran) - failed - errors - skipped - xfailed - xpassed)
            for key, value in (('failed', failed), ('errors', errors), ('skipped', skipped), ('xfailed', xfailed),
                               ('xpassed', xpassed)):
                if value:
                    _add(counts, key, value)
        return counts
    found = _CARGO.findall(tail)
    if found:
        for passed, failed, ignored in found:
            _add(counts, 'passed', int(passed))
            _add(counts, 'failed', int(failed))
            _add(counts, 'skipped', int(ignored))
        return counts
    for rx in (_JEST, _VITEST):
        found = rx.findall(tail)
        if found:
            for n, key in _COUNT.findall(found[-1]):
                _add(counts, key, int(n))
            if counts:
                return counts
    found = _MOCHA.findall(tail)
    if found:
        for n, key in found:
            _add(counts, key, int(n))
        return counts
    found = _TAP.findall(tail)
    if found:
        for key, n in found:
            _add(counts, {'pass': 'passed', 'fail': 'failed'}.get(key, 'skipped'), int(n))
        return counts
    tests = _GO_TEST.findall(tail)
    if tests:
        for state, _name in tests:
            _add(counts, {'PASS': 'passed', 'FAIL': 'failed'}.get(state, 'skipped'), 1)
        return counts
    packages = [m.group(1) for m in _GO_PKG.finditer(tail) if m.group(1) != '---']
    if packages:
        counts['pakete_ok'] = packages.count('ok')
        counts['pakete_fail'] = packages.count('FAIL')
        return counts
    dots = _PYTEST_DOTS.findall(tail)  # ``-q`` twice (once in the test command, once more): no summary line at all
    if dots and dots[-1][1] == '100':
        for mark in ''.join(marks for marks, _percent in dots):
            _add(counts, _DOTS[mark], 1)
    return counts


_SUMMARY_03 = re.compile(r'passed|failed|error|ok\b|FAIL|PASS')


def read_run(output: str) -> tuple[dict, str]:
    """The one reading of a test run's output: (counts, summary). The summary is the counts as text; without counts
    (a runner kcode cannot read) the runner's own last summary line."""
    counts = parse_counts(output)
    if counts:
        return counts, counts_text(counts)
    lines = output.rstrip().splitlines()
    return {}, next((l for l in reversed(lines[-40:]) if _SUMMARY_03.search(l)), '').strip()[:200]


# pytest's own words for a call it cannot run (exit 4); a conftest.py that cannot be imported also ends with 4, but that
# is the project's fault and stays red.
_WRONG_CALL = re.compile(r'^ERROR: (?:usage: |file or directory not found: |not found: |Wrong expression )', re.M)


def wrong_call(output: str, counts: dict) -> bool:
    """pytest refused the call (unknown option, a file or test that does not exist): no test ran, so it is no test run
    and says nothing about the code."""
    return not any(counts.values()) and bool(_WRONG_CALL.search(output[-20000:]))


def counts_red(counts: dict) -> bool:
    """The summary line shows failed tests or errors (whatever the shell's exit code says)."""
    return any(counts.get(k, 0) > 0 for k in ('failed', 'errors', 'pakete_fail'))


def run_status(exit_code: int, counts: dict, interrupted: bool = False, timed_out: bool = False) -> str:
    """The one state of a test run: gruen only with a readable summary that shows tests ran and none failed; a red
    summary is rot whatever the exit code says; exit 0 without a readable summary (or with nothing run) is unbekannt,
    and so is pytest's exit 5 (it found no tests: nothing failed)."""
    if interrupted:
        return 'abgebrochen'
    if timed_out:
        return 'zeitlimit'
    ran = sum(counts.get(k, 0) for k in ('passed', 'xfailed', 'xpassed', 'pakete_ok'))
    if counts_red(counts) or exit_code != 0 and not (exit_code == 5 and counts and not ran):
        return 'rot'
    return 'gruen' if ran > 0 else 'unbekannt'


STATUS_TEXT = {'gruen': 'green', 'rot': 'red', 'abgebrochen': 'interrupted (Ctrl-C)', 'zeitlimit': 'time limit',
               'unbekannt': 'result unverified (no readable summary or no test ran)'}


def counts_text(counts: dict) -> str:
    """'45 passed, 1 failed, 2 skipped' (go without -v: '3 packages ok, 1 package FAIL')."""
    if 'pakete_ok' in counts:
        fail = counts.get('pakete_fail', 0)
        return f'{counts["pakete_ok"]} packages ok' + (f', {fail} package{"s" if fail != 1 else ""} FAIL' if fail else '')
    order = ('passed', 'failed', 'errors', 'skipped', 'xfailed', 'xpassed', 'deselected')
    return ', '.join(f'{counts[k]} {k}' for k in order if counts.get(k)) or '0 tests'


_PYTEST_FAILED = re.compile(r'^(FAILED|ERROR) (\S+)(?: - (.*))?$', re.M)
_JEST_FAILED = re.compile(r'^\s*● (?!Test suite failed)(.+?)\s*$', re.M)
_CARGO_FAILED = re.compile(r'^---- (\S+) stdout ----\n(?:.*\n)*?.*panicked at [^\n]*\n([^\n]+)', re.M)


def parse_failures(output: str) -> list[tuple[str, str]]:
    """(test id, first cause) of the failed tests; the cause is the runner's own first line about it."""
    tail = output[-200000:]
    found = [(m.group(2), (m.group(3) or '').strip()) for m in _PYTEST_FAILED.finditer(tail)]
    if found:
        return found
    heads = list(_UNITTEST_HEAD.finditer(tail))
    if heads:  # unittest: "FAIL: test_add (test_c.T.test_add)" + traceback ending in the exception line
        out = []
        for i, m in enumerate(heads):
            end = heads[i + 1].start() if i + 1 < len(heads) else len(tail)
            body = [l for l in tail[m.end():end].splitlines() if l.strip() and not re.match(r'^-{50,}$|^Ran \d+ ', l)]
            cause = next((l.strip() for l in reversed(body) if not l.startswith((' ', '\t'))
                          and not l.startswith(_TRACEBACK) and l.strip() not in ('OK', 'FAILED')
                          and not l.startswith('FAILED (')), '')
            out.append((m.group(2).strip(), cause))
        return out
    found = [(m.group(1), m.group(2).strip()) for m in _CARGO_FAILED.finditer(tail)]
    if found:
        return found
    found = [(name, '') for state, name in _GO_TEST.findall(tail) if state == 'FAIL']
    if found:
        return found
    return [(m.group(1), '') for m in _JEST_FAILED.finditer(tail)]


def failures_text(failures: list[tuple[str, str]], where: Optional[dict] = None) -> str:
    """The failed tests, each with its first cause and (failure_facts) where it failed: ``where`` = id -> file:line."""
    shown = failures[:FAILED_SHOWN]
    where = where or {}
    lines = [f'- {ident}' + (f' @ {where[ident]}' if ident in where else '')
             + (f' – {cause[:240]}' + ('…[cause cut at 240 chars; raw output below]' if len(cause) > 240 else '')
                if cause else '')
             for ident, cause in shown]
    more = len(failures) - len(shown)
    return (f'Failed ({len(failures)}):\n' + '\n'.join(lines)
            + (f'\n… {more} more (raw output below)' if more > 0 else ''))


# ---- where a test failed / a program raised (failure_facts, shell_facts) ------------------------------------
_SECTION = re.compile(r'^_{3,} (.+?) _{3,}$', re.M)
_PYTEST_LOC = re.compile(r'^([^\s:]+\.py):(\d+): ', re.M)
_PY_FRAME = re.compile(r'^\s*File "([^"]+)", line (\d+)(?:, in (\S+))?', re.M)
_UNITTEST_HEAD = re.compile(r'^={50,}\n(FAIL|ERROR): (.+)\n-{50,}\n', re.M)
_ENV_PARTS = ('site-packages', 'dist-packages', '.venv', 'venv', 'node_modules', '__pycache__')


def repo_path(path: str, repo: Optional[Path]) -> Optional[str]:
    """``path`` as a path inside the repository (not in an environment such as .venv/site-packages), else None."""
    if not path or path.startswith('<'):
        return None
    p = Path(path)
    if p.is_absolute():
        if repo is None:
            return None
        try:
            p = p.resolve().relative_to(Path(repo).resolve())
        except (ValueError, OSError):
            return None
    if any(part in _ENV_PARTS for part in p.parts) or p.parts[:1] == ('..',):
        return None
    return p.as_posix()


def _innermost(text: str, repo: Optional[Path]) -> str:
    """The last repository location in a failure section or traceback: 'file:line'."""
    found = ''
    for m in _PYTEST_LOC.finditer(text):
        rel = repo_path(m.group(1), repo)
        if rel:
            found = f'{rel}:{m.group(2)}'
    for m in _PY_FRAME.finditer(text):
        rel = repo_path(m.group(1), repo)
        if rel:
            found = f'{rel}:{m.group(2)}'
    return found


def failure_locations(output: str, failures: list, repo: Optional[Path] = None) -> dict[str, str]:
    """Test id -> 'file:line' of the assertion or the innermost repository frame (pytest sections, unittest)."""
    tail = output[-400000:]
    sections: dict[str, str] = {}
    marks = list(_SECTION.finditer(tail))
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(tail)
        title = m.group(1).strip()
        for prefix in ('ERROR collecting ', 'ERROR at setup of ', 'ERROR at teardown of '):
            title = title.removeprefix(prefix)
        sections.setdefault(title, tail[m.end():end])
    heads = list(_UNITTEST_HEAD.finditer(tail))
    for i, m in enumerate(heads):
        end = heads[i + 1].start() if i + 1 < len(heads) else len(tail)
        sections.setdefault(m.group(2).strip(), tail[m.end():end])
    out = {}
    for ident, _cause in failures:
        ident = str(ident)
        name = ident.split('::', 1)[1].replace('::', '.') if '::' in ident else ident
        text = sections.get(name) or sections.get(ident)
        if text is None and '::' in ident:  # a class method: pytest titles it Class.test
            text = next((v for k, v in sections.items() if k.endswith('.' + name.rsplit('.', 1)[-1])
                         and name.startswith(k.split('.')[0])), None)
        where = _innermost(text, repo) if text else ''
        if where:
            out[ident] = where
    return out


_TRACEBACK = 'Traceback (most recent call last):'


def traceback_fact(output: str, repo: Optional[Path] = None) -> str:
    """The last Python traceback of an output, condensed: 'Exception ValueError: x · innermost repo frame: calc.py:7
    (in foo)' ('' = none). The raw output follows it in the answer."""
    start = output.rfind(_TRACEBACK)
    if start < 0:
        return ''
    lines = output[start:].splitlines()[1:]
    frames, exc = [], ''
    for i, line in enumerate(lines):
        m = _PY_FRAME.match(line)
        if m:
            frames.append(m)
            continue
        if line.startswith((' ', '\t')) or not line.strip():
            continue
        exc = line.strip()  # the first unindented line after the frames: "ValueError: x"
        break
    if not exc:
        return ''
    inner = next(((repo_path(m.group(1), repo), m) for m in reversed(frames) if repo_path(m.group(1), repo)), None)
    where = f' · innermost repo frame: {inner[0]}:{inner[1].group(2)}' + (f' (in {inner[1].group(3)})'
                                                                            if inner[1].group(3) else '') if inner else ''
    return f'Exception {exc[:300]}{where}'


_PER_FILE = re.compile(r'^\S+\.py: (\d+)$', re.M)
_COLLECTED = re.compile(r'(\d+) tests? collected|collected (\d+) items?|^(no tests collected)', re.M)


def parse_collected(output: str) -> Optional[int]:
    """pytest --collect-only -q: the number of collected tests (None = not readable)."""
    matches = list(_COLLECTED.finditer(output[-20000:]))
    if not matches:  # -qq (a test command with -q plus --collect-only -q): "tests/test_x.py: 5" per file
        files = _PER_FILE.findall(output)
        return sum(int(n) for n in files) if files else None
    last = matches[-1]
    return 0 if last.group(3) else int(last.group(1) or last.group(2))


# ---- test functions (AST) -----------------------------------------------------------------------
def _test_defs(tree) -> list:
    scopes = [tree.body] + [n.body for n in ast.walk(tree) if isinstance(n, ast.ClassDef)]
    return [[n for n in body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name.startswith('test')]
            for body in scopes]


# Test functions of other languages by their usual form (a count for the answer, nothing hangs on it).
_TESTS_OF = {('.js', '.jsx', '.ts', '.tsx', '.mjs', '.cjs', '.mts', '.cts'):
             re.compile(r'^\s*(?:it|test)(?:\.\w+)*\s*\(', re.M),
             ('.go',): re.compile(r'^func Test\w*\(', re.M)}


def count_tests(text: str, rel: str = 'test.py') -> Optional[int]:
    for suffixes, rx in _TESTS_OF.items():
        if rel.endswith(suffixes):
            return len(rx.findall(text))
    try:
        return sum(len({n.name for n in defs}) for defs in _test_defs(ast.parse(text)))
    except (SyntaxError, ValueError):
        return None


def test_counts(ws, paths) -> dict[str, Optional[int]]:
    """Test functions per test file (Python, JS/TS, Go) as it is now (0 = no such file, None = not readable)."""
    kinds = ('.py', *(s for known in _TESTS_OF for s in known))
    return {rel: count_tests((ws.repo / rel).read_text(encoding='utf-8', errors='replace'), rel)
            if (ws.repo / rel).is_file() else 0 for rel in paths if rel.endswith(kinds) and TEST_FILE.search(rel)}


def added_tests(ws, paths: list[str], before: dict[str, Optional[int]]) -> dict[str, int]:
    """Test functions per changed test file against the start of the task (+k / −k): ``before`` for the files that had
    uncommitted changes then, else the task's base commit."""
    from .tools import at_rev, git
    out: dict[str, int] = {}
    for rel, now in test_counts(ws, paths).items():
        if rel in before:
            old = before[rel]
        else:
            old_text = git(ws, 'show', at_rev(ws, ws.base_commit, rel)).stdout if ws.base_commit else ''
            old = count_tests(old_text, rel) if old_text else 0
        if now is not None and old is not None and now != old:
            out[rel] = now - old
    return out


def added_text(added: dict[str, int]) -> str:
    total = sum(added.values())
    if not added:
        return 'new test functions ±0'
    detail = ', '.join(f'{p} {d:+d}' for p, d in list(added.items())[:10]) + (
        f' … (+{len(added) - 10} more files; git_status shows all)' if len(added) > 10 else '')
    return f'new test functions {total:+d} ({detail})'


# ---- edit facts (H5) ----------------------------------------------------------------------------
_KEEP_TWICE = re.compile(r'\.(setter|getter|deleter|register)$|^(overload|typing\.overload)$')


def duplicate_defs(text: str) -> list[tuple[str, list[int]]]:
    """(name, lines) of functions/classes defined twice in one scope (module, class) – the later one replaces
    the earlier, which never runs. Property setters, @overload, @x.register and functions with a call decorator
    such as @app.get("/a") (registered by the call) are no duplicates – tests are, whatever decorates them."""
    try:
        tree = ast.parse(text or '')
    except (SyntaxError, ValueError):
        return []
    scopes = [tree.body] + [n.body for n in ast.walk(tree) if isinstance(n, ast.ClassDef)]
    out = []
    for body in scopes:
        seen: dict[str, list[int]] = {}
        for node in body:
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) or node.name == '_':
                continue
            decorators = getattr(node, 'decorator_list', [])
            if any(_KEEP_TWICE.search(ast.unparse(d).split('(')[0]) for d in decorators):
                continue
            if not node.name.startswith('test') and any(isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute)
                                                        for d in decorators):
                continue  # @app.get("/a") / @router.post(...): registered by the call, the name does not matter
            seen.setdefault(node.name, []).append(node.lineno)
        out += [(name, lines) for name, lines in seen.items() if len(lines) > 1]
    return out


def _ruff(text: str, name: str, cwd: Path, confine: Optional[Callable[[list], list]] = None) -> Optional[set]:
    from .sandbox import child_env, user_path
    ruff = shutil.which('ruff') or shutil.which('ruff', path=user_path())
    if not ruff:
        return None
    argv = [ruff, 'check', '--select', 'F821,F811', '--output-format', 'concise', '--no-cache', '--isolated',
            '--stdin-filename', name, '-']
    if confine is not None:  # the ruff of an activated project environment is a program of the project
        argv = confine(argv)
    try:  # a static checker over stdin: reads no file, runs no project code
        proc = subprocess.run(argv, input=text, capture_output=True, text=True, cwd=cwd, timeout=60, env=child_env())
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode not in (0, 1):
        return None
    return {line.split(':', 3)[-1].strip() + '@' + line.split(':', 3)[1]
            for line in proc.stdout.splitlines() if re.match(r'^.+?:\d+:\d+: F8', line)}


def edit_facts(rel: str, before: str, after: Optional[str], cwd: Path,
               confine: Optional[Callable[[list], list]] = None) -> str:
    """What an edit of a Python file introduced, as facts for the edit's answer ('' = nothing new)."""
    if after is None or not rel.endswith(('.py', '.pyi')):
        return ''
    old = {name for name, _ in duplicate_defs(before)}
    lines = [f'Fact (AST): {name} is now defined {len(where)}× in the same scope (lines '
             f'{", ".join(map(str, where))}) – only the last definition counts, the earlier ones never run.'
             for name, where in duplicate_defs(after) if name not in old]
    now = _ruff(after, rel, cwd, confine)
    if now:
        was = {item.rsplit('@', 1)[0] for item in ((_ruff(before, rel, cwd, confine) or set()) if before else set())}
        for item in sorted(now, key=lambda i: int(i.rsplit('@', 1)[1])):
            message, line = item.rsplit('@', 1)
            if message not in was:  # compared without line numbers: only what the edit introduced
                lines.append(f'Fact (ruff, line {line}): {message}')
    return ''.join(f'\n{line}' for line in lines)
