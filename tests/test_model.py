"""Model client: reply parsing, clean replay on the wire, and a full CLI run against a fake server."""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from kiste_code.cli import main
from kiste_code.config import Config
from kiste_code.model import ContextLengthError, OpenAIChatModel, reply_from_payload, wire_messages

from conftest import PYTEST, TEST_MODEL


def payload(message, usage=None, finish='stop'):
    return {'choices': [{'message': message, 'finish_reason': finish}], 'usage': usage or {}}


def test_reasoning_and_structured_tool_calls():
    r = reply_from_payload(payload({'content': '', 'reasoning_content': 'thinking',
                                    'tool_calls': [{'id': 'a', 'function': {'name': 'git_status', 'arguments': '{}'}}]},
                                   {'prompt_tokens': 10, 'completion_tokens': 5}))
    assert r.reasoning == 'thinking' and r.tool_calls[0].name == 'git_status' and r.prompt_tokens == 10
    assert r.message()['reasoning_content'] == 'thinking'


def test_text_tool_calls_json_and_qwen_xml_and_think_tags():
    r = reply_from_payload(payload({'content': '<think>plan</think>ok <tool_call>{"name": "read_file", '
                                               '"arguments": {"path": "a.py"}}</tool_call>'}))
    assert r.reasoning == 'plan' and r.tool_calls[0].name == 'read_file'
    assert json.loads(r.tool_calls[0].arguments) == {'path': 'a.py'} and r.content == 'ok'
    xml = ('<tool_call>\n<function=edit_file>\n<parameter=path>\na.py\n</parameter>\n'
           '<parameter=replace_all>\ntrue\n</parameter>\n</function>\n</tool_call>')
    r = reply_from_payload(payload({'content': xml}))
    assert r.tool_calls[0].name == 'edit_file'
    assert json.loads(r.tool_calls[0].arguments) == {'path': 'a.py', 'replace_all': 'true'}


def test_wire_keeps_reasoning_unless_stripped():
    msgs = [{'role': 'assistant', 'content': '', 'reasoning_content': 'r', '_label': 'x'}]
    assert wire_messages(msgs) == [{'role': 'assistant', 'content': '', 'reasoning_content': 'r'}]
    assert wire_messages(msgs, replay_reasoning=False) == [{'role': 'assistant', 'content': ''}]


class FakeServer:
    """A tiny OpenAI-compatible server answering from a script function."""

    def __init__(self, script):
        self.requests = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                outer.requests.append(body)
                status, answer = script(body, len(outer.requests) - 1)
                data = json.dumps(answer).encode()
                self.send_response(status)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.httpd = HTTPServer(('127.0.0.1', 0), Handler)
        self.url = f'http://127.0.0.1:{self.httpd.server_port}/v1'
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()


def tc(name, **args):
    return {'id': f'id{name}', 'type': 'function', 'function': {'name': name, 'arguments': json.dumps(args)}}


def test_context_length_error_is_recognised():
    server = FakeServer(lambda body, i: (400, {'error': {'message': "This model's maximum context length is 150000 tokens"}}))
    try:
        with pytest.raises(ContextLengthError):
            OpenAIChatModel(Config(model=TEST_MODEL, base_url=server.url)).complete([{'role': 'user', 'content': 'x'}], [])
    finally:
        server.close()


def test_cli_run_end_to_end(repo, tmp_path, capsys):
    plan = [
        [tc('notes_write', state={'ziel': 'fix add'})],
        [tc('edit_file', path='calc.py', old_string='return a - b', new_string='return a + b')],
        [tc('run_tests'), tc('git_diff')],
        [tc('finish', summary='add fixed, tests green', result='geaendert', changed_files=['calc.py'])],
    ]

    def script(body, i):
        return 200, payload({'content': '', 'reasoning_content': f'Step {i}', 'tool_calls': plan[i]},
                            {'prompt_tokens': 1000 + i, 'completion_tokens': 50}, 'tool_calls')

    server = FakeServer(script)
    try:
        code = main(['run', 'Fix add', '--repo', str(repo), '--base-url', server.url, '--sandbox', 'none',
                     '--test-command', PYTEST + ' -q -p no:cacheprovider',
                     '--state-dir', str(tmp_path / 'state'), '--non-interactive', '--quiet'])
    finally:
        server.close()
    out = capsys.readouterr().out
    assert code == 0, out
    assert '# Report – completed' in out and 'fix add' in out
    first = server.requests[0]
    assert (first['temperature'], first['top_p'], first['top_k'], first['model']) == (1.0, 0.95, 20, 'qwen3.8-27b')
    assert first['max_tokens'] == 21428
    # Replay: the second request carries the first reply's reasoning.
    assert server.requests[1]['messages'][2]['reasoning_content'] == 'Step 0'
    assert {t['function']['name'] for t in first['tools']} >= {'read_file', 'edit_file', 'run_tests', 'finish'}


def test_xml_string_parameters_stay_verbatim():
    from kiste_code.tools import build_registry
    xml = ('<tool_call>\n<function=write_file>\n<parameter=path>\ndata.json\n</parameter>\n'
           '<parameter=content>\n{"x": 1}\n</parameter>\n</function>\n</tool_call>')
    call = reply_from_payload(payload({'content': xml})).tool_calls[0]
    _, args = build_registry().parse(call.name, call.arguments)
    assert args['content'] == '{"x": 1}'
    xml = '<tool_call>\n<function=read_file>\n<parameter=path>\na.py\n</parameter>\n<parameter=offset>\n5\n</parameter>\n</function>\n</tool_call>'
    call = reply_from_payload(payload({'content': xml})).tool_calls[0]
    assert build_registry().parse(call.name, call.arguments)[1]['offset'] == 5
