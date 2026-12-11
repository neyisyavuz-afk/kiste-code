"""H1 – one test truth: test runs through the shell are test runs (with a readable summary line), the test
inventory at the start is counted (pytest --collect-only), run_tests puts the numbers and the failed ids with
their first cause on top, then the raw output. Facts, never a rule."""
import json

import pytest

from kch.agent import Agent
from kch.config import Config
from kch.facts import counts_text, is_test_command, parse_collected, parse_counts, parse_failures
from kch.model import ScriptedModel

from conftest import PYTEST, call, step

FIX = dict(path='calc.py', old_string='    return a - b', new_string='    return a + b')
NEW_TEST = '''from calc import add


def test_null():
    assert add(0, 0) == 0


def test_eins():
    assert add(1, 0) == 1
'''


@pytest.mark.parametrize('output, expected', [
    ('..F\n=== short test summary info ===\nFAILED t.py::test_a - assert 1 == 2\n1 failed, 2 passed in 0.12s\n',
     {'failed': 1, 'passed': 2}),
    ('===== 3 passed, 1 skipped, 2 warnings in 1.01s =====', {'passed': 3, 'skipped': 1}),
    ('no tests ran in 0.01s', {'passed': 0}),
    ('test result: ok. 5 passed; 0 failed; 1 ignored; 0 measured; 0 filtered out\n'
     'test result: FAILED. 2 passed; 1 failed; 0 ignored;', {'passed': 7, 'failed': 1, 'skipped': 1}),
    ('Tests:       1 failed, 2 passed, 3 total', {'failed': 1, 'passed': 2, 'total': 3}),
    (' Tests  1 failed | 4 passed (5)', {'failed': 1, 'passed': 4}),
    ('  12 passing (40ms)\n  1 failing', {'passed': 12, 'failed': 1}),
    ('# pass 5\n# fail 0', {'passed': 5, 'failed': 0}),
    ('--- PASS: TestA (0.00s)\n--- FAIL: TestB (0.00s)\nFAIL\tx/y\t0.1s', {'passed': 1, 'failed': 1}),
    ('ok  \tex.com/a\t0.1s\nok  \tex.com/b\t0.2s', {'pakete_ok': 2, 'pakete_fail': 0}),
    ('Successfully installed pytest-8.0', {}),
])
def test_summary_lines_of_the_common_runners(output, expected):
    assert parse_counts(output) == expected


def test_failed_ids_collect_counts_and_runner_detection():
    out = 'FAILED tests/test_a.py::test_x - AssertionError: assert 1 == 2\nERROR tests/test_b.py - ImportError: no y\n'
    assert parse_failures(out) == [('tests/test_a.py::test_x', 'AssertionError: assert 1 == 2'),
                                   ('tests/test_b.py', 'ImportError: no y')]
    assert parse_collected('t.py::a\nt.py::b\n\n2 tests collected in 0.01s') == 2
    assert parse_collected('tests/test_a.py: 3\ntests/test_b.py: 4\n') == 7  # -qq
    assert parse_collected('no tests collected in 0.01s') == 0
    for command in ('pytest -q', '.venv/bin/python -m pytest -x tests/test_a.py', 'cd sub && pytest',
                    'npm test', 'pnpm run test -- -t x', 'go test ./...', 'cargo test -q'):
        assert is_test_command(command), command
    assert is_test_command('make check', 'make check') and not is_test_command('make check')
    assert counts_text({'passed': 45, 'failed': 1}) == '45 passed, 1 failed'


def test_a_shell_test_run_counts_for_the_final_check_and_the_facts(repo, cfg):
    plan = [step(call('edit_file', **FIX)),
            step(call('shell', command=cfg.test_command)),
            step(call('finish', summary='add repariert, 2 passed', result='geaendert', changed_files=['calc.py']))]
    model = ScriptedModel(plan)
    agent = Agent(cfg, model, repo)
    result = agent.run('Repariere add')
    assert result.correction_turns == 0 and result.status == 'abgeschlossen', result.report  # no K5: one truth
    shell_answer = next(m['content'] for m in model.requests[-1]['messages'] if m['role'] == 'tool'
                        and m['content'].startswith('exit 0'))
    assert 'als Testlauf erfasst: 2 passed' in shell_answer.splitlines()[0]
    run = agent.facts.tests[-1]
    assert (run.source, run.counts, run.partial) == ('shell', {'passed': 2}, False)
    assert '2 passed (via the shell)' in result.report or 'via the shell' in result.report


def test_shell_runs_without_summary_or_with_a_selection(repo, cfg):
    plan = [step(call('shell', command=f'{PYTEST} --version')),
            step(call('shell', command=f'{PYTEST} -q tests/test_calc.py::test_mul')),
            step(call('finish', summary='x', result='keine_aenderung_noetig'))]
    agent = Agent(cfg, ScriptedModel(plan), repo)
    agent.run('Schau')
    assert [(t.source, t.partial, t.counts) for t in agent.facts.tests] == [('shell', True, {'passed': 1})]


def test_start_inventory_and_run_tests_puts_numbers_and_failures_on_top(repo, cfg):
    plan = [step(call('write_file', path='tests/test_more.py', content=NEW_TEST)), step(call('run_tests')),
            step(call('edit_file', **FIX)), step(call('run_tests')),
            step(call('finish', summary='ok', result='geaendert', changed_files=['calc.py', 'tests/test_more.py']))]
    model = ScriptedModel(plan)
    agent = Agent(cfg, model, repo)
    agent.run('Repariere add, mit Tests')
    task = model.requests[0]['messages'][1]['content']
    assert 'test inventory at start: 2 tests (pytest --collect-only)' in task
    answers = [m['content'] for m in model.requests[-1]['messages'] if m['role'] == 'tool' and m['content'].startswith('Tests')]
    red, green = answers
    head = red.split('\n\nAusgabe:', 1)[0]
    assert 'Fakten: 3 passed, 1 failed · beim Start 2 Tests · neue Testfunktionen +2 (tests/test_more.py +2)' in head
    assert 'Fehlgeschlagen (1):\n- tests/test_calc.py::test_add @ tests/test_calc.py:5 – assert -1 == 5' in head
    assert green.splitlines()[1] == 'Fakten: 4 passed · beim Start 2 Tests · neue Testfunktionen +2 (tests/test_more.py +2)'
    stored = json.loads((agent.run_dir / 'session.json').read_text())['facts']
    assert stored['tests_at_start'] == 2 and stored['tests'][0]['failed'][0][0] == 'tests/test_calc.py::test_add'


def test_notes_write_answer_carries_the_test_facts(repo, cfg):
    plan = [step(call('run_tests')), step(call('notes_write', text='- [ ] add reparieren')),
            step(call('finish', summary='x', result='keine_aenderung_noetig'))]
    model = ScriptedModel(plan)
    Agent(cfg, model, repo).run('Schau')
    answer = next(m['content'] for m in model.requests[-1]['messages'] if m['role'] == 'tool'
                  and m['content'].startswith('Notizblock gespeichert'))
    assert 'Tests: rot (exit 1)' in answer and '1 passed, 1 failed' in answer
    assert 'test inventory at start: 2 tests' in answer and 'neue Testfunktionen ±0' in answer
