"""Final check: deterministic findings as the answer to the first finish (no message of their own), exactly one
correction, honest report."""
from kch.agent import Agent
from kch.model import ScriptedModel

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
            return step(call('finish', summary='add korrigiert, Tests grün', result='geaendert',
                             changed_files=['calc.py']))
        if i == 0:
            return step(call('notes_write', text='## Ziel\nadd reparieren\n## Plan\nedit, test'),
                        call('edit_file', **FIX), reasoning='Bug in add gefunden')
        return step(call('finish', summary='fertig', result='geaendert', changed_files=['calc.py']))

    model = ScriptedModel(script)
    result = Agent(cfg, model, repo).run('Repariere add')
    assert result.correction_turns == 1
    assert [f.code for f in result.findings_before] == ['K5']
    assert result.findings_after == []
    assert result.status == 'abgeschlossen'
    assert 'green' in result.report and 'add reparieren' in result.report
    sent = model.requests[-1]['messages']
    assert not any(m['role'] == 'user' and 'Endkontrolle' in m['content'] for m in sent)  # no correction message
    assert sent[-1]['role'] == 'tool' or sent[-2]['role'] == 'tool'


def test_never_more_than_one_correction(repo, cfg):
    # The model keeps finishing without testing: one answer with findings, then an honest report.
    model = ScriptedModel(lambda m, t, i: step(call('edit_file', **FIX)) if i == 0 else
                          step(call('finish', summary='fertig', result='geaendert')))
    agent = Agent(cfg, model, repo)
    result = agent.run('Repariere add')
    sent = model.requests[-1]['messages']
    assert sum(1 for m in sent if m['role'] == 'tool' and m['content'].startswith(FINDINGS)) == 1
    assert result.correction_turns == 1
    assert result.status == 'abgeschlossen_mit_offenen_punkten'
    assert any(f.code == 'K5' for f in result.findings_after)
    assert 'Endkontrolle: [K5]' in result.report  # visible open point
    assert len(model.requests) == 3  # edit, finish, finish – no loop
    assert agent.messages[-1]['content'].startswith('Completion accepted; open according to the final check')


def test_clean_run_has_no_correction(repo, cfg):
    script = [step(call('edit_file', **FIX)), step(call('run_tests'), call('git_diff')),
              step(call('finish', summary='ok', result='geaendert', changed_files=['calc.py']))]
    result = Agent(cfg, ScriptedModel(script), repo).run('Repariere add')
    assert result.correction_turns == 0 and result.status == 'abgeschlossen'


def test_claim_and_syntax_findings(repo, cfg):
    script = [step(call('write_file', path='broken.py', content='def x(:\n')),
              step(call('finish', summary='nichts geändert', result='keine_aenderung_noetig',
                        changed_files=['other.py']))]
    result = Agent(cfg, ScriptedModel(script + [step(call('finish', summary='s', result='geaendert'))]), repo).run('x')
    codes = {f.code for f in result.findings_before}
    assert {'K1', 'K3', 'K5'} <= codes and 'K2' not in codes  # K2 deleted in 0.4.2
    k1 = ' '.join(f.text for f in result.findings_before if f.code == 'K1')
    assert 'broken.py' in k1 and 'other.py' in k1


def test_analysis_task_without_changes_is_clean(repo, cfg):
    script = [step(call('read_file', path='calc.py')),
              step(call('finish', summary='add subtrahiert statt addiert', result='keine_aenderung_noetig'))]
    result = Agent(cfg, ScriptedModel(script), repo).run('Analysiere add')
    assert result.status == 'abgeschlossen' and result.correction_turns == 0


def test_plain_answer_ends_the_task_without_a_correction(repo, cfg):
    """A reply without a tool call ends the task (system prompt); there is no finish to answer, so the
    findings are open points of the report."""
    script = [step(call('edit_file', **FIX)), step(content='Fertig.')]
    result = Agent(cfg, ScriptedModel(script), repo).run('Repariere add')
    # 0.4.4 (kch run): a plain answer gets the same decision as finish – one correction, then the facts stay open
    assert result.correction_turns == 1 and result.status == 'abgeschlossen_mit_offenen_punkten'
    assert 'ohne finish-Aufruf beendet' in result.report and 'Endkontrolle: [K5]' in result.report
