"""Regressions from the third live test against a real Qwen.

Every test reproduces a finding of that report with the mock/fake model only (no real model).
"""
import json

import pytest

from kch.agent import Agent
from kch.model import ScriptedModel
from kch.prompt import NOTES_TURN

from conftest import call, git, step
from test_livetest2 import CLEAN, _cli_x1, _human_overlap


def _section(report: str, title: str) -> str:
    return report.split(f'## {title}', 1)[1].split('\n## ', 1)[0]


# ---- 2. the test line of the report: the last FULL run; selections listed separately ----------------
def test_report_test_line_is_the_last_full_run_and_selections_are_listed_apart(repo, cfg):
    plan = [CLEAN[0], step(call('run_tests'), call('git_diff')),
            step(call('run_tests', select='tests/test_gibt_es_nicht.py')),
            step(call('finish', summary='add repariert', result='geaendert', changed_files=['calc.py']))]
    result = Agent(cfg, ScriptedModel(plan), repo).run('Repariere add')
    assert result.status == 'abgeschlossen', result.report
    tests = _section(result.report, 'Tests').strip()
    first = tests.splitlines()[0]
    assert first.startswith('grün (exit 0)') and 'test_gibt_es_nicht' not in first, tests
    assert 'partial selection' in tests and 'rot' in tests and 'test_gibt_es_nicht' in tests, tests


def test_report_with_only_selections_says_no_full_run(repo, cfg):
    plan = [CLEAN[0], step(call('run_tests', select='tests/test_calc.py'), call('git_diff')),
            step(call('finish', summary='x', result='geaendert', changed_files=['calc.py'])),
            step(call('finish', summary='x', result='geaendert', changed_files=['calc.py']))]
    result = Agent(cfg, ScriptedModel(plan), repo).run('Repariere add')
    tests = _section(result.report, 'Tests')
    assert 'no full test run' in tests and 'partial selection' in tests, tests
    # 0.4.4: a green selection for the current state is a targeted proof; the missing full run is a hint (asked once)
    assert result.status == 'abgeschlossen' and '[K5, Hinweis] Nur eine Teilauswahl' in result.report


# ---- 3. the notes turn's progress facts are a trace event of their own ------------------------------
def test_notes_turn_progress_is_its_own_trace_event_and_the_system_prompt_stays(repo, cfg):
    (repo / 'werte.py').write_text('A = 0\n')
    git(repo, 'add', '-A')
    git(repo, '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', 'commit', '-q', '-m', 'werte')

    def script(messages, tools, i):
        user = [m for m in messages if m['role'] == 'user'][-1]['content']
        if user.startswith(NOTES_TURN):
            return step(call('notes_write', state={'aufgaben': 'A erledigt'}))
        return step(call('edit_file', path='werte.py', old_string='A = 0', new_string='A = 1'))
    agent = Agent(cfg, ScriptedModel(script), repo)
    agent.start_messages('Setze A')
    agent.tasks = ['Setze A']
    system = json.dumps(agent.messages[0], ensure_ascii=False)
    agent._work(1)
    agent._compact(99999)
    agent.close()
    assert json.dumps(agent.messages[0], ensure_ascii=False) == system
    events = [json.loads(line) for line in (agent.run_dir / 'trace.jsonl').read_text().splitlines()]
    notes = [e for e in events if e['kind'] == 'notes_turn']
    assert len(notes) == 1, [e['kind'] for e in events]
    assert 'Systemfakten' in notes[0]['text'] and 'In diesem Auftrag geändert: 1 Datei: werte.py' in notes[0]['text']
    assert 'Tests: none yet' in notes[0]['text']
    kinds = [e['kind'] for e in events]
    assert kinds.index('notes_turn') < kinds.index('compaction')


# ---- 4. interactive undo: one confirmation, once per real overlap -----------------------------------
def test_interactive_undo_with_an_overlap_asks_only_the_overlap(repo, tmp_path, monkeypatch, capsys):
    alpha, cli = _cli_x1(repo, tmp_path, monkeypatch, _human_overlap)
    asked = []
    args = cli._parser().parse_args(['undo', 'last', '--repo', str(repo), '--state-dir', str(tmp_path / 'state')])
    code = cli.undo_run(args, confirm=lambda: pytest.fail('allgemeine Frage zusätzlich zur Überschneidung'),
                        confirm_conflicts=lambda p, t: asked.append(t) or False)
    assert code == 0 and len(asked) == 1
    out = capsys.readouterr().out
    assert 'alpha.py' in out and 'beta.py' in out  # names what is undone without asking
    assert not (repo / 'beta.py').exists() and 'Mensch prüft' in alpha.read_text()


def test_interactive_undo_without_an_overlap_asks_once(repo, tmp_path, monkeypatch):
    alpha, cli = _cli_x1(repo, tmp_path, monkeypatch, lambda f: f.write_text(f.read_text() + '# Mensch\n'))
    asked = []
    args = cli._parser().parse_args(['undo', 'last', '--repo', str(repo), '--state-dir', str(tmp_path / 'state')])
    assert cli.undo_run(args, confirm=lambda: asked.append(1) or True,
                        confirm_conflicts=lambda p, t: pytest.fail('keine Überschneidung')) == 0
    assert asked == [1] and not (repo / 'beta.py').exists()


def test_undo_with_an_overlap_without_terminal_changes_nothing_and_names_it(repo, tmp_path, monkeypatch, capsys):
    alpha, cli = _cli_x1(repo, tmp_path, monkeypatch, _human_overlap)
    monkeypatch.setattr('sys.stdin.isatty', lambda: False)
    before = alpha.read_text()
    args = cli._parser().parse_args(['undo', 'last', '--repo', str(repo), '--state-dir', str(tmp_path / 'state')])
    assert cli.undo_run(args) == 1
    assert alpha.read_text() == before and (repo / 'beta.py').exists()
    err = capsys.readouterr().err
    assert 'alpha.py lines' in err and '--yes' in err and 'Terminal' in err, err


# ---- 6. (superseded by livefix 4: like Hermes, a "no" is not remembered; see test_livetest4.py) ----


# ---- review of the fixes ------------------------------------------------------------------------------
def test_ctrl_c_during_the_overlap_question_says_what_happened(repo, tmp_path, monkeypatch, capsys):
    alpha, cli = _cli_x1(repo, tmp_path, monkeypatch, _human_overlap)
    args = cli._parser().parse_args(['undo', 'last', '--repo', str(repo), '--state-dir', str(tmp_path / 'state')])

    def interrupt(path, text):
        raise KeyboardInterrupt
    assert cli.undo_run(args, confirm_conflicts=interrupt) == 130
    err = capsys.readouterr().err
    assert 'Abgebrochen' in err and 'gesichert' in err and 'kch undo erneut' in err
    assert cli.undo_run(args, confirm_conflicts=lambda p, t: False) == 0  # the rest goes back afterwards
    assert not (repo / 'beta.py').exists()
