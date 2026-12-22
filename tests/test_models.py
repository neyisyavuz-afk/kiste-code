"""Model profiles, secrets, health/checkpoint display, `kcode model`, token streaming and abort.

Fake servers only (no real model)."""
import json
import re
import threading
import time
from pathlib import Path

import pytest

from kiste_code import models as mp
from kiste_code.agent import Agent
from kiste_code.cli import main
from kiste_code.config import Config, load_config
from kiste_code.model import OpenAIChatModel, ScriptedModel

from conftest import call, step
from fake_qwen import FakeQwen, Raw, xml_call

QWEN_ROOT_UNC = '/srv/models/Qwen3.8-27B-Uncensored-Swift-W4A16'
QWEN_ROOT_STOCK = '/srv/models/Qwen3.8-27B-W4A16-AutoRound'


def write_config(tmp_path, body: str) -> Path:
    path = tmp_path / 'kcode.toml'
    path.write_text(body)
    return path


PROFILES = '''
[kcode]
default_model = "qwen38-uncensored"
sandbox = "none"

[models.qwen38-uncensored]
label = "Qwen 3.8 27B Uncensored (Long)"
base_url = "{url}"
model = "qwen3.8-27b-uncensored"
context_window = 150000
api_key = "${{KCODE_TEST_KEY}}"
service = "vllm-serving"
checkpoint = "uncensored"
checkpoint_match = "*Uncensored*"
switch = "echo switch-model"

[models.qwen38-stock]
label = "Qwen 3.8 27B Stock (Long)"
base_url = "{url}"
model = "qwen3.8-27b"
context_window = 150000
checkpoint = "stock"
checkpoint_match = "Qwen3.8-27B-W4A16-AutoRound"

[models.local-moe-mini]
base_url = "http://127.0.0.1:9/v1"
model = "local-moe-mini"
context_window = 200000
start = "echo start moe"

[models.openai-compatible]
base_url = "https://api.example.invalid/v1"
model = "gpt-whatever"
context_window = 128000
api_key_env = "KCODE_TEST_KEY"
headers = {{ X-Team = "kcode", Authorization-Extra = "${{KCODE_TEST_KEY}}" }}
'''


@pytest.fixture
def env_key(monkeypatch):
    monkeypatch.setenv('KCODE_TEST_KEY', 'sk-test-geheim-1234567890')
    monkeypatch.delenv('KCODE_PROFILE', raising=False)
    monkeypatch.delenv('KCODE_MODEL', raising=False)
    return 'sk-test-geheim-1234567890'


def test_profiles_parse_apply_and_budgets_follow_the_window(tmp_path, env_key):
    path = write_config(tmp_path, PROFILES.format(url='http://127.0.0.1:18020/v1'))
    cfg = load_config(str(path), {'state_dir': str(tmp_path / 's')})
    assert cfg.profile == 'qwen38-uncensored' and cfg.model == 'qwen3.8-27b-uncensored'
    assert cfg.api_key == env_key  # ${VAR} expanded
    ink = load_config(str(path), {'profile': 'local-moe-mini', 'state_dir': str(tmp_path / 's')})
    assert ink.base_url == 'http://127.0.0.1:9/v1' and ink.context_window == 200000
    assert ink.trigger_tokens == 200000 - 20000 - 200000 // 7 and ink.reply_tokens == 200000 // 7
    # --model with a profile name selects the profile; another value stays the model id (old behaviour)
    assert load_config(str(path), {'model': 'qwen38-stock'}).profile == 'qwen38-stock'
    old = load_config(str(path), {'model': 'custom-id'})
    assert old.profile == 'qwen38-uncensored' and old.model == 'custom-id'
    std = load_config(str(path), {'profile': 'standard'})
    assert std.profile == '' and std.base_url == 'http://127.0.0.1:18030/v1'
    with pytest.raises(ValueError, match='unknown'):
        load_config(str(path), {'profile': 'doesnotexist'})


def test_kch_profile_env_and_kch_model_env(tmp_path, env_key, monkeypatch):
    path = write_config(tmp_path, PROFILES.format(url='http://127.0.0.1:18020/v1'))
    monkeypatch.setenv('KCODE_PROFILE', 'local-moe-mini')
    assert load_config(str(path)).profile == 'local-moe-mini'
    monkeypatch.delenv('KCODE_PROFILE')
    monkeypatch.setenv('KCODE_MODEL', 'qwen38-stock')
    assert load_config(str(path)).profile == 'qwen38-stock'
    monkeypatch.setenv('KCODE_MODEL', 'raw-id')
    cfg = load_config(str(path))
    # an active profile is the endpoint: KCODE_MODEL/KCODE_BASE_URL/KCODE_API_KEY of [kcode] do not leak into it
    assert cfg.profile == 'qwen38-uncensored' and cfg.model == 'qwen3.8-27b-uncensored'
    monkeypatch.delenv('KCODE_MODEL')
    monkeypatch.setenv('KCODE_API_KEY', 'lokal-geheim-123')
    monkeypatch.setenv('KCODE_BASE_URL', 'http://127.0.0.1:2/v1')
    remote = load_config(str(path), {'profile': 'openai-compatible'})
    assert remote.api_key == env_key and remote.base_url == 'https://api.example.invalid/v1'
    assert load_config(str(path), {'profile': 'standard'}).base_url == 'http://127.0.0.1:2/v1'
    with pytest.raises(ValueError, match='contradict'):
        load_config(str(path), {'profile': 'qwen38-stock', 'model': 'local-moe-mini'})


def test_old_config_without_profiles_is_unchanged(tmp_path, monkeypatch):
    monkeypatch.delenv('KCODE_PROFILE', raising=False)
    path = write_config(tmp_path, '[kcode]\nbase_url = "http://127.0.0.1:18020/v1"\nmodel = "qwen3.8-27b"\n')
    cfg = load_config(str(path), {'model': 'x'})
    assert (cfg.profile, cfg.model, cfg.base_url) == ('', 'x', 'http://127.0.0.1:18020/v1')
    # top-level [models.*] without [kcode] works too
    path.write_text('[models.a]\nbase_url = "http://h/v1"\nmodel = "m"\n')
    assert load_config(str(path), {'profile': 'a'}).base_url == 'http://h/v1'


def test_literal_secrets_are_refused_and_repo_file_cannot_add_profiles(tmp_path, repo):
    path = write_config(tmp_path, '[models.a]\nbase_url = "http://h/v1"\nmodel = "m"\napi_key = "sk-literal"\n')
    with pytest.raises(ValueError, match='ENVIRONMENT_VARIABLE'):
        load_config(str(path))
    path.write_text('[models.a]\nbase_url = "http://h/v1"\nmodel = "m"\nheaders = { Authorization = "Bearer x" }\n')
    with pytest.raises(ValueError, match='headers.Authorization'):
        load_config(str(path))
    (repo / '.kcode.toml').write_text('[kcode.models.evil]\nbase_url = "http://evil/v1"\nmodel = "m"\n')
    with pytest.raises(ValueError, match='not allowed'):
        load_config(None, repo=repo)


def test_secrets_masked_in_config_and_profile_views(tmp_path, env_key, capsys, monkeypatch, repo):
    path = write_config(tmp_path, PROFILES.format(url='http://127.0.0.1:9/v1'))
    cfg = load_config(str(path), {'profile': 'openai-compatible'})
    assert cfg.headers['Authorization-Extra'] == env_key and cfg.api_key == env_key
    text = json.dumps(cfg.public_dict(), ensure_ascii=False)
    assert env_key not in text and '${KCODE_TEST_KEY}' in text
    monkeypatch.chdir(repo)
    assert main(['config', '--config', str(path), '--no-mcp', '--profile', 'openai-compatible', '--no-check']) == 0
    out = capsys.readouterr().out
    assert env_key not in out and '"profile": "openai-compatible"' in out
    assert main(['model', 'list', '--config', str(path), '--no-check']) == 0
    out = capsys.readouterr().out
    assert env_key not in out and 'qwen38-stock' in out and 'local-moe-mini' in out and 'standard' in out


def test_health_checkpoint_honest_on_shared_port(tmp_path, env_key):
    server = FakeQwen(lambda b, i: 'x', models=[
        {'id': 'qwen3.8-27b', 'root': QWEN_ROOT_UNC, 'max_model_len': 150000},
        {'id': 'qwen3.8-27b-uncensored', 'root': QWEN_ROOT_UNC, 'max_model_len': 150000}])
    try:
        path = write_config(tmp_path, PROFILES.format(url=server.url))
        cfg = load_config(str(path))
        plist = mp.profiles(cfg.models, cfg)
        unc = mp.check_health(mp.find(plist, 'qwen38-uncensored'), plist)
        assert server.headers_seen.get('Authorization') == f'Bearer {env_key}'
        stock = mp.check_health(mp.find(plist, 'qwen38-stock'), plist)
        assert unc.usable and unc.checkpoint == 'Qwen3.8-27B-Uncensored-Swift-W4A16' and unc.checkpoint_ok
        # stock profile while the uncensored checkpoint is loaded: never shown as stock
        assert not stock.usable and stock.checkpoint_ok is False and 'wrong checkpoint' in stock.summary
        assert 'Uncensored' in mp.describe(mp.find(plist, 'qwen38-stock'), stock)
        # no root on the server: same service, checkpoint unknown
        server.models = [{'id': 'qwen3.8-27b'}, {'id': 'qwen3.8-27b-uncensored'}]
        stock = mp.check_health(mp.find(plist, 'qwen38-stock'), plist)
        assert stock.usable and 'same service – checkpoint unknown' in stock.notes
        # checkpoint file as fallback
        marker = tmp_path / 'active-model'
        marker.write_text(QWEN_ROOT_STOCK + '\n')
        prof = mp.find(plist, 'qwen38-stock')
        prof.checkpoint_file = str(marker)
        assert mp.check_health(prof, plist).checkpoint_ok is True
    finally:
        server.close()


def test_short_server_window_is_a_warning_and_sets_the_budgets(tmp_path, env_key):
    server = FakeQwen(lambda b, i: 'x', models=[{'id': 'qwen3.8-27b-uncensored', 'root': QWEN_ROOT_UNC,
                                                  'max_model_len': 60000}])
    try:
        path = write_config(tmp_path, PROFILES.format(url=server.url))
        cfg = load_config(str(path))
        plist = mp.profiles(cfg.models, cfg)
        health = mp.check_health(mp.find(plist, 'qwen38-uncensored'), plist)
        assert health.usable and health.level == 'warning'
        assert any('Server runs with 60k instead of 150k – start the server with the full context?' in n for n in health.notes)
        run_cfg, note = mp.served_window(cfg, health)
        assert run_cfg.context_window == 60000 and run_cfg.trigger_tokens == 60000 - 6000 - 60000 // 7 and note
    finally:
        server.close()


def test_unreachable_profile_gives_status_and_start_hint_not_a_crash(tmp_path, capsys, env_key):
    path = write_config(tmp_path, PROFILES.format(url='http://127.0.0.1:9/v1'))
    cfg = load_config(str(path))
    plist = mp.profiles(cfg.models, cfg)
    health = mp.check_health(mp.find(plist, 'local-moe-mini'), plist, timeout=1)
    assert not health.reachable and 'unreachable' in health.summary and 'echo start moe' in health.hint
    assert main(['model', 'check', 'local-moe-mini', '--config', str(path)]) == 1
    assert 'hint' in capsys.readouterr().out
    # start needs a confirmation; without a terminal nothing runs
    assert main(['model', 'start', 'local-moe-mini', '--config', str(path), '--state-dir', str(tmp_path / 's')]) == 1
    assert not (tmp_path / 'dienste').exists()


def test_kch_model_use_remembers_per_repo(tmp_path, repo, env_key, capsys):
    path = write_config(tmp_path, PROFILES.format(url='http://127.0.0.1:9/v1'))
    state = str(tmp_path / 'state' / 'runs')
    # a stopped local profile with a start command stays selectable (server started later)
    assert main(['model', 'use', 'local-moe-mini', '--config', str(path), '--repo', str(repo),
                 '--state-dir', state]) == 0
    out = capsys.readouterr().out
    assert 'local-moe-mini remembered' in out and 'kcode model start local-moe-mini' in out
    assert load_config(str(path), {'state_dir': state}, repo=repo).profile == 'local-moe-mini'
    # an unreachable profile without a start command fails and leaves the choice in place
    assert main(['model', 'use', 'qwen38-stock', '--config', str(path), '--repo', str(repo),
                 '--state-dir', state]) == 1
    out = capsys.readouterr().out
    assert 'not accepted' in out and 'Keeping local-moe-mini' in out
    assert load_config(str(path), {'state_dir': state}, repo=repo).profile == 'local-moe-mini'
    # --yes forces the switch without acceptance
    assert main(['model', 'use', 'qwen38-stock', '--yes', '--config', str(path), '--repo', str(repo),
                 '--state-dir', state]) == 0
    assert load_config(str(path), {'state_dir': state}, repo=repo).profile == 'qwen38-stock'
    assert load_config(str(path), {'state_dir': state}).profile == 'qwen38-uncensored'  # other places: default


def test_resume_keeps_the_session_profile(tmp_path, repo, env_key, monkeypatch, capsys):
    from kiste_code import cli
    path = write_config(tmp_path, PROFILES.format(url='http://127.0.0.1:9/v1'))
    state = str(tmp_path / 'state')
    monkeypatch.setattr(cli, 'OpenAIChatModel', lambda c: ScriptedModel([step(call('finish', summary='ok', result='keine_aenderung_noetig'))] * 3))
    assert main(['run', 'x', '--repo', str(repo), '--config', str(path), '--profile', 'qwen38-stock',
                 '--state-dir', state, '--quiet']) == 0
    run = next(Path(state).glob('*/session.json'))
    assert json.loads(run.read_text())['profile'] == 'qwen38-stock'
    seen = {}
    monkeypatch.setattr(cli, 'OpenAIChatModel', lambda c: seen.setdefault('cfg', c) and ScriptedModel(
        [step(call('finish', summary='ok', result='keine_aenderung_noetig'))] * 3))
    assert main(['resume', 'last', 'continue', '--config', str(path), '--state-dir', state, '--quiet']) == 0
    assert seen['cfg'].profile == 'qwen38-stock'
    assert main(['resume', 'last', 'continue', '--config', str(path), '--state-dir', state, '--quiet',
                 '--profile', 'local-moe-mini']) == 2
    assert 'new session' in capsys.readouterr().err
    monkeypatch.setenv('KCODE_PROFILE', 'local-moe-mini')  # also through the environment: no model mixing
    assert main(['resume', 'last', 'continue', '--config', str(path), '--state-dir', state, '--quiet']) == 2
    monkeypatch.delenv('KCODE_PROFILE')
    # a session stored before profiles existed keeps the [kcode] values (standard), not default_model
    data = json.loads(run.read_text())
    del data['profile']
    run.write_text(json.dumps(data))
    seen.clear()
    assert main(['resume', 'last', 'continue', '--config', str(path), '--state-dir', state, '--quiet']) == 0
    assert seen['cfg'].profile == '' and seen['cfg'].base_url == 'http://127.0.0.1:18030/v1'


# ---- streaming ------------------------------------------------------------------------------
SCRIPT = [Raw('<think>I read calc.py first.</think>\n' + xml_call('read_file', path='calc.py')),
          Raw('<think>add subtracts.</think>\n' + xml_call('edit_file', path='calc.py', old_string='    return a - b',
                                                              new_string='    return a + b')),
          Raw('<think>done</think>\n' + xml_call('finish', summary='add fixed', result='geaendert'))]


@pytest.mark.parametrize('key', ['reasoning_content', 'reasoning'])
def test_streamed_session_is_byte_identical_to_non_streamed(repo, cfg, tmp_path, key):
    """Same script, once streamed, once not: the requests (prompts) and stored replies are equal."""
    sessions = []
    for stream in (False, True):
        subprocess_reset(repo)
        server = FakeQwen(lambda b, i: SCRIPT[min(i, 2)], reasoning_key=key)
        deltas = []
        try:
            run_cfg = cfg.__class__(**{**vars(cfg), 'base_url': server.url, 'state_dir': str(tmp_path / f's{stream}')})
            model = OpenAIChatModel(run_cfg, retries=0, stream=stream, on_delta=lambda k, t: deltas.append((k, t)))
            agent = Agent(run_cfg, model, repo)
            agent.run('Fix add')
            bodies = [{k: v for k, v in b.items() if k not in ('stream', 'stream_options')} for b in server.requests]
            ids = lambda text: re.sub(r'chatcmpl-tool-[0-9a-f]{16}', 'ID', text)  # the fake server's random call ids
            sessions.append((ids(json.dumps(bodies, sort_keys=True)), ids(json.dumps(agent.messages, sort_keys=True))))
            if stream:
                assert all(b.get('stream') and b['stream_options'] == {'include_usage': True} for b in server.requests)
                assert any(k == 'reasoning' and t.startswith('I read') for k, t in deltas) and any(k == 'tool' for k, _ in deltas)
                assert agent.meter.anchor_tokens is not None  # usage measured from the stream
        finally:
            server.close()
    assert sessions[0] == sessions[1]


def subprocess_reset(repo):
    import subprocess
    subprocess.run(['git', 'checkout', '--', '.'], cwd=repo, check=True)


def test_abort_ends_the_request_in_flight(cfg):
    server = FakeQwen(lambda b, i: Raw('<think>' + 'long ' * 400 + '</think>ok'), delay=0.02)
    try:
        model = OpenAIChatModel(cfg.__class__(**{**vars(cfg), 'base_url': server.url}), retries=0, stream=True,
                                on_delta=lambda k, t: None)
        threading.Timer(0.3, model.abort).start()
        start = time.time()
        with pytest.raises(KeyboardInterrupt):
            model.complete([{'role': 'user', 'content': 'x'}], [])
        assert time.time() - start < 3
        # the next request is not poisoned
        server.delay = 0
        assert model.complete([{'role': 'user', 'content': 'x'}], []).content == 'ok'
        assert model.abort() is False  # nothing in flight
    finally:
        server.close()


def test_example_config_ships_the_example_profiles(monkeypatch):
    """kcode.example.toml: the tested Qwen 4 profile (262k, room for the notes turn), a reasoning model on vLLM (150k)
    and a generic endpoint; every profile loads and derives its budgets from its own window."""
    monkeypatch.delenv('KCODE_PROFILE', raising=False)
    path = Path(__file__).resolve().parent.parent / 'kcode.example.toml'
    cfg = load_config(str(path))
    assert list(cfg.models) == ['qwen4', 'qwen38-vllm', 'openai-compatible']
    assert cfg.profile == 'qwen4' and (cfg.base_url, cfg.model) == ('http://127.0.0.1:8080/v1', 'qwen4-35b-a3b')
    assert (cfg.context_window, cfg.reply_tokens, cfg.trigger_tokens) == (262144, 41000, 194930)
    assert cfg.keep_recent_tokens == 20000 and cfg.inline_result_chars == 12000
    from kiste_code.config import effort_value
    assert cfg.reasoning_effort == 'high' and effort_value(cfg, 'high') == 'high' and not cfg.reasoning_effort_map
    vllm = load_config(str(path), {'profile': 'qwen38-vllm'})
    assert effort_value(vllm, 'high') == 'xhigh'  # that template knows no "high": the profile maps it
    assert vllm.context_window == 150000 and vllm.trigger_tokens < cfg.trigger_tokens
    assert load_config(str(path), {'profile': 'openai-compatible'}).context_window == 128000


def test_headless_run_refuses_a_profile_whose_checkpoint_is_not_loaded(tmp_path, repo, env_key, capsys):
    server = FakeQwen(lambda b, i: Raw(xml_call('finish', summary='x', result='keine_aenderung_noetig')), models=[
        {'id': 'qwen3.8-27b', 'root': QWEN_ROOT_UNC, 'max_model_len': 150000},
        {'id': 'qwen3.8-27b-uncensored', 'root': QWEN_ROOT_UNC, 'max_model_len': 150000}])
    try:
        path = write_config(tmp_path, PROFILES.format(url=server.url))
        state = str(tmp_path / 'state')
        assert main(['run', 'x', '--repo', str(repo), '--config', str(path), '--profile', 'qwen38-stock',
                     '--state-dir', state, '--quiet']) == 2
        assert 'wrong checkpoint' in capsys.readouterr().err and not server.requests  # nothing sent
        assert main(['run', 'x', '--repo', str(repo), '--config', str(path), '--profile', 'qwen38-uncensored',
                     '--state-dir', state, '--quiet']) == 0
    finally:
        server.close()


def test_abort_also_ends_a_retry_back_off(cfg):
    model = OpenAIChatModel(cfg.__class__(**{**vars(cfg), 'base_url': 'http://127.0.0.1:9/v1'}), retries=5)
    threading.Timer(0.5, model.abort).start()
    start = time.time()
    with pytest.raises(KeyboardInterrupt):
        model.complete([{'role': 'user', 'content': 'x'}], [])
    assert time.time() - start < 3  # not the 2+4+8+16+32 s back-off


def test_tui_shell_does_not_share_the_terminal(repo):
    from kiste_code.sandbox import Shell, Workspace
    shell = Shell(Workspace(repo), 'none', True, 0)
    shell.detach_terminal = True
    out = shell.run('python3 -c "import os; print(os.getsid(0) == os.getpid())"').output
    assert 'True' in out


def test_a_profile_never_inherits_key_or_headers_of_kch(tmp_path, monkeypatch):
    monkeypatch.delenv('KCODE_PROFILE', raising=False)
    monkeypatch.setenv('KCODE_LOCAL_KEY', 'lokal-geheim-4711')
    path = write_config(tmp_path, '[kcode]\napi_key = "${KCODE_LOCAL_KEY}"\nheaders = { X-Lokal = "${KCODE_LOCAL_KEY}" }\n'
                                  '[models.remote]\nbase_url = "https://api.example.invalid/v1"\nmodel = "m"\n')
    cfg = load_config(str(path), {'profile': 'remote'})
    assert cfg.api_key == '' and cfg.headers == {}
    std = load_config(str(path), {'profile': 'standard'})
    assert std.api_key == 'lokal-geheim-4711' and std.headers == {'X-Lokal': 'lokal-geheim-4711'}


def test_kch_model_naming_a_profile_is_never_a_model_id(tmp_path, env_key, monkeypatch):
    path = write_config(tmp_path, PROFILES.format(url='http://127.0.0.1:9/v1'))
    monkeypatch.setenv('KCODE_MODEL', 'local-moe-mini')
    cfg = load_config(str(path), {'profile': 'standard'})
    assert cfg.profile == '' and cfg.model == 'qwen3.8-27b'


def test_abort_while_connecting_cuts_the_new_socket(cfg):
    import socket
    model = OpenAIChatModel(cfg)
    a, b = socket.socketpair()
    try:
        model._active = True
        assert model.abort() is True  # complete() running, socket not yet there
        model._track(a)
        a.settimeout(2)
        assert a.recv(10) == b''  # shut down at once
    finally:
        a.close()
        b.close()


# ---- no built-in endpoint: base_url and model come from a profile or the configuration ------------------
def test_without_endpoint_the_defaults_are_empty_and_named():
    from kiste_code.config import endpoint_problem
    cfg = Config()
    assert cfg.base_url == '' and cfg.model == ''
    problem = endpoint_problem(cfg)
    assert 'base_url and model not set' in problem and 'kcode.example.toml' in problem
    assert endpoint_problem(Config(base_url='http://127.0.0.1:8000/v1', model='m')) == ''


def test_a_request_without_endpoint_fails_clearly_and_sends_nothing():
    from kiste_code.model import ModelError, OpenAIChatModel
    with pytest.raises(ModelError, match='No model endpoint: model not set'):
        OpenAIChatModel(Config(base_url='http://127.0.0.1:9/v1'), retries=0).complete(
            [{'role': 'user', 'content': 'x'}], [])


def test_kch_run_without_endpoint_stops_before_the_agent(repo, tmp_path, capsys):
    from kiste_code.config import global_config_path
    global_config_path().unlink()  # no [kcode] base_url/model anywhere
    code = main(['run', 'x', '--repo', str(repo), '--state-dir', str(tmp_path / 'state'), '--sandbox', 'none',
                 '--non-interactive'])
    assert code == 2
    assert 'No model endpoint: base_url and model not set' in capsys.readouterr().err
    assert not (tmp_path / 'state').exists() or not any((tmp_path / 'state').iterdir())


def test_health_of_a_profile_without_endpoint_says_so():
    prof = mp.Profile(name=mp.STANDARD, label='x', provider='openai', base_url='', model='', context_window=65536)
    health = mp.check_health(prof)
    assert not health.reachable and 'no endpoint set' in health.summary
