"""G: helper calls get room and retry once when cut off; a cut answer is never saved."""
from kiste_code.agent import Agent
from kiste_code.config import Config
from kiste_code.model import Reply, ScriptedModel, ToolCall
def _cfg(tmp_path, **kw):
    return Config(sandbox='none', state_dir=str(tmp_path / 'state'), context_window=12000,
                  inline_result_chars=4000, keep_recent_tool_results=2, max_reply_tokens=600, **kw)
def _notes_reply(text='## Goal\nsaved', finish_reason='tool_calls'):
    return Reply(tool_calls=[ToolCall('n1', 'notes_write', '{"text": ' + __import__('json').dumps(text) + '}')],
                 finish_reason=finish_reason)
def test_notes_turn_cut_at_full_budget_retries_once_with_more_room(repo, tmp_path):
    replies = [_notes_reply('## Goal\nhalf', 'length'), _notes_reply('## Goal\nsaved')]
    def script(messages, tools, i):
        return replies[min(i, len(replies) - 1)]
    model = ScriptedModel(script)
    agent = Agent(_cfg(tmp_path), model, repo)
    agent.tasks = ['x']
    agent.start_messages('x')
    out = agent._notes_turn()
    assert out == ''
    assert len(model.requests) == 2
    first, retry = model.requests
    assert first['max_tokens'] == 600 and not first['strip_reasoning']
    assert retry['max_tokens'] > first['max_tokens'] and retry['strip_reasoning']
    assert retry['tool_choice'] == 'notes_write'
    assert 'saved' in agent.notepad.text and 'half' not in agent.notepad.text
    events = [__import__('json').loads(line)['kind'] for line in (agent.run_dir / 'trace.jsonl').read_text().splitlines()]
    assert 'notes_turn_retry' in events
    agent.close()
def test_notes_turn_cut_twice_is_not_retried_again_and_never_saved(repo, tmp_path):
    def script(messages, tools, i):
        return _notes_reply('## Goal\nhalf', 'length')
    model = ScriptedModel(script)
    agent = Agent(_cfg(tmp_path), model, repo)
    agent.tasks = ['x']
    agent.start_messages('x')
    before = agent.notepad.text
    out = agent._notes_turn()
    assert len(model.requests) == 2  # one retry, never a loop
    assert 'cut' in out and agent.notepad.text == before
    events = [__import__('json').loads(line) for line in (agent.run_dir / 'trace.jsonl').read_text().splitlines()]
    done = [e for e in events if e['kind'] == 'notes_turn_done'][-1]
    assert done['saved'] is False
    agent.close()
