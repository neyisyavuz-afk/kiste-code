"""Long sessions against a server that misbehaves: throttling, errors in the stream, silence, cut replies, a crash or
Ctrl-C in the notes turn, a killed process – and what a boundary keeps. Every test plays the whole loop."""
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from conftest import PYTEST, call, git, step
from fake_qwen import FakeQwen, Raw, xml_call
from kiste_code import facts, prompt
from kiste_code.agent import MIN_RESULT_CHARS, Agent
from kiste_code.config import Config
from kiste_code.model import ContextLengthError, ModelError, OpenAIChatModel, ScriptedModel, _retry_after
from kiste_code.storage import OutputStore

THINK = '<think>t</think>'
READ = THINK + xml_call('read_file', path='calc.py')
FIX = THINK + xml_call('edit_file', path='calc.py', old_string='return a - b', new_string='return a + b')
DONE = THINK + xml_call('finish', summary='fixed add', result='changed', changed_files=['calc.py'])
GOOD = [READ, FIX, THINK + xml_call('run_tests'), DONE]


def error(code, message):
    return code, {'error': {'message': message, 'code': code}}


def agent_for(server, repo, tmp_path, stream=False, **over):
    cfg = Config(**{'sandbox': 'none', 'state_dir': str(tmp_path / 'state'), 'base_url': server.url, 'model': 'qwen',
                    'test_command': PYTEST + ' -q -p no:cacheprovider', **over})
    model = OpenAIChatModel(cfg, stream=stream)
    model.waits = []
    model._back_off = model.waits.append  # the waits are recorded, not slept
    return Agent(cfg, model, repo)


def many_modules(repo, count=30, lines=160):
    (repo / 'src').mkdir()
    for i in range(count):
        (repo / f'src/mod{i}.py').write_text(
            '\n'.join(f'def f{i}_{k}(a):\n    return a + {k}  # module {i} line {k} filler text here' for k in range(lines)))
    git(repo, 'add', '-A')
    git(repo, '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', 'commit', '-q', '-m', 'modules')


def in_notes_turn(body):
    return '[Context boundary]' in str(body['messages'][-1].get('content'))


def seen(body):
    return '\n'.join(str(m.get('content') or '') for m in body['messages'])


def events(agent, kind):
    rows = [json.loads(line) for line in (agent.run_dir / 'trace.jsonl').read_text(encoding='utf-8').splitlines()]
    return [row for row in rows if row['kind'] == kind]


def reading(notes, steps=25, end=None):
    """A model that reads module after module; ``notes``: its answer to a notes turn (text or a callable)."""
    state = {'step': 0}

    def script(body, i):
        if in_notes_turn(body):
            return notes(body) if callable(notes) else notes
        state['step'] += 1
        if state['step'] <= steps:
            return THINK + xml_call('read_file', path=f'src/mod{state["step"] % 30}.py', offset=1 + state['step'])
        return end or THINK + xml_call('finish', summary='read', result='no_change_needed')
    return script


NOTES = THINK + xml_call('notes_write', text='## Goal\nread all\n## Decisions\nDECISION_77 keep the API')


# ---- the model server ---------------------------------------------------------------------------
@pytest.mark.parametrize('fault', [
    error(429, 'Rate limit reached'), error(408, 'Request timeout'), error(503, 'loading model'),
    error(400, 'request (40000 tokens) exceeds the available context size (32768 tokens), try increasing it'),
    (200, {'error': {'message': 'EngineDeadError', 'code': 'internal'}})])
def test_a_passing_server_fault_does_not_end_the_task(repo, tmp_path, fault):
    server = FakeQwen(lambda body, i: fault if i == 1 else GOOD[i - (i > 1)])
    agent = agent_for(server, repo, tmp_path)
    try:
        result = agent.run('Fix add')
    finally:
        server.close()
    assert result.status == 'completed' and len(server.requests) == 5


def test_an_error_event_in_the_stream_is_sent_again(repo, tmp_path):
    server = FakeQwen(lambda body, i: GOOD[i - (i > 1)])
    whole, state = server.chunks, {'n': 0}

    def chunks(answer, body, size=7):
        state['n'] += 1
        if state['n'] == 2:
            yield {'choices': [{'index': 0, 'delta': {'content': 'half a rep'}}]}
            yield {'error': {'message': 'engine restarted', 'code': 500}}
            return
        yield from whole(answer, body, size)
    server.chunks = chunks
    agent = agent_for(server, repo, tmp_path, stream=True)
    try:
        result = agent.run('Fix add')
    finally:
        server.close()
    assert result.status == 'completed' and agent.model.waits == [2.0]
    assert not any('half a rep' in str(m.get('content')) for m in agent.messages)


def test_every_wait_for_the_server_is_told_and_traced(repo, tmp_path):
    server = FakeQwen(lambda body, i: error(429, 'Rate limit reached') if i == 0 else GOOD[i - 1])
    agent = agent_for(server, repo, tmp_path)
    try:
        agent.run('Fix add')
    finally:
        server.close()
    assert [e['reason'] for e in events(agent, 'model_retry')] == ['model server: HTTP 429 – sending again in 2 s (1 of 5)']


def test_the_pause_named_by_the_server_is_kept_and_an_endless_one_ends_the_task():
    from email.utils import formatdate
    assert _retry_after({'Retry-After': '7'}) == 7 and _retry_after({}) == 0 and _retry_after({'Retry-After': 'x'}) == 0
    assert 50 < _retry_after({'Retry-After': formatdate(time.time() + 60, usegmt=True)}) <= 60


def test_a_silent_server_is_asked_once_more_not_six_times(repo, tmp_path):
    hits = []

    def script(body, i):
        hits.append(i)
        time.sleep(0.8)
        return 'late'
    server = FakeQwen(script)
    agent = agent_for(server, repo, tmp_path, request_timeout_s=0.2)
    try:
        with pytest.raises(ModelError, match=r'No reply from .* within 0.2 s \(request_timeout_s\), 2 attempts'):
            agent.model.complete([{'role': 'user', 'content': 'x'}], [])
    finally:
        server.close()
    assert len(hits) == 2


@pytest.mark.parametrize('text,window,size', [
    ("This model's maximum context length is 4096 tokens. However, you requested 5000 tokens", 4096, None),
    ("This model's maximum context length is 4096 tokens. However, you requested 5000 tokens (4500 in the messages, 500 "
     'in the completion).', 4096, 4500),
    ("This model's maximum context length is 32768 tokens. However, you requested 5898 output tokens and your prompt "
     'contains at least 26899 input tokens, for a total of at least 32797 tokens.', 32768, 26899),
    ('request (40000 tokens) exceeds the available context size (32768 tokens), try increasing it', 32768, 40000),
    ('{"error":{"code":400,"n_prompt_tokens":40000,"n_ctx":16384}} context size', 16384, 40000),
    ('The prompt is longer than the maximum model length of 8192', 8192, None),
    ('the prompt does not fit the context window', None, None)])
def test_window_and_prompt_size_are_read_from_the_messages_of_the_common_servers(text, window, size):
    refused = ContextLengthError(text)
    assert (refused.window, refused.prompt_tokens) == (window, size)


@pytest.mark.parametrize('refusal', [
    "This model's maximum context length is 32768 tokens. However, you requested 4681 output tokens and your prompt "
    'contains at least 29768 input tokens, for a total of at least 34449 tokens.',
    'the prompt does not fit the context window'])
def test_a_notes_turn_refused_for_its_length_is_sent_again_with_a_smaller_reply(repo, tmp_path, refusal):
    many_modules(repo)
    server = FakeQwen(reading(lambda body: (400, {'message': refusal}) if body['max_tokens'] > 3000 else NOTES),
                      window=32768)
    agent = agent_for(server, repo, tmp_path, context_window=32768)
    try:
        result = agent.run('Read all modules')
    finally:
        server.close()
    assert result.compactions and all(e['saved'] for e in events(agent, 'notes_turn_done'))
    assert 'DECISION_77' in seen(server.requests[-1])


@pytest.mark.parametrize('status', [401, 429])
def test_a_refusal_that_has_nothing_to_do_with_the_tool_choice_is_not_blamed_on_it(repo, tmp_path, status):
    server = FakeQwen(lambda body, i: error(status, 'not now'))
    agent = agent_for(server, repo, tmp_path)
    agent.model.retries = 1
    try:
        with pytest.raises(ModelError):
            agent.model.complete([{'role': 'user', 'content': 'x'}], agent.registry.schemas(), tool_choice='notes_write')
    finally:
        server.close()
    assert agent.model.named_tool_choice and all(isinstance(r['tool_choice'], dict) for r in server.requests)


def test_a_server_that_fails_on_a_named_tool_choice_gets_the_request_without_it(repo, tmp_path):
    def script(body, i):
        return error(500, 'grammar backend crashed') if isinstance(body.get('tool_choice'), dict) else NOTES
    server = FakeQwen(script)
    agent = agent_for(server, repo, tmp_path)
    try:
        reply = agent.model.complete([{'role': 'user', 'content': 'x'}], [t for t in agent.registry.schemas()],
                                     tool_choice='notes_write')
    finally:
        server.close()
    assert reply.tool_calls[0].name == 'notes_write' and agent.model.named_tool_choice is False


# ---- cut and unusable replies -------------------------------------------------------------------
def test_a_long_thought_has_room_while_the_window_is_free_and_a_cut_reply_gets_more(repo, tmp_path):
    """A seventh of a 32k window is 4681 tokens: cut, the whole reply is lost and paid for again."""
    lengths = iter([6000, 11000, 11000, 2000, 2000, 2000])
    state = {'good': 0, 'length': next(lengths)}

    def script(body, i):
        thought = '<think>' + 'x' * int(state['length'] * 3.5) + '</think>'
        good = GOOD[min(state['good'], 3)]
        state['good'] += body['max_tokens'] * 3.5 >= len(thought) + 400
        state['length'] = next(lengths)
        return thought + good.removeprefix(THINK)
    server = FakeQwen(script, window=32768)
    agent = agent_for(server, repo, tmp_path, context_window=32768, replay_reasoning=False)
    try:
        result = agent.run('Fix add')
    finally:
        server.close()
    first, second, third = [body['max_tokens'] for body in server.requests[:3]]
    assert result.status == 'completed' and len(server.requests) == 5
    assert first == second == 2 * 4681 and third > 11000


def test_a_doubled_reply_the_server_refuses_gives_way_before_any_output_does(repo, tmp_path):
    many_modules(repo)
    look = [THINK + xml_call('read_file', path=f'src/mod{i}.py', limit=40) for i in range(4)]
    state = {'step': -1}

    def script(body, i):
        if body['max_tokens'] > 5000:
            return 400, {'message': 'the prompt does not fit the context window'}
        state['step'] += 1
        return (look + [THINK + xml_call('finish', summary='read', result='no_change_needed')])[state['step']]
    server = FakeQwen(script)
    agent = agent_for(server, repo, tmp_path, context_window=32768)
    try:
        result = agent.run('Read four modules')
    finally:
        server.close()
    assert result.status == 'completed' and server.requests[0]['max_tokens'] > 5000
    assert agent.cfg.context_window == 32768 and not agent.facts.offloaded and not result.compactions


def test_a_reply_that_used_its_whole_budget_is_cut_whatever_the_server_calls_it(repo, tmp_path):
    content = 'x = 1\n' * 9000
    answers = [THINK + xml_call('write_file', path='big.py', content=content), THINK + xml_call('run_tests'),
               THINK + xml_call('finish', summary='ok', result='changed', changed_files=['big.py'])]
    server = FakeQwen(lambda body, i: Raw(answers[min(i, 2)]), window=32768)
    handle = server.handle

    def says_tool_calls(body):
        status, answer = handle(body)
        if status == 200 and answer['choices'][0]['message'].get('tool_calls'):
            answer['choices'][0]['finish_reason'] = 'tool_calls'
        return status, answer
    server.handle = says_tool_calls
    agent = agent_for(server, repo, tmp_path, context_window=32768)
    try:
        agent.run('Write big.py')
    finally:
        server.close()
    assert not (repo / 'big.py').exists()  # half a file is worse than none


@pytest.mark.parametrize('answer', ['', '<function=read_file>\n<parameter=path>'])
def test_unusable_replies_are_no_success_in_a_chat_either(repo, tmp_path, answer):
    server = FakeQwen(lambda body, i: answer)
    agent = agent_for(server, repo, tmp_path)
    try:
        result = agent.ask('Fix add')
        agent.close()
    finally:
        server.close()
    assert result.status == 'aborted' and 'no usable answer' in result.report


def test_a_finish_behind_a_failed_call_of_the_same_step_waits_for_the_model_to_read_it(repo, tmp_path):
    wrong = call('edit_file', path='calc.py', old_string='does not exist', new_string='x')
    finish = dict(summary='added a docstring', result='changed', changed_files=['calc.py'])
    edit = call('edit_file', path='calc.py', old_string='return a - b', new_string='return a + b')
    model = ScriptedModel([step(edit), step(wrong, call('finish', **finish)), step(call('run_tests')),
                           step(call('finish', **finish))])
    agent = Agent(Config(sandbox='none', state_dir=str(tmp_path / 'state'), base_url='http://127.0.0.1:1/v1', model='m',
                         test_command=PYTEST + ' -q -p no:cacheprovider'), model, repo)
    result = agent.run('Fix add')
    answers = [m['content'] for m in model.requests[2]['messages'] if m['role'] == 'tool']
    assert answers[-1] == prompt.FINISH_AFTER_ERROR.format(calls='edit_file') and result.status == 'completed'


# ---- the notes turn and the boundary ------------------------------------------------------------
def test_a_server_crash_in_the_notes_turn_keeps_the_whole_history(repo, tmp_path):
    many_modules(repo)
    crashed = []

    def crash(body):
        crashed.append(1)
        return error(500, 'out of memory')
    script = reading(crash)
    server = FakeQwen(lambda body, i: error(500, 'out of memory') if crashed else script(body, i), window=32768)
    agent = agent_for(server, repo, tmp_path, context_window=32768)
    try:
        result = agent.run('Read all modules')
    finally:
        server.close()
    assert crashed and result.compactions == 0 and result.status == 'aborted'
    stored = json.loads((agent.run_dir / 'session.json').read_text(encoding='utf-8'))['messages']
    assert len(stored) > 8 and not any('[Context boundary]' in str(m.get('content')) for m in stored)


def test_ctrl_c_in_the_notes_turn_leaves_no_order_to_only_write_notes(repo, tmp_path):
    many_modules(repo)
    holder = {}

    def stop(body):
        holder['agent'].model.abort()
        time.sleep(0.2)
        return NOTES
    server = FakeQwen(reading(stop), window=32768)
    agent = holder['agent'] = agent_for(server, repo, tmp_path, context_window=32768)
    try:
        agent.ask('Read all modules')
        agent.close()
    finally:
        server.close()
    assert events(agent, 'notes_turn') and not any('[Context boundary]' in str(m.get('content')) for m in agent.messages)


def test_notes_written_as_plain_text_stand_in_the_boundary(repo, tmp_path):
    many_modules(repo)
    server = FakeQwen(reading(THINK + '## Decisions\nDECISION_77 keep the API\n## Open points\nOPEN_88 test still red'),
                      window=32768)
    agent = agent_for(server, repo, tmp_path, context_window=32768)
    try:
        result = agent.run('Read all modules')
    finally:
        server.close()
    assert result.compactions and 'DECISION_77' in seen(server.requests[-1]) and 'OPEN_88' in seen(server.requests[-1])


def test_what_changed_during_the_task_survives_the_boundary(repo, tmp_path):
    """The mode the human switched to and the final check's open points stood only in messages that left the context."""
    many_modules(repo)
    state = {'step': 0}

    def script(body, i):
        if in_notes_turn(body):
            return THINK + xml_call('notes_write', text='## Goal\nfix add')
        state['step'] += 1
        n = state['step']
        if n == 1:
            agent.permissions.set_mode('auto')
            return THINK + xml_call('edit_file', path='calc.py', old_string='return a - b', new_string='return a * b')
        if n == 2 or n >= 25:
            return DONE
        return THINK + xml_call('read_file', path=f'src/mod{n}.py')
    server = FakeQwen(script, window=32768)
    agent = agent_for(server, repo, tmp_path, context_window=32768, mode='plan')
    try:
        result = agent.run('Fix add')
    finally:
        server.close()
    last = seen(server.requests[-1])
    assert result.compactions and 'Permission mode, changed by the human' in last
    assert 'The final check answered your first finish' in last and 'no tests ran' in last


def test_a_long_new_message_does_not_cost_the_notes_of_the_work_before_it(repo, tmp_path):
    many_modules(repo)
    state = {'step': 0}

    def script(body, i):
        if in_notes_turn(body):
            return THINK + xml_call('notes_write', text='## Decisions\nDECISION_42 keep the API')
        state['step'] += 1
        if state['step'] % 6 == 0:
            return THINK + xml_call('finish', summary='ok', result='no_change_needed')
        return THINK + xml_call('read_file', path=f'src/mod{state["step"]}.py')
    server = FakeQwen(script, window=32768)
    agent = agent_for(server, repo, tmp_path, context_window=32768)
    try:
        agent.ask('Decide on the API')
        result = agent.ask('Here is the log, fix it. WISH_2\n' + '2026-01-01 12:00:00 ERROR failed in module\n' * 1700)
        agent.close()
    finally:
        server.close()
    last = seen(server.requests[-1])
    assert result.status == 'completed' and 'DECISION_42' in last and 'WISH_2' in last


def test_a_long_task_and_long_project_rules_keep_the_words_of_the_human(repo, tmp_path):
    many_modules(repo)
    (repo / 'AGENTS.md').write_text('# Rules\n' + '- keep functions small and typed, no globals\n' * 430)
    task = 'Refactor.\n' + ''.join(f'Requirement {i}: keep this part of the interface stable.\n' for i in range(100))
    notes = THINK + xml_call('notes_write', text='## Goal\nread all\n' + '- a note about one file\n' * 200)
    server = FakeQwen(reading(notes), window=32768)
    agent = agent_for(server, repo, tmp_path, context_window=32768)
    try:
        result = agent.run(task)
    finally:
        server.close()
    assert result.compactions and all(f'Requirement {i}:' in seen(server.requests[-1]) for i in range(100))


@pytest.mark.parametrize('window, rules, length, chars_per_token', [
    (16384, 0, 20000, 2.9), (32768, 430, 30000, 2.9), (32768, 430, 30000, 2.6)])
def test_no_compaction_leaves_more_than_it_found(repo, tmp_path, window, rules, length, chars_per_token):
    """A long follow-up task is cut in up to two rounds; the second one started from the whole text again."""
    many_modules(repo)
    if rules:
        (repo / 'AGENTS.md').write_text('# Rules\n' + '- keep functions small and typed, no globals\n' * rules)
    state = {'step': 0}

    def script(body, i):
        if in_notes_turn(body):
            return NOTES
        state['step'] += 1
        if state['step'] in (2, 40):
            return THINK + xml_call('finish', summary='read', result='no_change_needed')
        return THINK + xml_call('read_file', path=f'src/mod{state["step"] % 30}.py', offset=1 + state['step'])
    server = FakeQwen(script, window=window, chars_per_token=chars_per_token)
    agent = agent_for(server, repo, tmp_path, context_window=window)
    try:
        agent.ask('Look at the project')
        task = 'WISH_2 build this.\n' + ''.join(f'Requirement {i}: keep this part of it stable.\n' for i in range(1000))
        result = agent.ask(task[:length])
        agent.close()
    finally:
        server.close()
    rows = events(agent, 'compaction')
    assert result.status == 'completed' and rows and 'WISH_2' in seen(server.requests[-1])
    assert all(row['after'] < row['before'] for row in rows), [(row['before'], row['after']) for row in rows]


def test_an_answer_that_ended_a_task_can_be_found_after_a_boundary(repo, tmp_path):
    agent = Agent(Config(sandbox='none', state_dir=str(tmp_path / 'state'), base_url='http://127.0.0.1:1/v1', model='m',
                         context_window=32768, keep_recent_tokens=100),
                  ScriptedModel([text_reply('Option A: rename. Option B: ' + 'keep both names. ' * 40),
                                 step(call('read_file', path='calc.py')), step(call('git_status')),
                                 text_reply('done')]), repo)
    agent.ask('Which options are there?')
    agent.ask('Do option B')
    agent._notes_turn = lambda: ''
    agent._compact(agent.meter.tokens(agent.messages))
    boundary = next(m['content'] for m in agent.messages if m.get('_boundary'))
    assert 'your answer to task 1' in boundary
    ident = next(i for i in agent.store.ids() if 'Option B: keep both' in agent.store.get(i))
    assert f"{ident}" in boundary
    agent.close()


def text_reply(text):
    return step(content=text)


def test_offloading_alone_is_enough_when_it_makes_room_for_some_steps(repo, tmp_path):
    many_modules(repo)
    server = FakeQwen(reading(NOTES, steps=60), window=65536)
    agent = agent_for(server, repo, tmp_path, context_window=65536)
    try:
        agent.run('Read all modules')
    finally:
        server.close()
    offloads = events(agent, 'offload')
    assert any(agent.cfg.low_water_tokens <= e['after'] < agent._crowded for e in offloads)
    assert len(events(agent, 'compaction')) < len(offloads) / 2


# ---- a killed process ---------------------------------------------------------------------------
CHILD = '''
import sys
from kiste_code.agent import Agent
from kiste_code.config import Config
from kiste_code.model import OpenAIChatModel
url, state, repo = sys.argv[1:]
cfg = Config(sandbox='none', state_dir=state, base_url=url, model='qwen', test_command=%r)
agent = Agent(cfg, OpenAIChatModel(cfg), repo)
print(agent.run_dir, flush=True)
agent.run('Fix add')
''' % (PYTEST + ' -q -p no:cacheprovider')


def test_a_crash_right_after_a_boundary_loses_neither_the_boundary_nor_a_long_new_message(repo, tmp_path):
    many_modules(repo)
    state = {'step': 0, 'noted': False, 'left': ''}

    def script(body, i):
        if in_notes_turn(body):
            state['noted'] = True
            return THINK + xml_call('notes_write', text='## Decisions\nDECISION_42 keep the API')
        if state['noted'] and not state['left']:  # what a process killed during this request leaves behind
            state['left'] = (agent.run_dir / 'session.json').read_text(encoding='utf-8')
        state['step'] += 1
        if state['step'] % 6 == 0:
            return THINK + xml_call('finish', summary='ok', result='no_change_needed')
        return THINK + xml_call('read_file', path=f'src/mod{state["step"]}.py')
    server = FakeQwen(script, window=32768)
    agent = agent_for(server, repo, tmp_path, context_window=32768)
    try:
        agent.ask('Decide on the API')
        agent.ask('WISH_2 fix the log\n' + '2026-01-01 12:00:00 ERROR failed in module\n' * 1000 + 'WISH_END')
        agent.close()
        (agent.run_dir / 'session.json').write_text(state['left'], encoding='utf-8')
        state['step'], sent = 5, len(server.requests)
        again = Agent.resume(agent.cfg, OpenAIChatModel(agent.cfg), agent.run_dir)
        again.run('continue')
    finally:
        server.close()
    assert len(server.requests) == sent + 1  # no second notes turn
    assert all(word in seen(server.requests[sent]) for word in ('WISH_2', 'WISH_END', 'DECISION_42'))


@pytest.mark.skipif(os.name == 'nt', reason='POSIX signals')
@pytest.mark.parametrize('steps_before', [0, 2])
def test_a_killed_process_leaves_an_interrupted_session_that_goes_on(repo, tmp_path, steps_before):
    hangs, wrong = threading.Event(), FIX.replace('a + b', 'a * b')

    def script(body, i):
        if i < steps_before:
            return [READ, wrong][i]
        if not hangs.is_set():
            hangs.set()
            time.sleep(1.5)
        return THINK + xml_call('finish', summary='done', result='no_change_needed')
    server = FakeQwen(script)
    root = str(Path(__file__).resolve().parents[1])
    child = subprocess.Popen([sys.executable, '-c', CHILD, server.url, str(tmp_path / 'state'), str(repo)], text=True,
                             stdout=subprocess.PIPE, env={**os.environ, 'PYTHONPATH': root})
    try:
        run_dir = Path(child.stdout.readline().strip())
        assert hangs.wait(60)
        child.send_signal(signal.SIGKILL)
        child.wait()
        assert json.loads((run_dir / 'session.json').read_text(encoding='utf-8'))['last_status'] == 'aborted'
        cfg = Config(sandbox='none', state_dir=str(tmp_path / 'state'), base_url=server.url, model='qwen',
                     test_command=PYTEST + ' -q -p no:cacheprovider')
        agent = Agent.resume(cfg, OpenAIChatModel(cfg), run_dir)
        result = agent.run('continue')
    finally:
        child.kill()
        server.close()
    if steps_before:  # the edit before the kill belongs to the unfinished work: no "nothing to do" over it
        assert result.status == 'completed_with_open_points' and 'K1' in result.report


# ---- results within the room of a step ----------------------------------------------------------
def run_reads(repo, tmp_path, *calls, window=32768):
    model = ScriptedModel([step(*calls), step(call('finish', summary='read', result='no_change_needed'))])
    agent = Agent(Config(sandbox='none', state_dir=str(tmp_path / 'state'), base_url='http://127.0.0.1:1/v1', model='m',
                         context_window=window), model, repo)
    agent.run('Read')
    return agent, [m['content'] for m in agent.messages if m.get('role') == 'tool'][:len(calls)]


@pytest.mark.parametrize('count', [1, 2, 3, 8])
def test_every_page_of_a_step_ends_on_a_whole_line_with_the_call_for_the_next(repo, tmp_path, count):
    many_modules(repo, count=count)
    agent, answers = run_reads(repo, tmp_path, *(call('read_file', path=f'src/mod{i}.py') for i in range(count)))
    for i, answer in enumerate(answers):
        lines = (repo / f'src/mod{i}.py').read_text().splitlines()
        last = int(answer.split('lines 1–', 1)[1].split(' ', 1)[0])
        assert all(f'{n:>5}| {lines[n - 1]}' in answer for n in range(1, last + 1))  # nothing left out in the middle
        assert answer.rstrip().endswith(f'read_file(path={f"src/mod{i}.py"!r}, offset={last + 1})')
    assert sum(map(len, answers)) <= max(agent.cfg.turn_budget_chars, count * MIN_RESULT_CHARS)
    assert not agent.store.ids()
    agent.close()


def test_instructions_of_a_directory_do_not_push_the_page_out(repo, tmp_path):
    many_modules(repo, count=1)
    (repo / 'src/AGENTS.md').write_text('RULE_1 typed functions\n' + '- a rule for this directory\n' * 400)
    agent, (answer,) = run_reads(repo, tmp_path, call('read_file', path='src/mod0.py'))
    assert 'RULE_1' in answer and '    1| def f0_0(a):' in answer and "read_file(path='src/mod0.py', offset=" in answer
    assert len(answer) <= agent.cfg.turn_budget_chars + 200
    agent.close()


def test_a_cut_output_names_the_call_that_goes_on_exactly_there(tmp_path):
    store = OutputStore(tmp_path)
    for text in ('\n'.join(f'line {i} of the build output' for i in range(400)), 'x' * 9000):
        ident = store.put(text, 'shell')
        shown = store.preview(ident, text, 1500, 2000)
        head, rest = shown.split('\n…[', 1)
        args = eval('dict' + rest.split('read_output', 1)[1].split(']…', 1)[0])  # the call as the model copies it
        assert args.pop('id') == ident and text.startswith(head) and text.endswith(rest.split(']…\n', 1)[1])
        lines = text.split('\n')
        assert '\n'.join(lines[args['offset'] - 1:])[args.get('col', 1) - 1:] == text[len(head):].removeprefix('\n')


# ---- test facts ---------------------------------------------------------------------------------
def test_a_doubly_quiet_pytest_run_is_counted_from_its_progress_lines():
    assert facts.parse_counts('....F.s [100%]\n') == {'passed': 5, 'failed': 1, 'skipped': 1}
    assert facts.parse_counts('.... [ 50%]\n.... [100%]\n') == {'passed': 8}
    assert facts.parse_counts('.... [ 50%]\n') == {} and facts.parse_counts('done [100%]\n') == {}


def test_doubly_quiet_run_tests_is_verified(repo, tmp_path):
    (repo / 'calc.py').write_text((repo / 'calc.py').read_text().replace('a - b', 'a + b'))
    model = ScriptedModel([step(call('run_tests', args='-q')), step(call('finish', summary='x', result='no_change_needed'))])
    agent = Agent(Config(sandbox='none', state_dir=str(tmp_path / 'state'), base_url='http://127.0.0.1:1/v1', model='m',
                         test_command=PYTEST + ' -q -p no:cacheprovider'), model, repo)
    agent.run('Run the tests')
    answer = next(m['content'] for m in agent.messages if m.get('role') == 'tool')
    assert 'unverified' not in answer and '2 passed' in answer, answer


@pytest.mark.parametrize('rel,text', [('test/a.test.mjs', 'import { test } from "node:test";\ntest("one", () => {});\n'
                                                          'test.skip("two", () => {});\n'),
                                      ('pkg/a_test.go', 'package pkg\nfunc TestA(t *testing.T) {}\nfunc TestB(t *testing.T) {}\n')])
def test_new_tests_of_other_languages_are_counted_not_denied(repo, rel, text):
    from kiste_code.sandbox import Workspace
    (repo / rel).parent.mkdir(exist_ok=True)
    (repo / rel).write_text(text)
    ws = Workspace(repo)
    assert facts.added_text(facts.added_tests(ws, [rel], {})) == f'new test functions +2 ({rel} +2)'


# ---- what the task changed ----------------------------------------------------------------------
def test_a_file_git_ignores_counts_as_a_change_of_the_task(repo, tmp_path):
    (repo / '.gitignore').write_text('.env\n')
    git(repo, 'add', '-A')
    git(repo, '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', 'commit', '-q', '-m', 'ignore')
    server = FakeQwen(lambda body, i: [THINK + xml_call('write_file', path='.env', content='A=1\n'),
                                       THINK + xml_call('finish', summary='created', result='changed',
                                                        changed_files=['.env'])][min(i, 1)])
    agent = agent_for(server, repo, tmp_path)
    try:
        result = agent.run('Create .env')
    finally:
        server.close()
    assert result.status == 'completed' and 'Changed in this task (per kcode): 1 file: .env' in result.report


@pytest.mark.skipif(not hasattr(os, 'geteuid') or os.geteuid() == 0, reason='root reads everything')
@pytest.mark.parametrize('with_git', [True, False])
def test_an_unreadable_file_in_the_project_does_not_keep_kcode_from_working(repo, tmp_path, with_git):
    import shutil
    if not with_git:
        shutil.rmtree(repo / '.git')
    secret = repo / 'data.bin'
    secret.write_text('x')
    secret.chmod(0)
    server = FakeQwen(lambda body, i: GOOD[min(i, 3)])
    agent = agent_for(server, repo, tmp_path)
    try:
        result = agent.ask('Fix add')
        undone = agent.undo().lines()
        agent.close()
    finally:
        server.close()
        secret.chmod(0o644)
    assert result.status == 'completed' and undone == ['restored calc.py']


# ---- slips of a small model that must not cost steps --------------------------------------------
@pytest.mark.parametrize('extra,result,status', [
    ({}, 'changed', 'completed'),
    ({'result': 'Geändert'}, 'changed', 'completed'), ({'result': 'geaendert'}, 'changed', 'completed'),  # before 0.6
    ({'result': 'done'}, 'changed', 'completed'), ({'result': 'fixed'}, 'changed', 'completed'),
    ({'result': 'All six steps are done, 13 passed, 0 failed.'}, 'changed', 'completed'),
    ({'changed_files': 'calc.py, tests/test_calc.py', 'result': 'changed'}, 'changed', 'completed_with_open_points'),
    ({'changed_files': '- calc.py\n', 'blockers': 'None.'}, 'changed', 'completed'),
    ({'blockers': '["none"]'}, 'changed', 'completed'), ({'blockers': '[]', 'result': 'ok'}, 'changed', 'completed'),
    ({'blockers': '- needs a decision about rounding\n- needs access'}, 'open', 'completed_with_open_points'),
    ({'result': 'done', 'blockers': ['needs access']}, 'open', 'completed_with_open_points'),
    *[({'result': words}, 'open', 'completed_with_open_points') for words in (
        'offen', 'failed', 'blocked', 'partial', 'in progress', 'tests still failing', 'teilweise', 'Partially done: no CLI yet.')]])
def test_finish_is_read_as_it_is_meant(repo, tmp_path, extra, result, status):
    finish = THINK + xml_call('finish', summary='fixed add', **extra)
    server = FakeQwen(lambda body, i: [FIX, THINK + xml_call('run_tests'), finish][min(i, 2)])
    agent = agent_for(server, repo, tmp_path)
    try:
        done = agent.run('Fix add')
    finally:
        server.close()
    answers = [m['content'] for m in agent.messages if m.get('role') == 'tool' and m['_label'].startswith('finish')]
    assert not any(a.startswith('Error') for a in answers), answers
    assert done.status == status and agent.ctx.finish_request['result'] == result
    if 'needs access' in str(extra.get('blockers')) and 'result' not in extra:
        assert '- needs a decision about rounding\n- needs access' in done.report
    if ' ' in extra.get('result', ''):  # what stood in the wrong place is in the report
        assert extra['result'] in done.report and 'fixed add' in done.report


@pytest.mark.parametrize('name', ['result', 'report'])
def test_a_report_in_the_parameter_of_another_harness_is_the_report(repo, tmp_path, name):
    finish = THINK + xml_call('finish', **{name: 'Fixed add in calc.py, tests are green.'})
    server = FakeQwen(lambda body, i: [FIX, THINK + xml_call('run_tests'), finish][min(i, 2)])
    agent = agent_for(server, repo, tmp_path)
    try:
        done = agent.run('Fix add')
    finally:
        server.close()
    assert done.status == 'completed' and done.steps == 3 and 'Fixed add in calc.py, tests are green.' in done.report


@pytest.mark.parametrize('first,got', [({}, 'missing'), ({'result': 'done'}, "'done' is none of the three values")])
@pytest.mark.parametrize('choice', [0, 1])
def test_a_finish_without_a_result_kcode_can_read_is_asked_and_the_call_it_names_works(repo, tmp_path, first, got, choice):
    def model(body, i):
        if i == 0:
            return THINK + xml_call('finish', summary='Fixed it.', **first)
        named = re.findall(r'result="(\w+)"', body['messages'][-1]['content'])  # exactly what the answer names
        return THINK + xml_call('finish', summary='Nothing to fix.', result=named[choice])
    server = FakeQwen(model)
    agent = agent_for(server, repo, tmp_path)
    try:
        result = agent.run('Is add right?')
    finally:
        server.close()
    answer = next(m['content'] for m in agent.messages if m.get('role') == 'tool')
    assert answer == 'Error: ' + prompt.RESULT_NEEDED.format(got=got)
    assert result.status == ('completed', 'completed_with_open_points')[choice] and result.steps == 2


def test_a_finish_that_never_says_what_it_means_ends_as_open(repo, tmp_path):
    server = FakeQwen(lambda body, i: THINK + xml_call('finish', summary='Fixed it.', result='done'))
    agent = agent_for(server, repo, tmp_path)
    try:
        result = agent.run('Fix add')
    finally:
        server.close()
    assert result.status == 'completed_with_open_points' and result.steps == 2 and prompt.RESULT_UNCLEAR in result.report


def test_a_finish_whose_parameters_got_lost_is_not_read_as_done(repo, tmp_path):
    lost = THINK + '<tool_call>\n<function=finish>\n<parameter name="result">open</parameter>\n</function>\n</tool_call>'
    server = FakeQwen(lambda body, i: [FIX, THINK + xml_call('run_tests'), lost, DONE][min(i, 3)])
    agent = agent_for(server, repo, tmp_path)
    try:
        result = agent.run('Fix add')
    finally:
        server.close()
    answer = [m['content'] for m in agent.messages if m.get('role') == 'tool'][2]
    assert answer.startswith('Error: finish: required parameter missing') and 'taken as' not in answer
    assert result.status == 'completed' and result.steps == 4


def test_the_report_of_a_follow_up_tells_earlier_work_of_the_session_from_what_was_there_before(repo, tmp_path):
    (repo / 'mine.txt').write_text('of the human')
    server = FakeQwen(lambda body, i: (GOOD + [DONE.replace('changed', 'no_change_needed', 1)])[min(i, 4)])
    agent = agent_for(server, repo, tmp_path)
    try:
        agent.ask('Fix add')
        result = agent.ask('Is it right?')
        agent.close()
    finally:
        server.close()
    assert 'Note: already changed before this session: mine.txt\n' in result.report
    assert 'Note: already changed during this session, before this task: calc.py\n' in result.report


def test_leftovers_of_the_xml_format_are_no_part_of_a_call(repo, tmp_path):
    slip = ('<tool_call>\n<function=edit_file>\n<parameter=path>\ncalc.py\n</parameter>\n'
            '<parameter=old_string">\nreturn a - b\n</parameter>\n<parameter=new_string>\nreturn a + b\n</parameter>\n'
            '</function>\n</tool_call>')
    server = FakeQwen(lambda body, i: [THINK + slip, THINK + xml_call('run_tests'), DONE][min(i, 2)])
    agent = agent_for(server, repo, tmp_path)
    try:
        result = agent.run('Fix add')
    finally:
        server.close()
    assert result.status == 'completed' and result.steps == 3 and '    return a + b\n' in (repo / 'calc.py').read_text()


def test_the_boundary_names_a_stored_output_once(repo, tmp_path):
    many_modules(repo)
    server = FakeQwen(reading(NOTES), window=32768)
    agent = agent_for(server, repo, tmp_path, context_window=32768)
    try:
        agent.run('Read all modules')
    finally:
        server.close()
    boundary = next(m['content'] for m in agent.messages if m.get('_boundary'))
    for ident in agent.store.ids():
        assert boundary.count(f'\n{ident}: ') + boundary.count(f'\n- {ident} ') <= 1


def test_answers_to_notes_write_take_no_room_from_results(repo, tmp_path):
    many_modules(repo)
    steps = [xml_call('notes_write', text=f'step {i}: the import failed at first')
             + xml_call('read_file', path=f'src/mod{i}.py', limit=20) for i in range(5)]
    steps += [xml_call('finish', summary='read', result='no_change_needed')]
    server = FakeQwen(lambda body, i: NOTES if in_notes_turn(body) else THINK + steps[i])
    agent = agent_for(server, repo, tmp_path, keep_recent_tokens=100)
    try:
        agent.ask('Read all modules')
        agent.compact_now()
        agent.close()
    finally:
        server.close()
    cores = [line for line in next(m['content'] for m in agent.messages if m.get('_boundary')).splitlines()
             if line.startswith('- T') and '; read_output(id=' in line]
    first_notes = next((i for i, line in enumerate(cores) if ' notes_write(' in line), len(cores))
    assert cores and first_notes and not any(' read_file(' in line for line in cores[first_notes:])


def test_a_server_that_refuses_the_length_without_naming_its_window_is_no_dead_end(repo, tmp_path):
    many_modules(repo)
    server = FakeQwen(reading(NOTES), window=24000)
    server._error = lambda text: (server.errors.append(text),
                                  (400, {'message': 'the prompt does not fit the context window'}))[1]
    agent = agent_for(server, repo, tmp_path)  # configured: 150000
    try:
        result = agent.run('Read all modules')
    finally:
        server.close()
    assert result.status == 'completed' and agent.cfg.context_window == 16384 and len(server.errors) == 1
    assert 'without naming its window' in result.report


def test_the_room_of_a_step_follows_the_measured_density(repo, tmp_path):
    """2 characters per token is the plan for the densest output; a measured model reads more of a file per step."""
    many_modules(repo, count=2)
    server = FakeQwen(reading(NOTES, steps=1), window=32768)
    agent = agent_for(server, repo, tmp_path, context_window=32768)
    try:
        agent.run('Read')
    finally:
        server.close()
    page = next(m['content'] for m in agent.messages if m.get('role') == 'tool')
    assert agent.cfg.turn_budget_chars < len(page) <= 1.6 * agent.cfg.turn_budget_chars
