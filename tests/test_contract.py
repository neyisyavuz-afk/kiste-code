"""General levers from the bench analysis, part of the final check and tool feedback – K8 duplicate test
names (AST) and the edit hint of a whole-file rewrite. No rule of a bench task (transactions, parsers, module
sizes) is in the harness. (K9, the test hint and the plan hint of 0.3 are replaced by the test facts.)"""
from kiste_code.agent import Agent
from kiste_code.facts import count_tests
from kiste_code.finalcheck import duplicate_tests
from kiste_code.model import ScriptedModel
from kiste_code.tools import rewrite_hint

from conftest import call, step

DUP = '''from calc import add


def test_add():
    assert add(2, 3) == 5


def test_add():
    assert add(1, 1) == 2
'''
FIX = dict(path='calc.py', old_string='    return a - b', new_string='    return a + b')


def test_duplicate_tests_and_counts(tmp_path):
    path = tmp_path / 'test_x.py'
    path.write_text(DUP + '\n\nclass TestK:\n    def test_a(self): pass\n    def test_a(self): pass\n    def test_b(self): pass\n')
    assert duplicate_tests(path) == [('test_add', [4, 8]), ('test_a', [13, 14])]
    assert count_tests(path.read_text()) == 3  # test_add, test_a, test_b (unique names per scope)


def _run(cfg, repo, edits, summary):
    script = [step(call('edit_file', **FIX))] + [step(c) for c in edits] + [
        step(call('run_tests'), call('git_diff')),
        step(call('finish', summary=summary, result='geaendert',
                  changed_files=['calc.py', *[c.arguments and __import__('json').loads(c.arguments)['path'] for c in edits]]))]
    model = ScriptedModel(script + [step(call('finish', summary='fixed', result='geaendert'))])
    agent = Agent(cfg, model, repo)
    result = agent.run('Fix add and add tests')
    return result, model


def test_k8_duplicate_test_name_in_a_changed_test_file(repo, cfg):
    new_test = call('write_file', path='tests/test_more.py', content=DUP)
    result, model = _run(cfg, repo, [new_test], 'add fixed, 2 new tests')
    assert any(f.code == 'K8' and 'test_add more than once' in f.text for f in result.findings_before), result.findings_before
    assert result.status == 'abgeschlossen_mit_offenen_punkten'  # still there after the one correction turn: open


def test_rewrite_hint_names_the_targeted_tools():
    before = ''.join(f'line {i}\n' for i in range(60))
    hint = rewrite_hint('a.txt', before, 1)
    assert '60 lines' in hint and 'only 1 lines' in hint and 'edit_file' in hint
    assert rewrite_hint('a.txt', before, 60) == ''     # really a new content
    assert rewrite_hint('a.txt', 'short\n', 1) == ''           # small files: no hint
