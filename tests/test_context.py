"""Context budget: offloading, notes turn, compaction with keep-recent, clean replay."""
from kch.agent import Agent
from kch.config import Config
from kch.model import ContextLengthError, ScriptedModel
from kch.prompt import NOTES_TURN

from conftest import call, estimate, last_user, step


def small_cfg(tmp_path, **kw):
    # A 12000-token window: trigger 9086, low water 6057, keep-recent 1600 tokens.
    return Config(sandbox='none', state_dir=str(tmp_path / 'state'), context_window=12000,
                  inline_result_chars=4000, keep_recent_tool_results=2, **kw)


def chatty_script(stop_after=30, think=1):
    """Reads chunks of output each step, writes notes when asked, finishes at the end."""
    def script(messages, tools, i):
        tokens = estimate(messages)
        if last_user(messages).startswith('[Kontextgrenze]'):
            return step(call('notes_write', text=f'## Ziel\nLogausgabe auswerten\n## Plan\nSchritt {i}\n'
                                                 f'- gelesen bis Schritt {i} [big.log:1]'),
                        reasoning='Notizen sichern', prompt_tokens=tokens)
        if i >= stop_after:
            return step(call('finish', summary='ausgewertet', result='keine_aenderung_noetig'), prompt_tokens=tokens)
        return step(call('shell', command=f'python3 -c "print(\'zeile{i} \' * 600)"'),
                    reasoning=f'Gedanke {i} ' * think, prompt_tokens=tokens)
    return script


def test_compaction_keeps_notepad_recent_tail_and_reasoning(repo, tmp_path):
    model = ScriptedModel(chatty_script(think=250))
    agent = Agent(small_cfg(tmp_path), model, repo)
    result = agent.run('Werte Logs aus')
    assert result.compactions >= 1
    notes_requests = [r for r in model.requests if last_user(r['messages']).startswith(NOTES_TURN)]
    assert notes_requests and not notes_requests[0]['strip_reasoning']
    # Replay is clean: the notes turn still carries the reasoning of earlier turns.
    assert any(m.get('reasoning_content') for m in notes_requests[0]['messages'] if m['role'] == 'assistant')
    after = next(r['messages'] for r in model.requests
                 if any(m['role'] == 'user' and m['content'].startswith('[Kontext kompaktiert') for m in r['messages']))
    boundary = next(m['content'] for m in after if m['content'].startswith('[Kontext kompaktiert'))
    assert 'Logausgabe auswerten' in boundary and 'gelesen bis Schritt' in boundary  # notepad survives verbatim
    assert after[0]['role'] == 'system' and after[1]['content'].startswith('Auftrag')
    # The notes turn itself is not replayed; the recent tail is whole groups with reasoning.
    assert not any(m['role'] == 'user' and m['content'].startswith(NOTES_TURN) for m in after)
    tail = after[3:]
    assert tail and tail[0]['role'] == 'assistant'
    assert all(m.get('reasoning_content') for m in tail if m['role'] == 'assistant')
    ids = {c['id'] for m in tail for c in m.get('tool_calls') or []}
    assert all(m['tool_call_id'] in ids for m in tail if m['role'] == 'tool')  # no orphan results
    # The newest tool result before the boundary is still there in full.
    assert any('zeile' in m['content'] and not m['content'].startswith('[ausgelagert') for m in tail if m['role'] == 'tool')
    assert 'Logausgabe auswerten' in result.report


def test_old_results_offloaded_and_readable(repo, tmp_path):
    model = ScriptedModel(chatty_script(stop_after=20))
    agent = Agent(small_cfg(tmp_path), model, repo)
    agent.run('Werte Logs aus')
    assert agent.facts.offloaded >= 1
    stubs = [m['content'] for r in model.requests for m in r['messages']
             if m['role'] == 'tool' and m['content'].startswith('[ausgelagert')]
    assert stubs and "read_output(id='T" in stubs[0]
    ident = stubs[0].split(': ')[1].split(' ')[0]
    assert 'zeile' in agent.store.get(ident)


def test_notes_turn_retries_once_without_reasoning_on_length_error(repo, tmp_path):
    def fail(messages, strip):
        if last_user(messages).startswith(NOTES_TURN) and not strip:
            return ContextLengthError('maximum context length exceeded')
        return None
    model = ScriptedModel(chatty_script(think=250), fail_with=fail)
    result = Agent(small_cfg(tmp_path), model, repo).run('Werte Logs aus')
    retry = [r for r in model.requests if r['strip_reasoning']]
    assert retry and all(last_user(r['messages']).startswith(NOTES_TURN) for r in retry)
    assert not any(m.get('reasoning_content') for m in retry[0]['messages'])
    # Normal steps after it replay reasoning again.
    later = model.requests[model.requests.index(retry[0]) + 1]
    assert not later['strip_reasoning']
    assert result.compactions >= 1


def test_only_notes_write_runs_in_notes_turn(repo, tmp_path):
    def script(messages, tools, i):
        tokens = estimate(messages)
        if last_user(messages).startswith(NOTES_TURN):
            return step(call('write_file', path='x.txt', content='nein'),
                        call('notes_write', text='z'), prompt_tokens=tokens)
        if i >= 30:
            return step(call('finish', summary='s', result='keine_aenderung_noetig'), prompt_tokens=tokens)
        return step(call('shell', command='python3 -c "print(\'y\' * 5000)"'), reasoning='r ' * 1200,
                    prompt_tokens=tokens)
    agent = Agent(small_cfg(tmp_path), ScriptedModel(script), repo)
    agent.run('t')
    assert not (repo / 'x.txt').exists()
    assert agent.notepad.text == 'z'


def test_turn_budget_stores_results_beyond_budget(repo, cfg):
    cfg.inline_result_chars = 12000
    big = 'python3 -c "print(\'a\' * 11000)"'
    script = [step(*[call('shell', command=big) for _ in range(4)]),
              step(call('finish', summary='s', result='keine_aenderung_noetig'))]
    model = ScriptedModel(script)
    agent = Agent(cfg, model, repo)
    agent.run('t')
    results = [m for m in model.requests[1]['messages'] if m['role'] == 'tool']
    assert sum(len(m['content']) for m in results) <= cfg.turn_budget_chars
    assert 'gespeichert' in results[-1]['content'] or 'read_output' in results[-1]['content']


def test_derived_budget_for_150k():
    cfg = Config()
    assert cfg.trigger_tokens == 113572
    assert cfg.reply_tokens == 21428
    assert cfg.turn_budget_chars == 30000
    assert cfg.keep_recent_budget() == 20000
