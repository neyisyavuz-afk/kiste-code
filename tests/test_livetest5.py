"""Regressions from the fifth live test against a real Qwen.

Every test reproduces a finding of that report with the mock/fake model only (no real model).
"""
import json
import sys

import pytest

from kch.agent import Agent
from kch.cli import main
from kch.model import ScriptedModel
from kch.prompt import NOTES_TURN

from conftest import TEST_MODEL, call, git, step
from fake_qwen import FakeQwen, xml_call

TEST_MODULES = '''import importlib


def test_modules():
    for n in range(1, 31):
        assert importlib.import_module(f"module_{n:02d}").VALUE == n
'''


def _events(run_dir):
    return [json.loads(line) for line in (run_dir / 'trace.jsonl').read_text().splitlines()]


def _write(n):
    return call('write_file', path=f'module_{n:02d}.py', content=f'VALUE = {n}\n')


def _modules_repo(repo):
    (repo / 'tests' / 'test_modules.py').write_text(TEST_MODULES)
    calc = repo / 'calc.py'
    calc.write_text(calc.read_text().replace('a - b', 'a + b'))  # a green start
    git(repo, 'add', '-A')
    git(repo, '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', 'commit', '-q', '-m', 'modules test')
    return repo


# ---- 2. notes facts: the current task is named, the session's changes in a follow-up task ---------------
def test_notes_facts_name_the_current_task_and_the_sessions_changes(repo, cfg, monkeypatch):
    fix = dict(path='calc.py', old_string='    return a - b', new_string='    return a + b')
    first = [step(call('notes_write', state={'aufgaben': 'add reparieren'})), step(call('edit_file', **fix)),
             step(call('run_tests'), call('git_diff')),
             step(call('finish', summary='add repariert', result='geaendert', changed_files=['calc.py']))]

    def script(messages, tools, i):
        if i < len(first):
            return first[i]
        user = [m for m in messages if m['role'] == 'user'][-1]['content']
        if user.startswith(NOTES_TURN):
            return step(call('notes_write', state={'aufgaben': 'mul erklären'}))
        return step(call('finish', summary='erklärt', result='keine_aenderung_noetig'))
    agent = Agent(cfg, ScriptedModel(script), repo)
    agent.ask('Repariere add')
    git(repo, '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', 'commit', '-qam', 'vom Menschen')
    system = agent.messages[0]['content']
    fired = []

    def once():
        if not fired:
            fired.append(1)
            agent._compact(99999)
    monkeypatch.setattr(agent, '_manage_context', once)
    agent.ask('Erkläre mul\nausführlich')
    agent.close()
    notes = [e for e in _events(agent.run_dir) if e['kind'] == 'notes_turn']
    text = notes[0]['text']
    assert 'Laufender Auftrag: No. 2: Erkläre mul …' in text
    # the edit of task 1, committed by the human since: still a change of the session
    assert 'In diesem Auftrag geändert: nichts' in text and '(alle Aufträge): 1 Datei: calc.py' in text
    assert agent.messages[0]['content'] == system  # system prompt byte-stable


# ---- 3. N4-K1: the K1 message end to end (fake vLLM over HTTP, kch run CLI) ---------------------------
@pytest.mark.parametrize('corrected', [True, False])
def test_k1_message_end_to_end_with_inconsistent_result_and_changed_files(repo, tmp_path, monkeypatch, corrected):
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'xdg'))  # no personal kch configuration
    fix = dict(path='calc.py', old_string='    return a - b', new_string='    return a + b')
    wrong = xml_call('finish', summary='nichts zu tun', result='keine_aenderung_noetig', changed_files=['tests/x.py'])
    plan = [xml_call('edit_file', **fix), xml_call('run_tests') + xml_call('git_diff'), wrong,
            xml_call('finish', summary='add repariert', result='geaendert', changed_files=['calc.py'])
            if corrected else wrong]
    server = FakeQwen(lambda body, i: '<think>weiter</think>' + plan[min(i, len(plan) - 1)])
    state = tmp_path / 'state'
    try:
        code = main(['run', 'Repariere add', '--repo', str(repo), '--state-dir', str(state), '--sandbox', 'none',
                     '--base-url', server.url, '--model', TEST_MODEL, '--quiet', '--non-interactive', '--browser', 'off',
                     '--test-command', f'{sys.executable} -m pytest -q -p no:cacheprovider'])
    finally:
        server.close()
    assert not server.errors, server.errors
    turn = [m['content'] for m in server.requests[-1]['messages']
            if m['role'] == 'tool' and m['content'].startswith('Noch nicht abgeschlossen')]
    assert len(turn) == 1 and '[K1]' in turn[0]
    assert 'Tatsächlich geändert in diesem Auftrag laut git (seit seinem Beginn): 1 Datei: calc.py' in turn[0]
    assert "Erwartet: result='geaendert', changed_files=[\"calc.py\"]" in turn[0]
    assert 'in changed_files genannt, aber in diesem Auftrag nicht geändert: tests/x.py' in turn[0]
    run_dir = sorted(state.glob('*'))[-1]
    events = _events(run_dir)
    assert [e for e in events if e['kind'] == 'correction_turn'][0]['findings'][0].startswith('[K1]')
    end = [e for e in events if e['kind'] == 'end'][0]
    report = (run_dir / 'report.md').read_text()
    if corrected:
        assert code == 0 and end['findings_after'] == [] and end['status'] == 'abgeschlossen', report
    else:  # never a second correction turn; what is left is an open point (exit 1)
        assert code == 1 and end['findings_after'][0].startswith('[K1]'), report
        assert len([e for e in events if e['kind'] == 'correction_turn']) == 1
