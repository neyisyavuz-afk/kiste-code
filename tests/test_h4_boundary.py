"""H4 – the compaction boundary carries structure instead of prose: the diff stat of the task, the outline of
every changed file (symbols + lines) and the test facts (H1), within ~2k tokens; what does not fit is named
with the call that shows it."""
from kch.agent import Agent
from kch.config import Config
from kch.model import ScriptedModel
from kch.prompt import NOTES_TURN

from conftest import PYTEST, call, step

MODULE = 'class Konto:\n    def buche(self, betrag):\n        return betrag\n\n\ndef summe(werte):\n    return sum(werte)\n'


def _boundary(agent):
    return next(m['content'] for m in agent.messages if m.get('_boundary'))


def _agent(cfg, repo):
    def script(messages, tools, i):
        if [m for m in messages if m['role'] == 'user'][-1]['content'].startswith(NOTES_TURN):
            return step(call('notes_write', text='weiter mit summe'))
        return step(call('finish', summary='x', result='geaendert'))
    agent = Agent(cfg, ScriptedModel(script), repo)
    agent.start_messages('Konto bauen')
    agent.tasks = ['Konto bauen']
    return agent


def test_boundary_has_diff_stat_outlines_and_test_facts(repo, cfg):
    agent = _agent(cfg, repo)
    (repo / 'konto.py').write_text(MODULE)
    (repo / 'calc.py').write_text((repo / 'calc.py').read_text().replace('a - b', 'a + b'))
    agent._compact(99999)
    agent.close()
    text = _boundary(agent)
    assert '# Geänderte Dateien (git diff --stat gegen den Auftragsbeginn)' in text
    assert 'calc.py | 2 +-' in text and 'neu: konto.py (7 Zeilen)' in text
    assert '## konto.py (7 Zeilen)' in text and 'class Konto' in text and 'def buche(self, betrag)' in text
    assert '    6-7     def summe(werte)' in text
    assert '## calc.py (6 Zeilen)' in text and '1-2     def add(a, b)' in text
    assert 'Testbestand beim Start: 2 Tests' in text  # the H1 facts are part of the boundary's system facts
    assert len(text) < 9000


def test_large_outlines_stay_within_the_budget_and_name_the_rest(repo, cfg):
    agent = _agent(cfg, repo)
    for n in range(30):
        body = ''.join(f'class K{k}:\n' + ''.join(f'    def m{j}(self):\n        return {j}\n' for j in range(8))
                       for k in range(6))
        (repo / f'mod_{n:02d}.py').write_text(body)
    agent._compact(99999)
    agent.close()
    text = _boundary(agent)
    structure = text.split('# Geänderte Dateien (git diff --stat', 1)[1]
    assert len(structure) < 7000
    assert "… weitere Symbole: outline(path='mod_00.py')" in structure or 'outline(path=…) zeigt sie' in structure
    assert 'weitere Datei(en) ohne Gliederung' in structure
