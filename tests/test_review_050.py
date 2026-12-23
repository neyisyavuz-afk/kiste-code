"""0.5: a hanging command never blocks the model (handover to the background), the human's reasoning effort arrives
unchanged, the notes turn asks for notes_write by name and retries once after a cut for lack of room, stored
outputs are searchable and indexed at the boundary, search finds symbols."""
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from kiste_code.agent import Agent
from kiste_code.config import Config
from kiste_code.model import OpenAIChatModel, Reply, ScriptedModel, ToolCall
from kiste_code.notepad import Notepad
from kiste_code.procs import ProcessManager
from kiste_code.prompt import NOTES_TURN
from kiste_code.sandbox import Shell, Workspace
from kiste_code.storage import OutputStore
from kiste_code.tools import RunFacts, ToolContext, build_registry

from conftest import call, estimate, last_user, step


def _events(run_dir):
    return [json.loads(line) for line in (run_dir / 'trace.jsonl').read_text().splitlines()]


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return open(f'/proc/{pid}/stat').read().split()[2] != 'Z'
    except (ProcessLookupError, FileNotFoundError):
        return False


@pytest.fixture
def ctx(repo, tmp_path):
    ws = Workspace(repo)
    shell = Shell(ws, 'none')
    shell.log_dir = tmp_path / 'run' / 'shell'
    shell.background_after = 0.5
    return ToolContext(ws, shell, OutputStore(tmp_path / 'run'), Notepad(), RunFacts(), inline_chars=4000,
                       cfg=Config(sandbox='none'), procs=ProcessManager(shell, tmp_path / 'run'))


def run(ctx, name, **args):
    tool, clean = build_registry(ctx.cfg).parse(name, json.dumps(args))
    return tool.handler(ctx, clean)


# ---- 1. handover instead of blocking (no kill timeout) ------------------------------------------------------
HANG = (f'{sys.executable} -c "import subprocess, sys; print(\'started\', flush=True); '
        'subprocess.run([\'sleep\', \'120\'])"')  # like a test whose subprocess waits for output that never comes


def test_a_hanging_command_returns_control_and_keeps_running(ctx):
    start = time.monotonic()
    text = run(ctx, 'shell', command=HANG)
    assert time.monotonic() - start < 10
    assert '[still running in the background as P1]' in text and 'NOT stopped' in text
    assert 'started' in text and 'proc_logs(id=' in text and 'proc_stop(id=' in text and 'wait_for="exit"' in text
    proc = ctx.procs.get('P1')
    assert proc.popen.poll() is None and _alive(proc.popen.pid)  # it lives on
    assert 'started' in run(ctx, 'proc_logs', id='P1')
    waited = run(ctx, 'proc_logs', id='P1', wait_for='exit', timeout_s=1)
    assert 'not reached' in waited and 'not stopped' in waited and proc.popen.poll() is None
    stopped = run(ctx, 'proc_stop', id='P1')  # the model can end it
    assert 'exited' in stopped and proc.popen.poll() is not None


def test_a_handed_over_command_that_ends_reports_its_exit(ctx):
    text = run(ctx, 'shell', command='echo one; sleep 1.5; echo two')
    assert 'P1' in text
    done = run(ctx, 'proc_logs', id='P1', wait_for='exit', timeout_s=20)
    assert 'process exited earlier (exit 0)' in done and 'two' in done


def test_run_tests_is_handed_over_too_without_a_test_record(ctx):
    text = run(ctx, 'run_tests', command=HANG)
    assert '[still running in the background as P1] run_tests' in text and not ctx.facts.tests
    ctx.procs.stop_all()


def test_no_handover_with_an_explicit_timeout_or_when_switched_off(ctx):
    result = ctx.shell.run('sleep 2; echo done', timeout_s=10, handover=True)  # the model chose to wait
    assert result.background is None and 'done' in result.output
    ctx.shell.background_after = 0
    result = ctx.shell.run('sleep 1; echo done', handover=True)
    assert result.background is None and 'done' in result.output
    ctx.shell.background_after = 0.5
    result = ctx.shell.run('sleep 1.5; echo done')  # kcode's own calls (handover not asked) wait as before
    assert result.background is None and 'done' in result.output
    ctx.shell.timeout_s = 30  # the human's shell_timeout_s: waiting was chosen, the limit stays in force
    result = ctx.shell.run('sleep 1.5; echo done', handover=True)
    assert result.background is None and 'done' in result.output


def test_handover_in_the_agent_loop_is_traced_and_stopped_at_the_end(repo, tmp_path):
    cfg = Config(sandbox='none', state_dir=str(tmp_path / 'state'), shell_background_s=0.5)
    assert Config().shell_background_s == 180  # the default: Hermes' foreground time
    seen = {}

    def script(messages, tools, i):
        if i == 0:
            return step(call('shell', command=HANG))
        if i == 1:
            seen['result'] = messages[-1]['content']
            return step(call('proc_logs', id='P1'))
        return step(call('finish', summary='process still running', result='no_change_needed'))
    start = time.monotonic()
    result = Agent(cfg, ScriptedModel(script), repo).run('Test')
    assert time.monotonic() - start < 60
    assert 'as P1' in seen['result']
    events = _events(result.run_dir)
    moved = [e for e in events if e['kind'] == 'shell_background']
    assert len(moved) == 1 and moved[0]['id'] == 'P1' and moved[0]['seconds'] >= 0
    assert any(e['kind'] == 'procs_stopped' for e in events)  # nothing outlives the run


def test_config_rejects_a_negative_handover_time(tmp_path):
    from kiste_code.config import load_config
    conf = tmp_path / 'c.toml'
    conf.write_text('[kcode]\nshell_background_s = -1\n')
    with pytest.raises(ValueError, match='shell_background_s'):
        load_config(str(conf))


# ---- 2. the reasoning effort arrives unchanged ----------------------------------------------------------------
def test_high_is_sent_as_high_for_qwen_models_too():
    from kiste_code.config import effort_note
    from kiste_code.model import effort_fields
    for model in ('qwen3.8-27b', 'qwen4-35b-a3b', 'Qwen/Qwen4'):
        cfg = Config(model=model, reasoning_effort_via='chat_template_kwargs')
        assert effort_fields(cfg, 'high') == {'chat_template_kwargs': {'reasoning_effort': 'high'}}
        assert effort_note(cfg, 'high') == ''


# ---- 3. notes turn ---------------------------------------------------------------------------------------------
def small_cfg(tmp_path, **kw):
    return Config(sandbox='none', state_dir=str(tmp_path / 'state'), context_window=12000,
                  inline_result_chars=4000, keep_recent_tool_results=2, **kw)


def notes_script(cut=None, think=250):
    """Reads output each step; the notes turn writes notes (``cut(i, messages)`` -> True: that reply is cut)."""
    def script(messages, tools, i):
        tokens = estimate(messages)
        if last_user(messages).startswith('[Context boundary]'):
            reply = step(call('notes_write', text=f'## Ziel\nLog\n- Status {i}'), prompt_tokens=tokens)
            if cut is not None and cut(i, messages):
                reply.finish_reason = 'length'
            return reply
        if i >= 30:
            return step(call('finish', summary='s', result='no_change_needed'), prompt_tokens=tokens)
        return step(call('shell', command=f'python3 -c "print(\'line{i} \' * 600)"'),
                    reasoning=f'Thought {i} ' * think, prompt_tokens=tokens)
    return script


def _notes_requests(model):
    return [r for r in model.requests if last_user(r['messages']).startswith(NOTES_TURN)]


def test_notes_turn_asks_for_notes_write_by_name(repo, tmp_path):
    model = ScriptedModel(notes_script())
    result = Agent(small_cfg(tmp_path), model, repo).run('Evaluate logs')
    assert result.compactions >= 1
    notes = _notes_requests(model)
    assert notes and all(r['tool_choice'] == 'notes_write' for r in notes)
    assert all(r['tool_choice'] is None for r in model.requests if r not in notes)  # normal steps: 'auto'
    assert 'do not continue working' in NOTES_TURN and 'brief but complete' in NOTES_TURN


def test_notes_turn_cut_for_lack_of_room_retries_once_without_reasoning(repo, tmp_path):
    # max_reply_tokens 6500 > the room the window leaves near the threshold: a cut there is a lack of room
    model = ScriptedModel(notes_script(cut=lambda i, messages: any(m.get('reasoning_content') for m in messages)))
    agent = Agent(small_cfg(tmp_path, max_reply_tokens=6500), model, repo)
    agent.run('Evaluate logs')
    notes = _notes_requests(model)
    retries = [i for i, r in enumerate(notes) if r['strip_reasoning']]
    assert retries, [(r['strip_reasoning'], r['max_tokens']) for r in notes]
    room_retries = [i for i in retries if notes[i - 1]['max_tokens'] < 6500]
    assert room_retries
    first, retry = notes[room_retries[0] - 1], notes[room_retries[0]]
    assert not first['strip_reasoning']  # the room, not the budget, was the limit
    assert retry['tool_choice'] == 'notes_write'
    assert retry['max_tokens'] > first['max_tokens']  # the replayed reasoning's room goes to the reply
    assert not any(m.get('reasoning_content') for m in retry['messages'])
    events = [e['kind'] for e in _events(agent.run_dir)]
    assert 'notes_turn_retry' in events
    assert 'Status' in agent.notepad.text  # the retry's notes were saved


def test_notes_turn_cut_at_the_full_budget_retries_once_with_more_room(repo, tmp_path):
    model = ScriptedModel(notes_script(cut=lambda i, messages: True))
    agent = Agent(small_cfg(tmp_path, max_reply_tokens=600), model, repo)
    agent.run('Evaluate logs')
    notes = _notes_requests(model)
    assert notes and notes[0]['max_tokens'] == 600
    assert len(notes) % 2 == 0  # each cut attempt got exactly one retry
    for first, retry in zip(notes[0::2], notes[1::2]):
        assert not first['strip_reasoning'] and first['max_tokens'] == 600
        assert retry['strip_reasoning'] and retry['max_tokens'] > 600
        assert retry['tool_choice'] == 'notes_write'
    assert 'notes_turn_retry' in [e['kind'] for e in _events(agent.run_dir)]


class _ToolChoiceServer:
    """Answers a named tool_choice with HTTP 400 (an endpoint that cannot), anything else with a notes_write call."""

    def __init__(self, refuse: bool):
        self.bodies = []
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                outer.bodies.append(body)
                if refuse and isinstance(body.get('tool_choice'), dict):
                    data = json.dumps({'error': {'message': 'tool_choice: named function not supported'}}).encode()
                    self.send_response(400)
                else:
                    data = json.dumps({'choices': [{'message': {'role': 'assistant', 'content': '', 'tool_calls': [
                        {'id': 'x1', 'type': 'function', 'function': {'name': 'notes_write',
                                                                      'arguments': '{"text": "n"}'}}]},
                        'finish_reason': 'tool_calls'}], 'usage': {'prompt_tokens': 10, 'completion_tokens': 5}}).encode()
                    self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)
        self.server = HTTPServer(('127.0.0.1', 0), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f'http://127.0.0.1:{self.server.server_address[1]}/v1'

    def close(self):
        self.server.shutdown()


@pytest.mark.parametrize('refuse', [False, True])
def test_named_tool_choice_on_the_wire_and_the_way_without_it(refuse):
    server = _ToolChoiceServer(refuse)
    try:
        model = OpenAIChatModel(Config(base_url=server.url, model='m'), retries=0)
        reply = model.complete([{'role': 'user', 'content': 'x'}], [], tool_choice='notes_write')
        assert reply.tool_calls[0].name == 'notes_write'
        named = {'type': 'function', 'function': {'name': 'notes_write'}}
        assert server.bodies[0]['tool_choice'] == named
        if refuse:  # once more with 'auto', and from then on only 'auto'
            assert server.bodies[1]['tool_choice'] == 'auto' and len(server.bodies) == 2
            assert not model.named_tool_choice and 'tool_choice' in model.tool_choice_refused
            model.complete([{'role': 'user', 'content': 'x'}], [], tool_choice='notes_write')
            assert server.bodies[2]['tool_choice'] == 'auto'
        else:
            assert len(server.bodies) == 1 and model.named_tool_choice
        model.complete([{'role': 'user', 'content': 'x'}], [])
        assert server.bodies[-1]['tool_choice'] == 'auto'  # every other request: 'auto' as before
    finally:
        server.close()


def test_a_400_with_another_cause_keeps_the_named_tool_choice():
    from kiste_code.model import ModelError

    server = _ToolChoiceServer(refuse=True)
    try:
        model = OpenAIChatModel(Config(base_url=server.url, model='m'), retries=0)
        model._request = lambda body: (_ for _ in ()).throw(ModelError('HTTP 400 from x: broken arguments'))
        with pytest.raises(ModelError):
            model.complete([{'role': 'user', 'content': 'x'}], [], tool_choice='notes_write')
        assert model.named_tool_choice and not model.tool_choice_refused  # 'auto' failed too: not the tool_choice
    finally:
        server.close()


# ---- 4. stored outputs: pattern search and the index at the boundary ------------------------------------------
def test_read_output_pattern_lists_matching_lines_with_numbers(ctx):
    text = '\n'.join(f'Line {i}' + (' ERROR: broken' if i % 40 == 0 else '') for i in range(1, 201))
    ident = ctx.store.put(text, 'shell(pytest -q)')
    out = run(ctx, 'read_output', id=ident, pattern='ERROR')
    assert '5 matching lines' in out and '40:Line 40 ERROR: broken' in out and '200:Line 200' in out
    assert 'Line 41' not in out
    page = run(ctx, 'read_output', id=ident, pattern='ERROR', limit=2)
    assert '80:' in page and '120:' not in page and f"read_output(id='{ident}', pattern='ERROR', offset=120)" in page
    assert 'no hits' in run(ctx, 'read_output', id=ident, pattern='doesnotexist')
    out = run(ctx, 'read_output', id=ident, pattern='(')  # no regular expression: the text itself is meant
    assert 'no hits' in out and 'searched as literal text' in out


def test_boundary_lists_the_stored_outputs(repo, tmp_path):
    model = ScriptedModel(notes_script())
    agent = Agent(small_cfg(tmp_path), model, repo)
    agent.run('Evaluate logs')
    boundary = next(m['content'] for r in model.requests for m in r['messages']
                    if m['role'] == 'user' and m['content'].startswith('[Context compacted'))
    assert 'pattern=' in boundary
    for ident in ('T1', 'T2', 'T3'):  # with its core, or in the index while its message is still in the context
        row, = [line for line in boundary.splitlines() if line.startswith((f'- {ident} ', f'{ident}: '))]
        assert 'shell(' in row and 'line' in row and row.endswith((f"chars; read_output(id='{ident}'))", 'characters)'))


def test_output_index_is_short_and_newest_first_limited(tmp_path):
    store = OutputStore(tmp_path)
    for i in range(30):
        store.put('x' * (i + 1), f'shell({{"command": "echo {i}"}})' + ' long' * 50)
    rows = store.index(20)
    assert len(rows) == 20 and rows[0].startswith('T11: ') and rows[-1].startswith('T30: ')
    assert all(len(r) < 140 for r in rows) and rows[-1].endswith('(30 characters)')


# ---- 5. search for symbols --------------------------------------------------------------------------------------
def test_search_symbol_finds_definitions_and_references(ctx, repo):
    (repo / 'pkg').mkdir()
    (repo / 'pkg' / 'rows.py').write_text('class Invoice:\n    pass\n\n\ndef parse_row(row):\n    return Invoice()\n')
    (repo / 'pkg' / 'use.py').write_text('from pkg.rows import parse_row\n# parse_row in a comment\n'
                                         's = "parse_row in text"\nvalue = parse_row(1)\n')
    (repo / 'web.ts').write_text('export function parseRow(r: string) {\n  return r\n}\nconst y = parseRow("a")\n')
    out = run(ctx, 'search', symbol='parse_row')
    assert '1 definitions, 2 references' in out and 'Python-AST' in out
    assert 'definition pkg/rows.py:5: def parse_row(row):' in out
    assert 'reference pkg/use.py:1' in out and 'reference pkg/use.py:4' in out
    assert 'pkg/use.py:2' not in out and 'pkg/use.py:3' not in out  # comment and string are no references
    ts = run(ctx, 'search', symbol='parseRow')
    assert 'definition web.ts:1:' in ts and 'reference web.ts:4' in ts and 'patterns' in ts
    assert "0 hits" in run(ctx, 'search', symbol='doesnotexist')
    with pytest.raises(Exception, match='an identifier'):
        run(ctx, 'search', symbol='a b')
    with pytest.raises(Exception, match='pattern or symbol missing'):
        run(ctx, 'search')
    assert 'calc.py:2' in run(ctx, 'search', pattern='return a - b')  # the regex search is unchanged
