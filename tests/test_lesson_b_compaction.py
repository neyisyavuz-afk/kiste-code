"""B: compaction keeps cores of dropped results, huge outputs stored, task text once, user messages kept."""
import re
import pytest
from kiste_code import prompt
from kiste_code.agent import Agent
from kiste_code.config import Config
from kiste_code.mentions import ATTACHED_HEAD
from kiste_code.model import ScriptedModel
from conftest import last_user
def _tiny(repo, tmp_path, **over):
    cfg = Config(sandbox='none', state_dir=str(tmp_path / 'state'), base_url='http://127.0.0.1:1/v1',
                 model='test-model', **{'context_window': 12000, 'keep_recent_tokens': 100, **over})
    return Agent(cfg, ScriptedModel([]), repo)
def _tool(cid, name, args, content, label=None):
    return ({'role': 'assistant', 'content': '', 'tool_calls': [
        {'id': cid, 'type': 'function', 'function': {'name': name, 'arguments': args}}]},
            {'role': 'tool', 'tool_call_id': cid, 'content': content, '_label': label or f'{name}({args})'})
def test_compaction_keeps_cores_of_all_dropped_results_and_stores_huge_ones(repo, tmp_path):
    agent = _tiny(repo, tmp_path)
    agent.tasks = ['UNIQUE_TASK_987 do work']
    agent.start_messages('UNIQUE_TASK_987 do work')
    a1, t1 = _tool('c1', 'read_file', '{"path": "calc.py"}', 'calc.py lines 1–6 of 6\n    1| def add', 'read_file({"path": "calc.py"})')
    a2, t2 = _tool('c2', 'shell', '{"command": "false"}', 'Error: boom details', 'shell({"command": "false"})')
    huge = 'x' * 50000
    a3, t3 = _tool('c3', 'shell', '{"command": "big"}', huge, 'shell({"command": "big"})')
    a4, t4 = _tool('c4', 'read_file', '{"path": "latest.py"}', 'latest result marker', 'read_file({"path": "latest.py"})')
    agent.messages += [a1, t1, a2, t2, a3, t3, a4, t4]
    agent._notes_turn = lambda: ''
    agent._compact(agent.meter.tokens(agent.messages))
    boundary = next(m['content'] for m in agent.messages if m.get('_boundary'))
    assert 'Earlier tool results' in boundary and 'Error: boom details' in boundary
    assert 'read_file({"path": "calc.py"})' in boundary and 'calc.py lines 1–6 of 6' in boundary
    assert 'shell({"command": "big"})' in boundary and 'x' * 200 not in boundary
    results_section = boundary.split('# Earlier tool results', 1)[1]
    assert results_section.index('Error: boom details') < results_section.index('read_file({"path": "calc.py"})')
    ids = [ident for ident in agent.store.ids() if agent.store.get(ident) == huge]
    assert ids and f"read_output(id='{ids[0]}'" in boundary
    assert any(m.get('role') == 'tool' and m.get('content') == 'latest result marker' for m in agent.messages)
    from kiste_code.context import BOUNDARY_LISTS_CHARS
    results_text = results_section.split('\n\n# ', 1)[0]
    assert len(results_text) <= BOUNDARY_LISTS_CHARS
    assert sum(str(m.get('content') or '').count('UNIQUE_TASK_987') for m in agent.messages) == 1
    agent.close()
def test_followup_task_message_stays_in_history_and_boundary_names_it_only_when_missing(repo, tmp_path):
    agent = _tiny(repo, tmp_path, context_window=32768, keep_recent_tokens=20000)
    agent.tasks = ['FIRST_TASK_111', 'SECOND_TASK_222']
    agent.start_messages('FIRST_TASK_111')
    agent.messages.append({'role': 'user', '_task': True, '_task_no': 2,
                           'content': 'Follow-up task (same session, the state so far stays):\nSECOND_TASK_222\n\n'
                                      'The human undid the file changes (calc.py). Read the files again.'})
    a, t = _tool('c1', 'read_file', '{"path": "calc.py"}', 'calc.py lines 1–6 of 6', 'read_file({"path": "calc.py"})')
    agent.messages += [a, t]
    agent._notes_turn = lambda: ''
    agent._compact(agent.meter.tokens(agent.messages))
    all_text = '\n'.join(str(m.get('content') or '') for m in agent.messages)
    assert all_text.count('SECOND_TASK_222') == 1 and 'The human undid the file changes' in all_text
    boundary = next(m['content'] for m in agent.messages if m.get('_boundary'))
    assert '# Current follow-up task' not in boundary
    agent.close()
    other = _tiny(repo, tmp_path)
    other.tasks = ['FIRST_TASK_111', 'SECOND_TASK_222']
    other.start_messages('FIRST_TASK_111')
    other._notes_turn = lambda: ''
    other._compact(other.meter.tokens(other.messages))
    text = next(m['content'] for m in other.messages if m.get('_boundary'))
    assert '# Current follow-up task' in text and text.count('SECOND_TASK_222') == 1
    other.close()
def test_cores_survive_several_compactions_within_the_budget_and_name_a_readable_rest(repo, tmp_path):
    agent = _tiny(repo, tmp_path)
    agent.tasks = ['TASK_A']
    agent.start_messages('TASK_A')
    a, t = _tool('c0', 'shell', '{"command": "false"}', 'Error: FIRST_ERR', 'shell({"command": "false"})')
    agent.messages += [a, t]
    for i in range(1, 70):
        a, t = _tool(f'c{i}', 'read_file', '{"path": "many.py"}', 'y' * 4000, f'read_file({i})')
        agent.messages += [a, t]
    agent._notes_turn = lambda: ''
    agent._compact(1)
    boundary = next(m['content'] for m in agent.messages if m.get('_boundary'))
    assert 'FIRST_ERR' in boundary and 'more stored result(s): read_output(id=' in boundary
    assert len(boundary.split('# Earlier tool results', 1)[1].split('\n\n# ', 1)[0]) <= 4000
    for i in range(100, 170):
        a, t = _tool(f'd{i}', 'read_file', '{"path": "many.py"}', 'z' * 4000, f'read_file({i})')
        agent.messages += [a, t]
    agent._compact(1)
    boundary = next(m['content'] for m in agent.messages if m.get('_boundary'))
    assert 'FIRST_ERR' in boundary
    assert 'TASK_A' in boundary or sum(str(m.get('content') or '').count('TASK_A') for m in agent.messages) == 1
    agent.close()
def test_select_tail_is_near_linear_and_ordered():
    from kiste_code.context import select_tail
    messages = [{'role': 'system', 'content': 's'}, {'role': 'user', 'content': 'task'}]
    messages += [{'role': 'assistant', 'content': f'answer {i}'} for i in range(4000)]
    messages.append({'role': 'user', 'content': 'next task'})
    tail = select_tail(messages, 2, budget_tokens=10 ** 9, ratio=1.0)
    assert len(tail) == len(messages) - 2 and tail[0] is messages[2] and tail[-1] is messages[-1]
def _session(repo, tmp_path, window, tasks, steps=3, image=False):
    """A session of ``tasks`` (message texts) with ``steps`` tool results each, compacted whenever the trigger is reached."""
    cfg = Config(sandbox='none', state_dir=str(tmp_path / 'state'), base_url='http://127.0.0.1:1/v1',
                 model='test-model', context_window=window)
    agent = Agent(cfg, ScriptedModel([]), repo)
    agent._notes_turn = lambda: ''
    after = []
    for n, text in enumerate(tasks, 1):
        if n == 1:
            agent.start_messages(text)
        else:
            agent.messages.append({'role': 'user', '_task': True, '_task_no': n, 'content': prompt.followup_message(text)})
        agent.tasks.append(text)
        for i in range(steps):
            agent.messages += _tool(f'c{n}_{i}', 'read_file', '{"path": "calc.py"}', f'result {n}.{i} ' + 'y' * 1500)
            if image:
                agent.messages += [{'role': 'user', '_image': 'shot.png', 'content': [
                    {'type': 'text', 'text': 'shot'}, {'type': 'image_url', 'image_url': {'url': 'x'}}]},
                    {'role': 'user', 'content': '[Note] Call the next tool.'}]
            count = agent.facts.compactions
            agent.steps_since_compaction = 9
            agent._manage_context()
            if agent.facts.compactions > count:
                after.append(agent.meter.tokens(agent.messages))
                assert any(f'result {n}.{i} ' in str(m.get('content')) for m in agent.messages if m['role'] == 'tool')
    return agent, after
def _reads(agent, marker):
    """The marker stands in the context or in an output that the context names with a working call."""
    text = '\n'.join(str(m.get('content') or '') for m in agent.messages)
    if marker in text:
        return True
    for ident in set(re.findall(r"read_output\(id='(T\d+)'", text)) | set(re.findall(r'(?<=[ ,(])T\d+(?=[,)])', text)):
        if marker in agent.store.get(ident):
            return True
    return False
@pytest.mark.parametrize('window,tasks', [
    (32768, [f'WISH_{i} here is the log\n' + 'log line abc\n' * 600 for i in range(12)]),          # pasted logs
    (32768, ['WISH_0 small', 'WISH_1 look\n' + 'log line abc def\n' * 2400] + [f'WISH_{i} more' for i in range(2, 8)]),
    (32768, ['WISH_0 look\n' + 'log line abc def\n' * 2400] + [f'WISH_{i} more' for i in range(1, 6)]),  # 40k first
    (32768, [f'WISH_{i} look\n' + 'log line abc def\n' * 2400 for i in range(4)]),                        # 40k each
    (32768, [f'WISH_{i} check it{ATTACHED_HEAD}\n## a.py\n' + 'code line\n' * 2000 for i in range(8)]),  # @file
    (150000, [f'WISH_{i} here is the log\n' + 'log line abc\n' * 1500 for i in range(30)])])
def test_compaction_converges_with_long_human_messages_and_loses_none(repo, tmp_path, window, tasks):
    agent, after = _session(repo, tmp_path, window, tasks)
    assert after and max(after) < agent.cfg.low_water_tokens
    for i in range(len(tasks)):
        assert _reads(agent, f'WISH_{i} '), i
    agent.messages += [dict(m) for m in _tool('last', 'shell', '{"command": "x"}', 'ok')]
    agent._compact(agent.meter.tokens(agent.messages))  # the current task stands in the context itself
    assert any(f'WISH_{len(tasks) - 1} ' in str(m.get('content')) for m in agent.messages if m['role'] == 'user')
    agent.close()
def test_screenshots_and_nudges_are_no_human_messages(repo, tmp_path):
    agent, after = _session(repo, tmp_path, 32768, ['Build the page'], steps=40, image=True)
    assert after and max(after) < agent.cfg.low_water_tokens
    assert sum(isinstance(m.get('content'), list) for m in agent.messages) < 10
    agent.close()
def test_current_task_that_does_not_fit_is_named_after_the_older_ones(repo, tmp_path):
    """The boundary holds the current task's text, the undo note and the call for its attachment; no older task message
    may follow it in the history (it would read as the newest request)."""
    agent = _tiny(repo, tmp_path)
    agent._notes_turn = lambda: ''
    agent.start_messages('FIRST')
    agent.tasks = ['FIRST', 'OLDER never touch config.py', 'CURRENT check @big.py']
    agent.messages.append({'role': 'user', '_task': True, '_task_no': 2, 'content': prompt.followup_message(agent.tasks[1])})
    agent.messages.append({'role': 'user', '_task': True, '_task_no': 3, 'content': prompt.UNDO_NOTE.format(files='calc.py')
                           + prompt.followup_message(agent.tasks[2] + ATTACHED_HEAD + '\n## big.py\n' + 'ATTACHED\n' * 900)})
    agent.messages += _tool('c1', 'shell', '{"command": "x"}', 'ok')
    for _ in range(2):  # the second compaction finds the message in the store only
        agent._compact(1)
        assert not any(m.get('_task') for m in agent.messages[2:])
        boundary = next(m['content'] for m in agent.messages if m.get('_boundary'))
        older, current = boundary.split('# Current follow-up task')
        assert 'OLDER never touch config.py' in older and 'CURRENT' not in older.split('# Earlier messages')[1]
        assert 'CURRENT check @big.py' in current and 'The human undid' in current and 'ATTACHED\n' not in current
        ident = re.search(r"attached files: read_output\(id='(T\d+)'\)", current).group(1)
        assert 'ATTACHED\n' in agent.store.get(ident)
    agent.close()
def test_resumed_session_without_marks_keeps_its_human_messages(repo, tmp_path):
    agent, _ = _session(repo, tmp_path, 32768, [f'WISH_{i} small' for i in range(4)], steps=1)
    for m in agent.messages:
        m.pop('_task', None), m.pop('_task_no', None)
    agent.save_session()
    agent.close()
    again = Agent.resume(agent.cfg, ScriptedModel([]), agent.run_dir)
    again._notes_turn = lambda: ''
    assert [m.get('_task_no') for m in again.messages[2:] if m['role'] == 'user'] == [2, 3, 4]
    again._compact(1)
    assert all(_reads(again, f'WISH_{i} ') for i in range(4))
    again.close()
def test_select_tail_prefers_human_tasks_and_keeps_the_newest_step():
    from kiste_code.context import select_tail
    def task(text):
        return {'role': 'user', '_task': True, 'content': text}
    step = [dict(m) for m in _tool('c1', 'shell', '{}', 'r' * 9000)]
    nudge = {'role': 'user', 'content': 'n' * 900}
    head = [{'role': 'system', 'content': 's'}, task('first')]
    old, new, long = task('old'), task('new'), task('x' * 9000)
    # the newest step stays although a nudge after it and a task message already fill the budget
    assert select_tail([*head, old, *step, nudge, new], 2, 300) == [old, *step, nudge, new]
    # an older long task message is left out, smaller ones around it stay
    assert select_tail([*head, old, long, *step, new], 2, 300) == [old, *step, new]
    # the newest does not fit: no older one may stand after the boundary that names it
    assert select_tail([*head, old, long, *step], 2, 300) == step
