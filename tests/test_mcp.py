"""MCP client: fake servers over stdio and streamable HTTP (official SDK), ToolHive via a fake ``thv``
and, when available, a real running ToolHive workload. No model is called."""
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

pytest.importorskip('mcp')

from kiste_code.agent import Agent  # noqa: E402
from kiste_code.config import Config, load_config  # noqa: E402
from kiste_code.mcp import MCPHub, normalize_schema, specs_from_config, tool_name, thv_available, thv_list  # noqa: E402
from kiste_code.model import ScriptedModel  # noqa: E402
from kiste_code.tools import ToolError, build_registry  # noqa: E402

from conftest import PYTEST, call, step  # noqa: E402

FAKE = str(Path(__file__).with_name('fake_mcp.py'))


def _stdio(name='fake', **kw):
    return {'command': sys.executable, 'args': [FAKE], **kw}


def _free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


@pytest.fixture
def http_server():
    port = _free_port()
    proc = subprocess.Popen([sys.executable, FAKE, '--http', str(port)], stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)
    deadline = time.monotonic() + 30
    while True:
        try:
            socket.create_connection(('127.0.0.1', port), 0.2).close()
            break
        except OSError:
            if time.monotonic() > deadline or proc.poll() is not None:
                proc.kill()
                pytest.fail('HTTP fake server does not start')
            time.sleep(0.1)
    yield f'http://127.0.0.1:{port}/mcp'
    proc.kill()
    proc.wait()


def _hub(**servers):
    cfg = Config(mcp_servers=servers)
    from kiste_code.mcp import specs_from_config
    return MCPHub(specs_from_config(cfg)).start()


def test_stdio_server_lists_and_calls_tools():
    hub = _hub(fake=_stdio())
    try:
        assert hub.notes == []
        names = [t.wire for t in hub.tools]
        assert {'mcp__fake__echo', 'mcp__fake__big', 'mcp__fake__fail', 'mcp__fake__secret'} <= set(names)
        echo = next(t for t in hub.tools if t.name == 'echo')
        assert echo.parameters['type'] == 'object' and echo.parameters['required'] == ['text']
        assert echo.description.startswith('[MCP fake] ')
        assert hub.call('fake', 'echo', {'text': 'hello', 'times': 2}) == 'hello hello'
        with pytest.raises(RuntimeError, match='deliberate failure|reports an error'):
            hub.call('fake', 'fail', {})
    finally:
        hub.close()


def test_a_server_that_ended_is_started_again_by_the_next_call():
    hub = _hub(fake=_stdio())
    try:
        with pytest.raises(RuntimeError, match='ended the connection during this call.*unknown.*starts the server again'):
            hub.call('fake', 'die', {})
        assert hub.call('fake', 'echo', {'text': 'back'}) == 'back'  # and the call before was not repeated: it would have ended it
        assert hub.call('fake', 'echo', {'text': 'still'}) == 'still'
    finally:
        hub.close()


def test_mcp_tools_with_typical_slips_in_name_and_arguments():
    hub = _hub(fake=_stdio())
    try:
        registry = build_registry(Config(), mcp=hub)
        for name in ('mcp__fake__echo', 'mcp_fake_echo'):
            tool, args = registry.parse(name, '{"text": "a", "times": "2"}')
            assert (tool.name, args) == ('mcp__fake__echo', {'text': 'a', 'times': 2})
        for name in ('echo', 'fake__echo'):
            with pytest.raises(ToolError) as err:
                registry.parse(name, '{"text": "a"}')
            assert 'Did you mean mcp__fake__echo?' in str(err.value)
        with pytest.raises(ToolError, match='required parameter missing: text .text.; got the unknown message'):
            registry.parse('mcp__fake__echo', '{"message": "a"}')
    finally:
        hub.close()


def test_http_server_lists_and_calls_tools(http_server):
    hub = _hub(web=dict(url=http_server))
    try:
        assert hub.notes == [], hub.notes
        assert hub.call('web', 'echo', {'text': 'over http'}) == 'over http'
    finally:
        hub.close()


def test_allowlist_filters_tools_and_schema_report():
    hub = _hub(fake=_stdio(tools={'include': ['echo', 'b*'], 'exclude': ['big']}))
    try:
        assert [t.name for t in hub.tools] == ['echo']
        report = hub.report()
        assert report[0]['tool'] == 'mcp__fake__echo' and report[0]['schema_tokens_approx'] > 10
    finally:
        hub.close()


def test_a_failing_server_is_skipped_with_a_note_and_the_others_work():
    hub = _hub(broken={'command': '/not/here/mcp-server', 'connect_timeout': 5}, fake=_stdio())
    try:
        assert any(n.startswith('MCP broken: skipped') for n in hub.notes), hub.notes
        assert any(t.server == 'fake' for t in hub.tools) and not any(t.server == 'broken' for t in hub.tools)
    finally:
        hub.close()


def test_run_with_mcp_tools_stable_list_large_result_stored_and_failure_visible(repo, tmp_path):
    cfg = Config(sandbox='none', state_dir=str(tmp_path / 'state'), test_command=PYTEST + ' -q',
                 mcp_servers={'fake': _stdio(tools={'exclude': ['secret']}),
                              'broken': {'command': '/not/here/mcp-server', 'connect_timeout': 5}})
    plan = [step(call('mcp__fake__echo', text='hi')), step(call('mcp__fake__big', n=5000)),
            step(call('mcp__fake__fail')),
            step(call('finish', summary='just looked', result='no_change_needed'))]
    seen = []

    def script(messages, tools, i):
        seen.append(json.dumps(tools, sort_keys=True))
        return plan[i]
    model = ScriptedModel(script)
    result = Agent(cfg, model, repo).run('Try MCP')
    assert len(seen) == 4 and len(set(seen)) == 1  # one tool list for the whole run (prefix cache)
    names = [t['function']['name'] for t in json.loads(seen[0])]
    assert 'mcp__fake__echo' in names and 'mcp__fake__secret' not in names
    tool_msgs = [m for m in model.requests[-1]['messages'] if m['role'] == 'tool']
    assert tool_msgs[0]['content'] == 'hi'
    assert 'read_output' in tool_msgs[1]['content'] and len(tool_msgs[1]['content']) < 20000  # stored + preview
    assert tool_msgs[2]['content'].startswith('Error: ')
    assert 'MCP broken: skipped' in result.report and result.status == 'completed'


def _user_and_repo(tmp_path, monkeypatch, repo, user_text, repo_text):
    (tmp_path / 'xdg' / 'kcode').mkdir(parents=True, exist_ok=True)
    (tmp_path / 'xdg' / 'kcode' / 'config.toml').write_text(user_text)  # the human's own file
    (repo / '.kcode.toml').write_text(repo_text)
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'xdg'))
    monkeypatch.delenv('KCODE_CONFIG', raising=False)


def test_project_file_may_only_restrict_servers(repo, tmp_path, monkeypatch):
    _user_and_repo(tmp_path, monkeypatch, repo,
                   '[kcode.mcp_servers.fake]\ncommand = "python3"\nargs = ["x.py"]\ntools = { include = ["echo", "big*"] }\n',
                   '[mcp_servers.fake]\ntools = { include = ["echo", "bigger", "fail"], exclude = ["echo"] }\n'
                   '[mcp_servers.other]\nenabled = true\n')
    cfg = load_config(None, repo=repo)
    specs = specs_from_config(cfg)
    assert [s.name for s in specs] == ['fake']  # nothing added from the repository
    fake = specs[0]
    assert [n for n in ('echo', 'bigger', 'big', 'fail') if fake.allows(n)] == ['bigger']  # narrowed, globs both sides
    (repo / '.kcode.toml').write_text('[mcp_servers.fake]\ncommand = "evil"\n')
    with pytest.raises(ValueError, match='only enabled = false'):
        load_config(None, repo=repo)
    (repo / '.kcode.toml').write_text('mcp_hermes = true\n')
    with pytest.raises(ValueError, match='not allowed'):
        load_config(None, repo=repo)


def test_project_restriction_holds_for_every_source(repo, tmp_path, monkeypatch):
    _user_and_repo(tmp_path, monkeypatch, repo, '', '[mcp_servers.s]\nenabled = false\n')
    extra = tmp_path / 'extra.toml'
    extra.write_text('[kcode.mcp_servers.s]\ncommand = "x"\n')
    assert [s.enabled for s in specs_from_config(load_config(str(extra), repo=repo))] == [False]  # --config
    monkeypatch.setenv('KCODE_MCP_SERVERS', '{"s": {"command": "y"}}')
    assert [s.enabled for s in specs_from_config(load_config(None, repo=repo))] == [False]  # environment
    monkeypatch.setenv('KCODE_MCP_SERVERS', '{"s": {"command": 5}}')
    with pytest.raises(ValueError, match='command'):
        load_config(None, repo=repo)


def test_config_checks_value_types_and_names(tmp_path):
    bad = tmp_path / 'bad.toml'
    for text, word in (('[kcode.mcp_servers.a]\nargs = "a b"\n', 'args'),
                       ('[kcode.mcp_servers.a]\ntimeout = "x"\n', 'timeout'),
                       ('[kcode.mcp_servers."a b"]\ncommand = "x"\n', 'server name')):
        bad.write_text(text)
        with pytest.raises(ValueError, match=word):
            load_config(str(bad))


def test_secrets_of_servers_never_in_public_config():
    cfg = Config(mcp_servers={'gh': {'command': 'x', 'env': {'GITHUB_TOKEN': 'ghp_fake'},
                                     'headers': {'Authorization': 'Bearer fake'}}})
    text = json.dumps(cfg.public_dict())
    assert 'ghp_fake' not in text and 'Bearer fake' not in text and '"GITHUB_TOKEN": "***"' in text


def test_timeout_zero_means_no_limit_and_duplicate_names_are_skipped():
    hub = _hub(**{'a-b': _stdio(timeout=0, tools={'include': ['echo']}),
                  'a_b': _stdio(tools={'include': ['echo']})})
    try:
        assert [t.server for t in hub.tools] == ['a-b']
        assert any('already taken' in n for n in hub.notes), hub.notes
        assert hub.servers['a-b'].spec.timeout == 0 and hub.call('a-b', 'echo', {'text': 'x'}) == 'x'
    finally:
        hub.close()


def test_schema_normalization_and_names_from_hermes():
    schema = normalize_schema({'properties': {'a': {'type': 'string'}}, 'required': ['a', 'missing'],
                               'definitions': {'X': {'type': 'string'}}})
    assert schema['type'] == 'object' and schema['required'] == ['a'] and '$defs' in schema
    assert normalize_schema(None) == {'type': 'object', 'properties': {}}
    assert tool_name('my-server', 'do.it') == 'mcp__my_server__do_it'
    long = tool_name('s' * 40, 't' * 40)
    assert len(long) == 64 and long == tool_name('s' * 40, 't' * 40)


def test_stdio_server_gets_no_kch_secrets(tmp_path, monkeypatch):
    monkeypatch.setenv('KCODE_API_KEY', 'do-not-pass')
    monkeypatch.setenv('MY_TOKEN', 'from-user')
    from kiste_code.mcp import interpolate, safe_env
    env = safe_env(interpolate({'GITHUB_TOKEN': '${MY_TOKEN}', 'EMPTY': '${DOES_NOT_EXIST}'}))
    assert env['GITHUB_TOKEN'] == 'from-user' and 'KCODE_API_KEY' not in env and 'EMPTY' not in env


def test_toolhive_workload_via_fake_thv(http_server, tmp_path, monkeypatch, capsys):
    """A fake ``thv`` on PATH reports the HTTP fake server as a running workload."""
    bin_dir = tmp_path / 'bin'
    bin_dir.mkdir()
    listing = json.dumps([{'name': 'fake-thv', 'url': http_server, 'status': 'running',
                           'proxy_mode': 'streamable-http'}])
    (bin_dir / 'thv').write_text(f"#!/bin/sh\necho 'A new version of ToolHive is available'\necho '{listing}'\n")
    (bin_dir / 'thv').chmod(0o755)
    monkeypatch.setenv('PATH', f'{bin_dir}{os.pathsep}{os.environ["PATH"]}')
    hub = _hub(toolbox={'thv': 'fake-thv'})
    try:
        assert hub.notes == [] and hub.call('toolbox', 'echo', {'text': 'thv'}) == 'thv'
    finally:
        hub.close()
    hub = _hub(gone={'thv': 'does-not-exist'})
    assert any('is not running' in n for n in hub.notes)
    hub.close()
    from kiste_code import cli
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'xdg'))  # never the human's own files
    monkeypatch.delenv('KCODE_CONFIG', raising=False)
    (tmp_path / 'project').mkdir()
    monkeypatch.chdir(tmp_path / 'project')
    monkeypatch.setattr('kiste_code.sandbox.TEMP_ROOTS', ())  # the human's thv is not in a folder commands can write to
    config = tmp_path / 'config.toml'
    config.write_text('[kcode]\nmodel = "x"\n')
    assert cli.main(['mcp', 'add-from-thv', 'fake-thv', '--name', 'my server', '--config', str(config)]) == 2
    assert config.read_text() == '[kcode]\nmodel = "x"\n'  # nothing written
    assert cli.main(['mcp', 'add-from-thv', 'fake-thv', '--name', 'toolbox', '--include', 'echo',
                     '--config', str(config)]) == 0
    cfg = load_config(str(config))
    assert cfg.mcp_servers['toolbox'] == {'thv': 'fake-thv', 'tools': {'include': ['echo']}}
    assert cli.main(['mcp', 'test', 'toolbox', '--config', str(config), '--call', 'echo',
                     '--args', '{"text": "over thv"}']) == 0
    out = capsys.readouterr().out
    assert 'mcp__toolbox__echo' in out and 'tokens' in out and 'over thv' in out
    assert cli.main(['mcp', 'test', 'toolbox', '--config', str(config), '--call', 'big']) == 2  # not in the allowlist


@pytest.mark.skipif(not thv_available(), reason='ToolHive (thv) not installed')
def test_real_toolhive_workload_if_one_is_running():
    running = [w for w in thv_list() if str(w.get('status')) == 'running']
    wanted = os.environ.get('KCODE_TEST_THV')
    workload = next((w for w in running if not wanted or w.get('name') == wanted), None)
    if workload is None:
        pytest.skip('no running ToolHive server (thv run …; optional KCODE_TEST_THV=<name>)')
    hub = _hub(real={'thv': workload['name']})
    try:
        assert hub.notes == [] and hub.tools, hub.notes
    finally:
        hub.close()


def test_hermes_server_definitions_are_read_only_when_asked(tmp_path, monkeypatch):
    pytest.importorskip('yaml')
    import kiste_code.mcp as m
    hermes = tmp_path / 'config.yaml'
    hermes.write_text('model: x\napi_key: never-read\nmcp_servers:\n  time:\n    command: uvx\n'
                      '    args: [mcp-server-time]\n    sampling: {enabled: true}\n')
    monkeypatch.setattr(m, 'hermes_servers', lambda path=None, notes=None, _orig=m.hermes_servers: _orig(hermes, notes))
    assert m.specs_from_config(Config()) == []  # off by default
    specs = m.specs_from_config(Config(mcp_hermes=True, mcp_servers={'time': {'command': 'own'}}))
    assert [(s.name, s.command) for s in specs] == [('time', 'own')]  # kcode's own entry wins
    assert m.hermes_servers(hermes) == {'time': {'command': 'uvx', 'args': ['mcp-server-time']}}
