"""H10: payloads of other servers/models never break the session – a ``function.name: null``, ``null``
list elements (``choices: [null]``, ``tool_calls: [null]``) and streamed tool-call parts without ``index``.
The reply keeps one shape (as the streaming path already did for a missing name): an unknown tool is an
answer the model can correct, never an exception of the loop."""
import json

from conftest import TEST_MODEL
from kiste_code.agent import Agent
from kiste_code.config import Config
from kiste_code.model import ModelError, OpenAIChatModel, _stream_payload, reply_from_payload

from test_model import FakeServer


def _sse(*chunks):
    return [f'data: {json.dumps(c)}\n'.encode() for c in chunks] + [b'data: [DONE]\n']


def test_function_name_null_in_the_non_streamed_path_is_an_empty_name():
    r = reply_from_payload({'choices': [{'message': {'content': '', 'tool_calls': [
        {'id': 'a', 'type': 'function', 'function': {'name': None, 'arguments': '{"path": "x"}'}}]},
        'finish_reason': 'tool_calls'}]})
    assert r.tool_calls[0].name == ''
    wire = r.message()['tool_calls'][0]['function']
    assert wire['name'] == '' and isinstance(wire['name'], str)  # replayable: the server never sees null


def test_null_list_elements_and_null_choice():
    r = reply_from_payload({'choices': [{'message': {'content': 'ok', 'tool_calls': [
        None, {'id': 'b', 'function': {'name': 'git_status', 'arguments': None}}, {'function': None}]},
        'finish_reason': 'stop'}]})
    assert [c.name for c in r.tool_calls] == ['git_status']  # null and a call without function carry nothing
    assert r.tool_calls[0].arguments == '{}'
    try:
        reply_from_payload({'choices': [None]})
    except ModelError as err:  # a clear model error, not an AttributeError of the loop
        assert 'choices' in str(err)
    else:
        raise AssertionError('choices:[null] must be a ModelError')
    r = reply_from_payload({'choices': [{'message': None, 'finish_reason': 'stop'}], 'usage': None})
    assert r.content == '' and r.prompt_tokens is None


def test_stream_null_choice_and_null_tool_call_part():
    payload = _stream_payload(_sse(
        {'choices': [None]},
        {'choices': [{'delta': {'tool_calls': [None, {'index': 0, 'id': 'a', 'function': {'name': 'git_status'}}]}}]},
        {'choices': [{'delta': {'tool_calls': [{'index': 0, 'function': {'arguments': '{}'}}]}, 'finish_reason': 'tool_calls'}]},
        None), None)
    calls = reply_from_payload(payload).tool_calls
    assert [(c.name, c.arguments) for c in calls] == [('git_status', '{}')]


def test_stream_parts_without_index_do_not_merge():
    payload = _stream_payload(_sse(
        {'choices': [{'delta': {'tool_calls': [{'id': 'a', 'function': {'name': 'read_file', 'arguments': '{"path": '}}]}}]},
        {'choices': [{'delta': {'tool_calls': [{'function': {'arguments': '"a.py"}'}}]}}]},
        {'choices': [{'delta': {'tool_calls': [{'id': 'b', 'function': {'name': 'read_file', 'arguments': '{"path": "b.py"}'}}]}}]},
        {'choices': [{'delta': {'tool_calls': [{'function': {'name': 'git_status', 'arguments': '{}'}}]}}]},
        {'choices': [{'delta': {}, 'finish_reason': 'tool_calls'}]}), None)
    calls = reply_from_payload(payload).tool_calls
    assert [(c.id, c.name, json.loads(c.arguments)) for c in calls] == [
        ('a', 'read_file', {'path': 'a.py'}), ('b', 'read_file', {'path': 'b.py'}), (calls[2].id, 'git_status', {})]


def test_a_session_survives_a_null_name_from_a_real_endpoint(repo, tmp_path):
    """End to end over HTTP: the null-named call is answered as an unknown tool, the next request is
    valid (name is a string) and the run finishes."""
    def script(body, i):
        for msg in body['messages']:
            for wire in msg.get('tool_calls') or []:
                assert isinstance(wire['function']['name'], str)
        calls = [[{'id': 'x1', 'type': 'function', 'function': {'name': None, 'arguments': '{}'}}],
                 [{'id': 'x2', 'type': 'function', 'function': {
                     'name': 'finish', 'arguments': json.dumps({'summary': 'nothing to do', 'result': 'keine_aenderung_noetig'})}}]]
        return 200, {'choices': [{'message': {'content': '', 'tool_calls': calls[min(i, 1)]}, 'finish_reason': 'tool_calls'}]}

    server = FakeServer(script)
    try:
        cfg = Config(model=TEST_MODEL, base_url=server.url, sandbox='none', state_dir=str(tmp_path / 'state'))
        result = Agent(cfg, OpenAIChatModel(cfg, retries=0), repo).run('Just check')
    finally:
        server.close()
    assert result.status == 'abgeschlossen', result.report
    tool_answer = next(m for m in server.requests[1]['messages'] if m['role'] == 'tool')
    assert 'Unknown tool' in tool_answer['content']
