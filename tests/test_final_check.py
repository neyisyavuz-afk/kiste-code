"""Final check: deterministic findings as the answer to the first finish (no message of their own), exactly one
correction, honest report."""
import pytest

from kiste_code.agent import Agent
from kiste_code.finalcheck import run_checks, signature_breaks
from kiste_code.model import ScriptedModel

from conftest import FINDINGS, call, finish_findings, step

FIX = dict(path='calc.py', old_string='    return a - b', new_string='    return a + b')


def test_findings_are_the_answer_to_finish_then_clean(repo, cfg):
    def script(messages, tools, i):
        answer = finish_findings(messages)
        if answer or any(m['role'] == 'tool' and str(m['content']).startswith(FINDINGS) for m in messages):
            if answer:
                assert '[K5]' in answer  # concrete findings, not a generic nudge
                assert messages[-2]['role'] == 'assistant' and messages[-2]['tool_calls'][0]['function']['name'] == 'finish'
            if not any(m['role'] == 'tool' and m['content'].startswith('Tests') for m in messages[-6:]):
                return step(call('run_tests'))
            if not any(m['role'] == 'tool' and m['content'].startswith('Diff') for m in messages[-6:]):
                return step(call('git_diff'))
            return step(call('finish', summary='add fixed, tests green', result='changed',
                             changed_files=['calc.py']))
        if i == 0:
            return step(call('notes_write', text='## Ziel\nfix add\n## Plan\nedit, test'),
                        call('edit_file', **FIX), reasoning='Found the bug in add')
        return step(call('finish', summary='done', result='changed', changed_files=['calc.py']))

    model = ScriptedModel(script)
    result = Agent(cfg, model, repo).run('Fix add')
    assert result.correction_turns == 1
    assert [f.code for f in result.findings_before] == ['K5']
    assert result.findings_after == []
    assert result.status == 'completed'
    assert 'green' in result.report and 'fix add' in result.report
    sent = model.requests[-1]['messages']
    assert not any(m['role'] == 'user' and 'Final check' in m['content'] for m in sent)  # no correction message
    assert sent[-1]['role'] == 'tool' or sent[-2]['role'] == 'tool'


def test_never_more_than_one_correction(repo, cfg):
    # The model keeps finishing without testing: one answer with findings, then an honest report.
    model = ScriptedModel(lambda m, t, i: step(call('edit_file', **FIX)) if i == 0 else
                          step(call('finish', summary='done', result='changed')))
    agent = Agent(cfg, model, repo)
    result = agent.run('Fix add')
    sent = model.requests[-1]['messages']
    assert sum(1 for m in sent if m['role'] == 'tool' and m['content'].startswith(FINDINGS)) == 1
    assert result.correction_turns == 1
    assert result.status == 'completed_with_open_points'
    assert any(f.code == 'K5' for f in result.findings_after)
    assert 'final check: [K5]' in result.report  # visible open point
    assert len(model.requests) == 3  # edit, finish, finish – no loop
    assert agent.messages[-1]['content'].startswith('Completion accepted; open according to the final check')


def test_clean_run_has_no_correction(repo, cfg):
    script = [step(call('edit_file', **FIX)), step(call('run_tests'), call('git_diff')),
              step(call('finish', summary='ok', result='changed', changed_files=['calc.py']))]
    result = Agent(cfg, ScriptedModel(script), repo).run('Fix add')
    assert result.correction_turns == 0 and result.status == 'completed'


def test_claim_and_syntax_findings(repo, cfg):
    script = [step(call('write_file', path='broken.py', content='def x(:\n')),
              step(call('finish', summary='nothing changed', result='no_change_needed',
                        changed_files=['other.py']))]
    result = Agent(cfg, ScriptedModel(script + [step(call('finish', summary='s', result='changed'))]), repo).run('x')
    codes = {f.code for f in result.findings_before}
    assert {'K1', 'K3', 'K5'} <= codes and 'K2' not in codes  # K2 deleted in 0.4.2
    k1 = ' '.join(f.text for f in result.findings_before if f.code == 'K1')
    assert 'broken.py' in k1 and 'other.py' in k1


def test_analysis_task_without_changes_is_clean(repo, cfg):
    script = [step(call('read_file', path='calc.py')),
              step(call('finish', summary='add subtracts instead of adding', result='no_change_needed'))]
    result = Agent(cfg, ScriptedModel(script), repo).run('Analyze add')
    assert result.status == 'completed' and result.correction_turns == 0


def test_plain_answer_ends_the_task_without_a_correction(repo, cfg):
    """A reply without a tool call ends the task (system prompt); there is no finish to answer, so the
    findings are open points of the report."""
    script = [step(call('edit_file', **FIX)), step(content='Done.')]
    result = Agent(cfg, ScriptedModel(script), repo).run('Fix add')
    # 0.4.4 (kcode run): a plain answer gets the same decision as finish – one correction, then the facts stay open
    assert result.correction_turns == 1 and result.status == 'completed_with_open_points'
    assert 'ended without a finish call' in result.report and 'final check: [K5]' in result.report


def test_a_rename_the_task_asks_for_is_no_finding(repo, cfg):
    """Old and new name stand in the task: nothing is open or to be proved, one finish is enough."""
    script = [step(call('edit_file', **FIX)),
              step(call('edit_file', path='calc.py', old_string='def add(a, b):', new_string='def plus(a, b):')),
              step(call('write_file', path='tests/test_calc.py', content='from calc import plus\n\n\ndef test_plus():\n'
                        '    assert plus(2, 3) == 5\n')),
              step(call('run_tests')), step(call('finish', summary='fixed and renamed', result='changed'))]
    result = Agent(cfg, ScriptedModel(script), repo).run('Fix add() in calc.py and rename it to `plus` everywhere.')
    assert result.findings_before == [] and result.correction_turns == 0 and result.status == 'completed', result.report


@pytest.mark.parametrize('old, new, task, breaks', [
    ('def total(a): pass', 'def line_total(a): pass', 'rename total to line_total', []),
    ('def total(a): pass', 'def line_total(a): pass', 'fix the bug in total', ['total removed']),  # nobody asked for it
    ('def total(a): pass', 'def line_total(a): pass', 'use line_total', ['total removed']),
    ('def total(a): pass', 'def line_total(a): pass', 'rename subtotal to line_total', ['total removed']),
    ('def total(a): pass', '', 'rename total to line_total', ['total removed']),
    ('class A:\n def low(self): pass', 'class A:\n def under(self): pass', 'A.low() becomes A.under()', []),
    ('class A:\n def __init__(self, x): pass\n def low(self): pass',
     'class B:\n def __init__(self, x): pass\n def low(self): pass', 'class A is called B from now on', []),
])
def test_only_a_rename_named_in_the_task_is_asked_for(old, new, task, breaks):
    assert signature_breaks(old, new, task) == breaks


def test_a_renamed_function_with_other_parameters_is_still_named():
    found = signature_breaks('def total(a): pass', 'def line_total(a, b): pass', 'rename total to line_total')
    assert len(found) == 1 and found[0].startswith('total(a) → line_total(a, b) (new required parameter b')


def test_a_hint_alone_is_not_called_open(repo, cfg):
    """The task may ask for the change in words of its own: the answer says what then to do, and accepts it as done."""
    script = [step(call('write_file', path='calc.py', content='def add(a, b, c):\n    return a + b + c\n\n\ndef mul(a, b):\n'
                        '    return a * b\n')),
              step(call('write_file', path='tests/test_calc.py', content='from calc import add\n\n\ndef test_add():\n'
                        '    assert add(1, 2, 3) == 6\n')), step(call('run_tests')),
              step(call('finish', summary='add takes three numbers', result='changed')),
              step(call('finish', summary='add takes three numbers, as asked', result='changed'))]
    model = ScriptedModel(script)
    agent = Agent(cfg, model, repo)
    result = agent.run('add should take three numbers.')
    answer = finish_findings(model.requests[4]['messages'])
    assert '[K10, hint]' in answer and 'If the task asks for exactly this, name it in the report' in answer
    assert agent.messages[-1]['content'].startswith('Completion accepted; hints of the final check')
    assert result.status == 'completed' and '## Open points\nnone' in result.report, result.report


def test_the_checks_read_files_in_another_encoding(repo, cfg):
    agent = Agent(cfg, ScriptedModel([]), repo)
    head = '# -*- coding: latin-1 -*-\n# größe\n'
    (repo / 'calc.py').write_bytes((head + 'def add(a, b, c):\n    return a + b + c\n').encode('latin-1'))
    (repo / 'notes.txt').write_bytes('größe\n<<<<<<< ours\n1\n=======\n2\n>>>>>>> theirs\n'.encode('latin-1'))
    (repo / 'tests' / 'test_more.py').write_bytes((head + 'def test_a(): pass\ndef test_a(): pass\n').encode('latin-1'))
    found = {f.code: f.text for f in run_checks(agent.ws, agent.facts, None, baseline=agent.baseline)}
    agent.close()
    assert 'notes.txt' in found['K4'] and 'add(a, b) → add(a, b, c)' in found['K10'] and 'test_a' in found['K8'], found
