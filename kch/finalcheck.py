"""The fixed final check before "fertig": deterministic, no model call.

Taken over from the KIste job completion check: the checks read system facts (git, file hashes, the
recorded test runs), never the model's prose. A run never loops on its checks.

Checks (each one finding at most):
  K1 Meldung passt zum Diff  – ``result=geaendert`` without a diff, or a diff reported as
                               ``keine_aenderung_noetig``; claimed files that did not change.
                               The task's own commits (since its start, ``ws.base_commit``) count
                               as changes: a commit the human asked for is no missing diff.
  K3 Syntax                  – changed .py/.json/.toml/.sh (and .yaml with PyYAML) parse.
  K4 Konfliktmarker          – no ``<<<<<<<``/``>>>>>>>`` lines in changed files.
  K5 Tests                   – with a diff and a test command: the last full test run (not a
                               ``select`` subset) covers the current state (same file hashes) and is green.
                               Changed since then only documentation (.md/.rst/.txt): a report fact, no finding.
                               Red only by tests that were red before the task's first change: a report fact.
  K10 Außenvertrag (Hinweis) – a public Python function/method/constructor of a file that existed at the task's start
                               changed its signature so an old call binds differently or fails (positional parameter
                               inserted, removed, renamed or reordered; a new required parameter; *args/**kwargs or a
                               keyword-only parameter gone; the function removed). A fact of the two ASTs.
  K11 Oberfläche (Hinweis)   – UI files (css/html/jsx/tsx/vue/svelte …) changed, a browser is available, and no browser
                               layout check (Probe) holds for their current state at a narrow width (≤ 480 px).
  K8 Doppelte Testnamen       – a changed Python test file defines the same test function twice in one
                               scope (module or class): the second definition replaces the first, which
                               never runs (read from the AST, a fact).

K10 and K11 are hints (``blocking=False``): they ask for one meaningful proof of the riskiest behaviour of a changed
outside contract (P1), never decide the status; after the second finish they are hints of the report.

The findings are the answer to the model's first ``finish`` of a task (no correction message of its own);
the second ``finish`` closes the task and what is still found then is an open point of the report. The
report itself is never checked: test numbers come from the test facts (kch/facts.py), refused actions
are listed by kch, the notepad is the model's own.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Optional

from .facts import TEST_FILE, duplicate_defs
from .sandbox import Workspace
from .tools import PATHS_SHOWN, RunFacts, committed_since, detect_test_command, path_list, syntax_problem, take_snapshot

_CONFLICT = re.compile(r'^(<{7}|>{7})( |$)', re.M)


@dataclass
class Finding:
    code: str
    text: str
    blocking: bool = True  # False: a hint (asked once at the first finish, never an open point)

    def line(self) -> str:
        return f'[{self.code}{"" if self.blocking else ", Hinweis"}] {self.text}'


def changed_since_start(snapshot: dict, baseline: Optional[dict]) -> list[str]:
    """Every path whose content differs from the task's start. Both snapshots hold only paths that differ from the
    task's base commit, so a path missing in one is in the base commit's state ('clean'): a file changed at the start
    and taken back to HEAD since, or an untracked file of the start removed, counts too."""
    baseline = baseline or {}
    return sorted(p for p in set(snapshot) | set(baseline) if baseline.get(p, 'clean') != snapshot.get(p, 'clean'))


def run_checks(ws: Workspace, facts: RunFacts, finish: Optional[dict], test_command: str = '',
               baseline: Optional[dict] = None, browser: bool = False, task: str = '',
               start_text=None) -> list[Finding]:
    """``task``: the human's text of the running task (K11 only when it asks for a narrow/mobile view);
    ``start_text(rel)``: a file's content at the task's start when it differed from the start commit (K10)."""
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
    problems = []
    if result == 'geaendert' and not changed and not commits:
        problems.append('result=geaendert, aber der Arbeitsbaum hat keinen Diff (Änderung fehlt oder wurde verworfen)')
    elif result == 'keine_aenderung_noetig' and (changed or commits):
        problems.append('result=keine_aenderung_noetig, aber Dateien sind geändert'
                        + (' bzw. committet' if commits else ''))
    missing = [c for c in claimed if c not in changed and c not in committed]
    if missing:
        problems.append(f'in changed_files genannt, aber in diesem Auftrag nicht geändert: {", ".join(missing)}')
    if problems:
        actual = sorted(set(changed) | set(committed))
        expected_result = result if result == 'offen' else ('geaendert' if actual else 'keine_aenderung_noetig')
        findings.append(Finding('K1', 'finish passt nicht zum Arbeitsbaum: ' + '; '.join(problems) + '. '
                                f'Tatsächlich geändert in diesem Auftrag laut git (seit seinem Beginn): {path_list(actual)}. Erwartet: result={expected_result!r}, '
                                f'changed_files={json.dumps(actual[:PATHS_SHOWN], ensure_ascii=False)}'
                                + (' (gekürzt)' if len(actual) > PATHS_SHOWN else '') + '.'))

    # K3 / K4
    for rel in present:
        full = ws.repo / rel
        problem = syntax_problem(full)
        if problem:
            findings.append(Finding('K3', f'Syntaxfehler in {rel}: {problem}'))
        try:
            text = full.read_text(encoding='utf-8')
        except UnicodeDecodeError:
            continue
        if _CONFLICT.search(text):
            findings.append(Finding('K4', f'Konfliktmarker in {rel}.'))

    # K5
    found = test_finding(facts, snapshot, changed, test_command or detect_test_command(ws.repo))
    if found:
        findings.append(found)

    # K10: public signatures against the file's real state at the task's start (a fact of the two ASTs)
    from .tools import git as _git
    for rel in present:
        if not rel.endswith('.py') or TEST_FILE.search(rel) or not ws.base_commit:
            continue
        if (baseline or {}).get(rel, 'clean') != 'clean':  # changed before the task: its start content is not HEAD's
            old_text = start_text(rel) if start_text is not None else None
            if old_text is None:
                continue  # start state unknown: no fact
        else:
            old = _git(ws, 'show', f'{ws.base_commit}:{rel}')
            if old.returncode:
                continue  # new file: a new contract, nothing to break
            old_text = old.stdout
        try:
            now = (ws.repo / rel).read_text(encoding='utf-8')
        except (OSError, UnicodeDecodeError):
            continue
        breaks = signature_breaks(old_text, now)
        if breaks:
            findings.append(Finding('K10', f'Öffentliche Signatur in {rel} geändert, alte Aufrufe binden anders oder scheitern: '
                                    + '; '.join(breaks[:6]) + (f' (+{len(breaks) - 6} weitere)' if len(breaks) > 6 else '')
                                    + '. Kompatibel halten oder mit einem Test der alten Aufrufform belegen und im Bericht '
                                    'nennen.', blocking=False))

    # K11: only when the task asks for a narrow/mobile view – then its proof: a successful page load at a narrow width
    # of the current state of the changed UI files
    ui = [p for p in present if p.lower().endswith(UI_SUFFIXES)]
    if ui and browser and asks_narrow(task):
        current = [pr for pr in facts.probes if pr.kind == 'browser' and probe_ok(pr)
                   and all(pr.snapshot.get(p) == snapshot.get(p) for p in ui)]
        narrow = [pr for pr in current if _width(pr.scope) <= NARROW_PX]
        if not narrow:
            seen = (f'geprüft nur bei {", ".join(sorted({pr.scope for pr in current}))}' if current
                    else 'kein erfolgreicher Browser-Check seit der letzten Änderung')
            findings.append(Finding('K11', f'Der Auftrag verlangt eine schmale/mobile Ansicht; Oberfläche geändert '
                                    f'({path_list(ui, 5)}), {seen}. Die betroffene Seite schmal prüfen, z. B. '
                                    'browser_open(url, viewport="390x844") – die Antwort nennt Status, Überlauf, '
                                    'Abgeschnittenes, Überlappungen.', blocking=False))

    # K8: duplicate test names (a fact of the AST)
    for rel in present:
        if not TEST_FILE.search(rel) or not rel.endswith('.py'):
            continue
        before_dups = {n for n, _ in duplicate_tests_text(_git(ws, 'show', f'{ws.base_commit}:{rel}').stdout)} \
            if ws.base_commit else set()
        for name, lines in duplicate_tests(ws.repo / rel):
            if name in before_dups:
                continue  # was so before the task: not its change
            findings.append(Finding('K8', f'{rel} definiert {name} mehrfach (Zeilen {", ".join(map(str, lines))}): die '
                                    'letzte Definition ersetzt die früheren, sie laufen nie. Eindeutig umbenennen.'))
    return findings


def plain_finding(ws: Workspace, facts: RunFacts, baseline: Optional[dict]) -> Optional[Finding]:
    """K0 (kch run): the task ended with a plain answer instead of finish. Without any change of this task that is a
    claim without evidence (blocking); with changes only the confirmation is missing (a hint)."""
    snapshot = facts.snapshot or take_snapshot(ws)
    changed = changed_since_start(snapshot, baseline)
    commits, _ = committed_since(ws)
    if changed or commits:
        return Finding('K0', 'Antwort ohne finish: den Abschluss mit finish (summary, result) bestätigen.', blocking=False)
    return Finding('K0', 'Antwort ohne finish und ohne jede Dateiänderung in diesem Auftrag. Verlangt der Auftrag eine '
                         'Änderung, ist sie nicht erfolgt; ist er erledigt (Auskunft, Prüfung, Aktion ohne Datei), mit '
                         'finish(result="keine_aenderung_noetig") abschließen; braucht er den Menschen, mit '
                         'finish(result="offen", blockers=[…]).')


_NARROW_TASK = re.compile(r'mobil|handy|smartphone|responsive|schmal|viewport|breakpoint|tablet|\b\d{3}\s*px\b|'
                          r'kleine[nr]? (?:bildschirm|display)|small screen|narrow', re.I)


def asks_narrow(task: str) -> bool:
    """The task names a narrow/mobile view (a fact of the human's text, no guess about the UI)."""
    return bool(_NARROW_TASK.search(task or ''))


def probe_ok(probe) -> bool:
    """A layout check counts only for a page that loaded (no HTTP error/error page reported in its result)."""
    text = str(getattr(probe, 'result', ''))
    return not re.search(r'HTTP [45]\d\d|Status [45]\d\d|Fehlerseite|nicht erreichbar|net::ERR', text)


def _state(run) -> str:
    return run.state if hasattr(run, 'state') else ('gruen' if run.exit_code == 0 else 'rot')


def test_finding(facts: RunFacts, snapshot: dict, changed: list[str], command: str) -> Optional[Finding]:
    """K5: after a change of code (not only documentation) a check that fits the task holds for the current state.
    Blocking: no run, a run older than the last change, a red run (unless red only by tests red before the task).
    A hint: only a green selection (unless the suite was red before the task: then that selection is the proof), or a
    run whose result kch cannot read."""
    code = [p for p in changed if not is_doc(p)]
    if not code or not command:
        return None
    runs = facts.task_tests() if hasattr(facts, 'task_tests') else list(facts.tests)
    if not runs:
        return Finding('K5', f'Dateien geändert, aber keine Tests gelaufen – eine für den Auftrag geeignete Prüfung '
                             f'ausführen (run_tests: {command}).')

    def fresh(run) -> bool:
        since = since_test(run, snapshot)
        return not since or docs_only(since)
    full = [t for t in runs if not getattr(t, 'partial', False)]
    last, newest = (full[-1] if full else None), runs[-1]
    if last is None or not fresh(last):
        if getattr(newest, 'partial', False) and fresh(newest) and _state(newest) == 'gruen':
            if facts.red_before:
                return None  # the suite was red before the task: a targeted green proof is the proof
            return Finding('K5', f'Nur eine Teilauswahl ist für den aktuellen Stand grün ({newest.command}); ein ganzer '
                                 f'Lauf fehlt. Einmal run_tests ohne select ({command}) oder im Bericht begründen.',
                           blocking=False)
        if last is None:
            return Finding('K5', 'Nur Teilauswahlen getestet (run_tests select=…), keine grün für den aktuellen Stand – '
                                 f'einmal run_tests ohne select für den ganzen Stand ausführen ({command}).')
        return Finding('K5', 'Seit dem letzten Testlauf geändert: '
                       + path_list([p for p in since_test(last, snapshot) if not is_doc(p)]) + ' – run_tests erneut ausführen.')
    state = _state(last)
    if state == 'unbekannt':
        return Finding('K5', f'Letzter Testlauf ohne belastbares Ergebnis (exit {last.exit_code}, keine lesbare '
                             f'Testzusammenfassung oder kein Test gelaufen): {last.command}. Einen Befehl mit lesbarem '
                             'Ergebnis ausführen oder die Prüfung im Bericht belegen.', blocking=False)
    if state != 'gruen' and not red_known(facts, last):
        detail = f' ({last.summary})' if last.summary else ''
        before = sorted(set(failed_ids(last)) & set(facts.red_before or []))
        return Finding('K5', f'Letzter Testlauf {state}, exit {last.exit_code}{detail}: {last.command}'
                       + (f' – davon schon vor der ersten Änderung rot: {", ".join(before[:10])}'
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
    (``Klasse()`` for ``__init__``); methods without self/cls."""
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


def signature_breaks(old_text: str, new_text: str) -> list[str]:
    """Public signatures whose old calls bind differently or fail now (facts of the two ASTs)."""
    old, new = _public_signatures(old_text), _public_signatures(new_text)
    breaks = []
    for name, (before, bound) in old.items():
        if name not in new:
            breaks.append(f'{name.removesuffix("()")} entfernt')
            continue
        after, _ = new[name]
        skip = 1 if bound else 0
        pos_old = [a.arg for a in before.posonlyargs + before.args][skip:]
        pos_new = [a.arg for a in after.posonlyargs + after.args][skip:]
        defaults_new = len(after.defaults)
        required_new = pos_new[:len(pos_new) - defaults_new] if defaults_new else pos_new
        kw_old = {a.arg for a in before.kwonlyargs}
        kw_new_required = {a.arg for a, d in zip(after.kwonlyargs, after.kw_defaults) if d is None}
        problems = []
        if pos_new[:len(pos_old)] != pos_old:
            problems.append('Positionsparameter eingefügt, entfernt, umbenannt oder umgestellt')
        extra_required = [p for p in required_new if p not in pos_old]
        if extra_required or (kw_new_required - kw_old):
            problems.append('neuer Pflichtparameter ' + ', '.join(extra_required + sorted(kw_new_required - kw_old)))
        if (before.vararg and not after.vararg) or (before.kwarg and not after.kwarg):
            problems.append('*args/**kwargs entfernt')
        gone = kw_old - {a.arg for a in after.kwonlyargs} - set(pos_new)
        if gone:
            problems.append('Schlüsselwortparameter entfernt: ' + ', '.join(sorted(gone)))
        if problems:
            breaks.append(f'{_render(name, before, bound)} → {_render(name, after, bound)} ({"; ".join(problems)})')
    return breaks


def _rel(ws: Workspace, path: str) -> str:
    """A path of finish.changed_files as git names it (an absolute path inside the repository made relative)."""
    import os
    from pathlib import Path
    path = path.strip()
    if os.path.isabs(path):
        try:
            return Path(path).resolve().relative_to(ws.repo).as_posix()
        except ValueError:
            return path
    return path.removeprefix('./')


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
        return False  # a failure kch cannot name: not known
    return set(ids) <= set(facts.red_before)


def duplicate_tests(path) -> list[tuple[str, list[int]]]:
    """(name, lines) of test functions defined more than once in the same scope."""
    try:
        return duplicate_tests_text(path.read_text(encoding='utf-8'))
    except (OSError, UnicodeDecodeError):
        return []


def duplicate_tests_text(text: str) -> list[tuple[str, list[int]]]:
    return [(name, lines) for name, lines in duplicate_defs(text) if name.startswith('test')]


def info_points(ws: Workspace, facts: RunFacts, test_command: str = '', browser: bool = False) -> list[str]:
    """Facts the report states without a correction (nothing the model could fix here)."""
    points = []
    if facts.snapshot and not (test_command or detect_test_command(ws.repo)):
        points.append('Kein Testbefehl erkannt – Änderungen sind nicht durch Tests abgesichert.')
    ui = [p for p in facts.snapshot if p.lower().endswith(UI_SUFFIXES)] if facts.snapshot else []
    if ui and not browser:
        points.append(f'Oberfläche geändert ({path_list(ui, 5)}), aber kein Browser in diesem Lauf – Layout ungeprüft.')
    runs = facts.task_tests() if hasattr(facts, 'task_tests') else list(facts.tests)
    full = [t for t in runs if not getattr(t, 'partial', False)]
    if full and facts.snapshot:
        last = full[-1]
        since = since_test(last, facts.snapshot)
        if docs_only(since):
            points.append(f'Nach dem letzten Testlauf nur Dokumentation geändert: {path_list(since)}.')
        if _state(last) != 'gruen' and red_known(facts, last):
            ids = failed_ids(last)
            points.append(f'Letzter Testlauf rot ({last.summary or f"exit {last.exit_code}"}), nur durch Tests, die schon '
                          f'vor der ersten Änderung dieses Auftrags rot waren: {", ".join(ids[:10])}'
                          + (' …' if len(ids) > 10 else '') + '.')
        if getattr(last, 'scope_unknown', False):
            points.append(f'Letzter ganzer Testlauf war ein zusammengesetzter Befehl ({last.command}): welche Tests liefen, '
                          'ist nicht lesbar.')
    return points
