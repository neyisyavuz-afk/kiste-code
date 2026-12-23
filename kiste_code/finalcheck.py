"""The fixed final check before "done": deterministic, no model call.

Taken over from the KIste job completion check: the checks read system facts (git, file hashes, the
recorded test runs), never the model's prose. A run never loops on its checks.

Checks (each one finding at most):
  K1 Report matches diff     – ``result=changed`` without a diff, or a diff reported as
                               ``no_change_needed``; claimed files that did not change.
                               The task's own commits (since its start, ``ws.base_commit``) count
                               as changes: a commit the human asked for is no missing diff.
  K3 Syntax                  – changed .py/.json/.toml/.sh (and .yaml with PyYAML) parse.
  K4 Conflict markers        – no ``<<<<<<<``/``>>>>>>>`` lines in changed files.
  K5 Tests                   – with a diff and a test command: the last full test run (not a
                               ``select`` subset) covers the current state (same file hashes) and is green.
                               Changed since then only documentation (.md/.rst/.txt): a report fact, no finding.
                               Red only by tests that were red before the task's first change: a report fact.
  K10 Outside contract (hint)– a public Python function/method/constructor of a file that existed at the task's start
                               changed its signature so an old call binds differently or fails (positional parameter
                               inserted, removed, renamed or reordered; a new required parameter; *args/**kwargs or a
                               keyword-only parameter gone; the function removed). A fact of the two ASTs. A rename whose
                               two names stand in the task is no finding.
  K11 UI (hint)              – UI files (css/html/jsx/tsx/vue/svelte …) changed, a browser is available, and no browser
                               layout check (Probe) holds for their current state at a narrow width (≤ 480 px).
  K8 Duplicate test names    – a changed Python test file defines the same test function twice in one
                               scope (module or class): the second definition replaces the first, which
                               never runs (read from the AST, a fact).

K10 and K11 are hints (``blocking=False``): they ask for one meaningful proof of the riskiest behaviour of a changed
outside contract (P1), never decide the status; after the second finish they are hints of the report.

The findings are the answer to the model's first ``finish`` of a task (no correction message of its own);
the second ``finish`` closes the task and what is still found then is an open point of the report. The
report itself is never checked: test numbers come from the test facts (kcode/facts.py), refused actions
are listed by kcode, the notepad is the model's own.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Optional

from .facts import STATUS_TEXT, TEST_FILE, duplicate_defs
from .sandbox import Workspace
from .tools import (PATHS_SHOWN, RunFacts, committed_since, detect_test_command, file_text, path_list, syntax_problem,
                    take_snapshot)

_CONFLICT = re.compile(r'^(<{7}|>{7})( |$)', re.M)


@dataclass
class Finding:
    code: str
    text: str
    blocking: bool = True  # False: a hint (asked once at the first finish, never an open point)

    def line(self) -> str:
        return f'[{self.code}{"" if self.blocking else ", hint"}] {self.text}'


def changed_since_start(snapshot: dict, baseline: Optional[dict]) -> list[str]:
    """Every path whose content differs from the task's start. Both snapshots hold only paths that differ from the
    task's base commit, so a path missing in one is in the base commit's state ('clean'): a file changed at the start
    and taken back to HEAD since, or an untracked file of the start removed, counts too."""
    baseline = baseline or {}
    return sorted(p for p in set(snapshot) | set(baseline) if baseline.get(p, 'clean') != snapshot.get(p, 'clean'))


def run_checks(ws: Workspace, facts: RunFacts, finish: Optional[dict], test_command: str = '',
               baseline: Optional[dict] = None, browser: bool = False, task: str = '',
               start_text=None, beside_git: Optional[list[str]] = None) -> list[Finding]:
    """``task``: the human's text of the running task (K11 only when it asks for a narrow/mobile view);
    ``start_text(rel)``: a file's content at the task's start when it differed from the start commit (K10);
    ``beside_git``: files the task wrote where git does not look (K1)."""
    findings: list[Finding] = []
    snapshot = take_snapshot(ws)
    facts.snapshot = snapshot
    # Only what this run changed counts (a file dirty before the start and untouched is not its own).
    changed = changed_since_start(snapshot, baseline)
    present = [p for p in changed if snapshot.get(p, 'clean') != 'deleted' and (ws.repo / p).is_file()]
    result = (finish or {}).get('result')
    claimed = [_rel(ws, str(c)) for c in (finish or {}).get('changed_files') or [] if str(c).strip()]

    # K1: one finding with the facts and the expected values, so one correction suffices. The list of changed files
    # in the report comes from these facts; a path the model left out of changed_files is no finding.
    commits, committed = committed_since(ws)
    actual = sorted({*changed, *committed, *(beside_git or [])})
    problems = []
    if result == 'changed' and not actual and not commits:
        problems.append('result=changed, but the working tree has no diff (change missing or discarded)')
    elif result == 'no_change_needed' and (actual or commits):
        problems.append('result=no_change_needed, but files are changed'
                        + (' or committed' if commits else ''))
    missing = [c for c in claimed if c not in actual]
    if missing:
        problems.append(f'named in changed_files but not changed in this task: {", ".join(missing)}')
    if problems:
        expected_result = result if result == 'open' else ('changed' if actual else 'no_change_needed')
        findings.append(Finding('K1', 'finish does not match the working tree: ' + '; '.join(problems) + '. '
                                f'Actually changed in this task (since its start): {path_list(actual)}. Expected: result={expected_result!r}, '
                                f'changed_files={json.dumps(actual[:PATHS_SHOWN], ensure_ascii=False)}'
                                + (f' (truncated: {len(actual) - PATHS_SHOWN} more in git_status)' if len(actual) > PATHS_SHOWN else '') + '.'))

    # K3 / K4
    for rel in present:
        full = ws.repo / rel
        problem = syntax_problem(full)
        if problem:
            findings.append(Finding('K3', f'Syntax error in {rel}: {problem}'))
        if _CONFLICT.search(file_text(full) or ''):
            findings.append(Finding('K4', f'Conflict markers in {rel}.'))

    # K5
    found = test_finding(facts, snapshot, changed, test_command or detect_test_command(ws.repo))
    if found:
        findings.append(found)

    # K10: public signatures against the file's real state at the task's start (a fact of the two ASTs)
    from .tools import at_rev, git as _git
    for rel in present:
        if not rel.endswith('.py') or TEST_FILE.search(rel) or not ws.base_commit:
            continue
        if (baseline or {}).get(rel, 'clean') != 'clean':  # changed before the task: its start content is not HEAD's
            old_text = start_text(rel) if start_text is not None else None
            if old_text is None:
                continue  # start state unknown: no fact
        else:
            old = _git(ws, 'show', at_rev(ws, ws.base_commit, rel))
            if old.returncode:
                continue  # new file: a new contract, nothing to break
            old_text = old.stdout
        now = file_text(ws.repo / rel)
        breaks = signature_breaks(old_text, now, task) if now is not None else []
        if breaks:
            findings.append(Finding('K10', f'Public signature in {rel} changed, old calls bind differently or fail: '
                                    + '; '.join(breaks[:6]) + (f' (+{len(breaks) - 6} more; all in {rel})' if len(breaks) > 6 else '')
                                    + '. If the task asks for exactly this, name it in the report; else keep it compatible, '
                                    'or prove the old call form with a test.', blocking=False))

    # K11: only when the task asks for a narrow/mobile view – then its proof: a successful page load at a narrow width
    # of the current state of the changed UI files
    ui = [p for p in present if p.lower().endswith(UI_SUFFIXES)]
    if ui and browser and asks_narrow(task):
        current = [pr for pr in facts.probes if pr.kind == 'browser' and probe_ok(pr)
                   and all(pr.snapshot.get(p) == snapshot.get(p) for p in ui)]
        narrow = [pr for pr in current if _width(pr.scope) <= NARROW_PX]
        if not narrow:
            seen = (f'checked only at {", ".join(sorted({pr.scope for pr in current}))}' if current
                    else 'no successful browser check since the last change')
            findings.append(Finding('K11', f'The task asks for a narrow/mobile view; UI changed '
                                    f'({path_list(ui, 5)}), {seen}. Check the affected page at a narrow width, e.g. '
                                    'browser_open(url="http://localhost:3000/", viewport="390x844") – the answer names status, overflow, '
                                    'clipped elements, overlaps.', blocking=False))

    # K8: duplicate test names (a fact of the AST)
    for rel in present:
        if not TEST_FILE.search(rel) or not rel.endswith('.py'):
            continue
        before_dups = {n for n, _ in duplicate_tests_text(_git(ws, 'show', at_rev(ws, ws.base_commit, rel)).stdout)} \
            if ws.base_commit else set()
        for name, lines in duplicate_tests(ws.repo / rel):
            if name in before_dups:
                continue  # was so before the task: not its change
            findings.append(Finding('K8', f'{rel} defines {name} more than once (lines {", ".join(map(str, lines))}): the '
                                    'last definition replaces the earlier ones, they never run. Rename uniquely.'))
    return findings


def plain_finding(ws: Workspace, facts: RunFacts, baseline: Optional[dict]) -> Optional[Finding]:
    """K0 (kcode run): the task ended with a plain answer instead of finish. Without any change of this task that is a
    claim without evidence (blocking); with changes only the confirmation is missing (a hint)."""
    snapshot = facts.snapshot or take_snapshot(ws)
    changed = changed_since_start(snapshot, baseline)
    commits, _ = committed_since(ws)
    if changed or commits:
        return Finding('K0', 'Answer without finish: confirm completion with finish (summary, result).', blocking=False)
    return Finding('K0', 'Answer without finish and without any file change in this task. If the task asks for a '
                         'change, it has not happened; if it is done (information, check, action without a file), '
                         'close with finish(summary="…", result="no_change_needed"); if it needs the human, '
                         'with finish(summary="…", result="open", blockers=["…"]).')


_NARROW_TASK = re.compile(r'mobil|handy|smartphone|responsive|schmal|viewport|breakpoint|tablet|\b\d{3}\s*px\b|'
                          r'kleine[nr]? (?:bildschirm|display)|small screen|narrow', re.I)


def asks_narrow(task: str) -> bool:
    """The task names a narrow/mobile view (a fact of the human's text, no guess about the UI)."""
    return bool(_NARROW_TASK.search(task or ''))


def probe_ok(probe) -> bool:
    """A layout check counts only for a page that loaded (no HTTP error/error page reported in its result)."""
    text = str(getattr(probe, 'result', ''))
    return not re.search(r'HTTP [45]\d\d|Status [45]\d\d|error page|unreachable|Fehlerseite|nicht erreichbar|net::ERR', text)


def _state(run) -> str:
    return run.state if hasattr(run, 'state') else ('gruen' if run.exit_code == 0 else 'rot')


def test_finding(facts: RunFacts, snapshot: dict, changed: list[str], command: str) -> Optional[Finding]:
    """K5: after a change of code (not only documentation) a check that fits the task holds for the current state.
    Blocking: no run, a run older than the last change, a red run (unless red only by tests red before the task).
    A hint: only a green selection (unless the suite was red before the task: then that selection is the proof), or a
    run whose result kcode cannot read."""
    code = [p for p in changed if not is_doc(p)]
    if not code or not command:
        return None
    runs = facts.task_tests() if hasattr(facts, 'task_tests') else list(facts.tests)
    if not runs:
        return Finding('K5', f'Files changed but no tests ran – run a check that fits the task '
                             f'(run_tests: {command}).')

    def fresh(run) -> bool:
        since = since_test(run, snapshot)
        return not since or docs_only(since)
    full = [t for t in runs if not getattr(t, 'partial', False)]
    last, newest = (full[-1] if full else None), runs[-1]
    if last is None or not fresh(last):
        if getattr(newest, 'partial', False) and fresh(newest) and _state(newest) == 'gruen':
            if facts.red_before:
                return None  # the suite was red before the task: a targeted green proof is the proof
            return Finding('K5', f'Only a selection is green for the current state ({newest.command}); a full '
                                 f'run is missing. Run run_tests once without select ({command}) or justify it in the report.',
                           blocking=False)
        if last is None:
            return Finding('K5', 'Only selections tested (run_tests select=…), none green for the current state – '
                                 f'run run_tests once without select for the whole state ({command}).')
        return Finding('K5', 'Changed since the last test run: '
                       + path_list([p for p in since_test(last, snapshot) if not is_doc(p)]) + ' – run run_tests again.')
    state = _state(last)
    if state == 'unbekannt':
        # The project had tests at the start and pytest finds none any more: open, not only unclear.
        gone = last.exit_code == 5 and bool(facts.tests_at_start)
        return Finding('K5', f'Last test run without a reliable result (exit {last.exit_code}, no readable '
                             f'test summary or no test ran): {last.command}. Run a command with a readable '
                             'result or prove the check in the report.', blocking=gone)
    if state != 'gruen' and not red_known(facts, last):
        detail = f' ({last.summary})' if last.summary else ''
        before = sorted(set(failed_ids(last)) & set(facts.red_before or []))
        return Finding('K5', f'Last test run {STATUS_TEXT.get(state, state)}, exit {last.exit_code}{detail}: {last.command}'
                       + (f' – of these red before the first change already: {", ".join(before[:10])}'
                          + (' …' if len(before) > 10 else '') if before else ''))
    return None


DOC_SUFFIXES = ('.md', '.rst', '.txt')
UI_SUFFIXES = ('.css', '.scss', '.sass', '.less', '.html', '.htm', '.vue', '.svelte', '.jsx', '.tsx')
NARROW_PX = 480


def _width(scope: str) -> int:
    head = str(scope).split('x', 1)[0]
    return int(head) if head.isdigit() else 10 ** 6


def _public_signatures(text: str) -> dict:
    """name -> ast.arguments of public module functions, public methods of public classes and their constructors
    (``Class()`` for ``__init__``); methods without self/cls."""
    import ast
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return {}
    out = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and not node.name.startswith('_'):
            out[node.name] = (node.args, False)
        elif isinstance(node, ast.ClassDef) and not node.name.startswith('_'):
            for item in node.body:
                if not isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                static = any(isinstance(d, ast.Name) and d.id == 'staticmethod' for d in item.decorator_list)
                if item.name == '__init__':
                    out[f'{node.name}()'] = (item.args, True)
                elif not item.name.startswith('_'):
                    out[f'{node.name}.{item.name}'] = (item.args, not static)
    return out


def _render(name: str, args, bound: bool) -> str:
    import ast
    try:
        text = ast.unparse(args)
    except Exception:
        text = '…'
    if bound:
        text = text.split(', ', 1)[1] if ', ' in text else ''
    return f'{name.removesuffix("()")}({text})'


def _renamed(name: str, added: list[str], task: str) -> str:
    """The new name of a function (or its class) when the task itself names both, '' otherwise."""
    def parts(full: str) -> list[str]:
        return full.removesuffix('()').split('.')

    def named(word: str) -> bool:
        return bool(re.search(rf'(?<!\w){re.escape(word)}(?!\w)', task))
    return next((new for new in added if len(parts(new)) == len(parts(name)) and new.endswith('()') == name.endswith('()')
                 and all(a == b or named(a) and named(b) for a, b in zip(parts(name), parts(new)))), '')


def signature_breaks(old_text: str, new_text: str, task: str = '') -> list[str]:
    """Public signatures whose old calls bind differently or fail now (facts of the two ASTs). A function the human's
    ``task`` renames is compared under its new name."""
    old, new = _public_signatures(old_text), _public_signatures(new_text)
    added = [name for name in new if name not in old]
    breaks = []
    for name, (before, bound) in old.items():
        now = name if name in new else _renamed(name, added, task)
        if not now:
            breaks.append(f'{name.removesuffix("()")} removed')
            continue
        after, _ = new[now]
        skip = 1 if bound else 0
        pos_old = [a.arg for a in before.posonlyargs + before.args][skip:]
        pos_new = [a.arg for a in after.posonlyargs + after.args][skip:]
        defaults_new = len(after.defaults)
        required_new = pos_new[:len(pos_new) - defaults_new] if defaults_new else pos_new
        kw_old = {a.arg for a in before.kwonlyargs}
        kw_new_required = {a.arg for a, d in zip(after.kwonlyargs, after.kw_defaults) if d is None}
        problems = []
        if pos_new[:len(pos_old)] != pos_old:
            problems.append('positional parameter inserted, removed, renamed or reordered')
        extra_required = [p for p in required_new if p not in pos_old]
        if extra_required or (kw_new_required - kw_old):
            problems.append('new required parameter ' + ', '.join(extra_required + sorted(kw_new_required - kw_old)))
        if (before.vararg and not after.vararg) or (before.kwarg and not after.kwarg):
            problems.append('*args/**kwargs removed')
        gone = kw_old - {a.arg for a in after.kwonlyargs} - set(pos_new)
        if gone:
            problems.append('keyword parameter removed: ' + ', '.join(sorted(gone)))
        if problems:
            breaks.append(f'{_render(name, before, bound)} → {_render(now, after, bound)} ({"; ".join(problems)})')
    return breaks


def _rel(ws: Workspace, path: str) -> str:
    """A path of finish.changed_files as kcode names it: from the session's folder, absolute outside of it."""
    import os
    from pathlib import Path
    path = path.strip()
    full = Path(path).resolve() if os.path.isabs(path) else Path(os.path.normpath(ws.repo / path))
    try:
        return full.relative_to(ws.repo).as_posix()
    except ValueError:
        return str(full)


def is_doc(path: str) -> bool:
    return path.lower().endswith(DOC_SUFFIXES)


def docs_only(paths: list[str]) -> bool:
    return bool(paths) and all(is_doc(p) for p in paths)


def since_test(run, snapshot: dict) -> list[str]:
    """Files whose content changed after the test run ``run``."""
    return sorted(p for p in set(snapshot) | set(run.snapshot) if snapshot.get(p) != run.snapshot.get(p))


def failed_ids(run) -> list[str]:
    return [str(f[0]) for f in getattr(run, 'failed', None) or []]


def red_known(facts: RunFacts, run) -> bool:
    """L2: the run is red only by tests that were red before the task's first change (all failures named)."""
    ids = failed_ids(run)
    if not ids or not facts.red_before:
        return False
    counts = getattr(run, 'counts', None) or {}
    if counts and counts.get('failed', 0) + counts.get('errors', 0) != len(ids):
        return False  # a failure kcode cannot name: not known
    return set(ids) <= set(facts.red_before)


def duplicate_tests(path) -> list[tuple[str, list[int]]]:
    """(name, lines) of test functions defined more than once in the same scope."""
    return duplicate_tests_text(file_text(path) or '')


def duplicate_tests_text(text: str) -> list[tuple[str, list[int]]]:
    return [(name, lines) for name, lines in duplicate_defs(text) if name.startswith('test')]


def info_points(ws: Workspace, facts: RunFacts, test_command: str = '', browser: bool = False) -> list[str]:
    """Facts the report states without a correction (nothing the model could fix here)."""
    points = []
    if facts.snapshot and not (test_command or detect_test_command(ws.repo)):
        points.append('No test command detected – changes are not covered by tests.')
    ui = [p for p in facts.snapshot if p.lower().endswith(UI_SUFFIXES)] if facts.snapshot else []
    if ui and not browser:
        points.append(f'UI changed ({path_list(ui, 5)}), but no browser in this run – layout unchecked.')
    runs = facts.task_tests() if hasattr(facts, 'task_tests') else list(facts.tests)
    full = [t for t in runs if not getattr(t, 'partial', False)]
    if full and facts.snapshot:
        last = full[-1]
        since = since_test(last, facts.snapshot)
        if docs_only(since):
            points.append(f'After the last test run only documentation changed: {path_list(since)}.')
        if _state(last) != 'gruen' and red_known(facts, last):
            ids = failed_ids(last)
            points.append(f'Last test run red ({last.summary or f"exit {last.exit_code}"}), only by tests that were red '
                          f'before the task\'s first change: {", ".join(ids[:10])}'
                          + (' …' if len(ids) > 10 else '') + '.')
        if getattr(last, 'scope_unknown', False):
            points.append(f'Last full test run was a composite command ({last.command}): which tests ran '
                          'cannot be read.')
    return points
