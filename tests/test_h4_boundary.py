"""H4 – the compaction boundary carries structure instead of prose: the diff stat of the task, the outline of
every changed file (symbols + lines) and the test facts (H1), within ~2k tokens; what does not fit is named
with the call that shows it."""
from kiste_code.agent import Agent
from kiste_code.config import Config
from kiste_code.model import ScriptedModel
from kiste_code.prompt import NOTES_TURN

from conftest import PYTEST, call, step

MODULE = 'class Konto:\n    def buche(self, betrag):\n        return betrag\n\n\ndef summe(werte):\n    return sum(werte)\n'


def _boundary(agent):
    return next(m['content'] for m in agent.messages if m.get('_boundary'))


def _agent(cfg, repo):
    def script(messages, tools, i):
        if [m for m in messages if m['role'] == 'user'][-1]['content'].startswith(NOTES_TURN):
            return step(call('notes_write', text='continue with summe'))
        return step(call('finish', summary='x', result='changed'))
    agent = Agent(cfg, ScriptedModel(script), repo)
    agent.start_messages('Build Konto')
    agent.tasks = ['Build Konto']
    return agent


def test_boundary_has_diff_stat_outlines_and_test_facts(repo, cfg):
    agent = _agent(cfg, repo)
    (repo / 'konto.py').write_text(MODULE)
    (repo / 'calc.py').write_text((repo / 'calc.py').read_text().replace('a - b', 'a + b'))
    agent._compact(99999)
    agent.close()
    text = _boundary(agent)
    assert '# Changed files (git diff --stat against the task\'s start)' in text
    assert 'calc.py | 2 +-' in text and 'new: konto.py (7 lines)' in text
    assert '## konto.py (7 lines)' in text and 'class Konto' in text and 'def buche(self, betrag)' in text
    assert '    6-7     def summe(werte)' in text
    assert '## calc.py (6 lines)' in text and '1-2     def add(a, b)' in text
    assert 'test inventory at start: 2 tests' in text  # the H1 facts are part of the boundary's system facts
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
    structure = text.split('# Changed files (git diff --stat', 1)[1]
    assert len(structure) < 7000
    assert "… more symbols: outline(path='mod_00.py')" in structure or 'outline(path=…) shows them' in structure
    assert 'more file(s) without outline' in structure


def test_files_in_another_encoding_keep_their_size_and_outline(repo, cfg):
    agent = _agent(cfg, repo)
    (repo / 'prices.py').write_bytes('# -*- coding: latin-1 -*-\ndef size():\n    return "größe"\n'.encode('latin-1'))
    (repo / 'logo.png').write_bytes(b'\x89PNG\r\n\x00\x00\n\n')
    agent._compact(99999)
    agent.close()
    text = _boundary(agent)
    assert 'new: prices.py (3 lines)' in text and '## prices.py (3 lines)\n    2-3     def size()' in text
    assert 'new: logo.png (no text file)' in text and '0 lines' not in text
