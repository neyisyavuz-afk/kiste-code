"""I: backend manifests, swappable profiles, chat acceptance with fallback."""
from dataclasses import fields
import pytest
from kiste_code import backends
from kiste_code.config import Config, effort_via
from kiste_code.model import reply_from_payload
from kiste_code.models import check_profiles
def test_every_manifest_has_the_swappable_fields():
    assert {f.name for f in fields(backends.BackendManifest)} == {
        'name', 'provider', 'endpoint', 'models_endpoint', 'tool_call_format', 'reasoning_via',
        'match_models', 'log_hint'}
    for name, manifest in backends.MANIFESTS.items():
        assert manifest.name == name and manifest.provider
        assert manifest.endpoint.startswith('/') and manifest.models_endpoint.startswith('/')
        assert manifest.tool_call_format in backends.TOOL_CALL_FORMATS
        assert manifest.reasoning_via in ('none', 'chat_template_kwargs', 'reasoning_effort', 'reasoning')
def test_resolution_prefers_backend_then_provider_then_model_pattern():
    assert backends.manifest_for(Config(model='m', backend='vllm')).name == 'vllm'
    assert backends.manifest_for(Config(model='m', provider='vllm')).name == 'vllm'
    assert backends.manifest_for(Config(model='qwen3.8-27b')).name == 'vllm'
    assert backends.manifest_for(Config(model='qwen3.8-27b', provider='openai')).name == 'openai-compatible'
    assert backends.manifest_for(Config(model='llama-4')).name == 'openai-compatible'
    assert effort_via(Config(model='qwen3.8-27b')) == 'chat_template_kwargs'
    assert effort_via(Config(model='llama-4', provider='openai')) == 'none'
    assert effort_via(Config(model='llama-4', backend='vllm')) == 'chat_template_kwargs'
    assert effort_via(Config(model='qwen3.8-27b', reasoning_effort_via='reasoning_effort')) == 'reasoning_effort'
def test_profile_can_select_a_manifest_and_user_values_win(tmp_path, monkeypatch):
    monkeypatch.delenv('KCODE_PROFILE', raising=False)
    path = tmp_path / 'k.toml'
    path.write_text('[kcode]\nsandbox = "none"\ndefault_model = "swap"\n'
                    'context_window = 32768\ntemperature = 0.2\ntop_p = 0.8\ntop_k = 40\n'
                    '[models.swap]\nbase_url = "http://127.0.0.1:9/v1"\nmodel = "generic"\nbackend = "vllm"\n'
                    'tool_call_format = "openai"\n')
    cfg = __import__('kiste_code.config', fromlist=['load_config']).load_config(str(path))
    assert cfg.backend == 'vllm' and cfg.profile == 'swap'
    assert (cfg.context_window, cfg.temperature, cfg.top_p, cfg.top_k) == (32768, 0.2, 0.8, 40)
    assert cfg.tool_call_format == 'openai'
    with pytest.raises(ValueError, match='backend'):
        check_profiles({'x': {'base_url': 'http://h/v1', 'model': 'm', 'backend': 'nope'}}, 'test')
def test_tool_call_format_controls_text_call_parsing():
    payload = {'choices': [{'message': {'role': 'assistant', 'content':
                                        '<tool_call>{"name": "read_file", "arguments": {"path": "a.py"}}</tool_call>'},
                            'finish_reason': 'tool_calls'}]}
    auto = reply_from_payload(payload)
    assert auto.tool_calls and auto.tool_calls[0].name == 'read_file'
    manual = reply_from_payload(payload, tool_call_format='openai')
    assert not manual.tool_calls and '<tool_call>' in manual.content
def test_model_use_accepts_a_stopped_local_profile_with_start_command(tmp_path, repo, capsys, monkeypatch):
    from kiste_code.cli import main
    from kiste_code.config import load_config
    monkeypatch.delenv('KCODE_PROFILE', raising=False)
    path = tmp_path / 'k.toml'
    path.write_text('[kcode]\nsandbox = "none"\ndefault_model = "local"\n'
                    '[models.local]\nbase_url = "http://127.0.0.1:9/v1"\nmodel = "local-model"\nstart = "true"\n')
    state = str(tmp_path / 'state' / 'runs')
    assert main(['model', 'use', 'local', '--config', str(path), '--repo', str(repo),
                 '--state-dir', state]) == 0
    out = capsys.readouterr().out
    assert 'local remembered' in out and 'kcode model start local' in out
    assert load_config(str(path), {'state_dir': state}, repo=repo).profile == 'local'
def test_model_use_runs_acceptance_and_falls_back_automatically(tmp_path, repo, capsys, monkeypatch):
    from kiste_code.cli import main
    from fake_qwen import FakeQwen, xml_call
    monkeypatch.delenv('KCODE_PROFILE', raising=False)
    good = FakeQwen(lambda b, i: xml_call('finish', summary='ok', result='keine_aenderung_noetig'),
                    models=[{'id': 'good-model'}])
    broken = FakeQwen(lambda b, i: (500, {'error': {'message': 'chat broken'}}), models=[{'id': 'broken-model'}])
    try:
        path = tmp_path / 'k.toml'
        path.write_text('[kcode]\ndefault_model = "good"\nsandbox = "none"\n'
                        '[models.good]\nbase_url = "%s"\nmodel = "good-model"\n'
                        '[models.bad]\nbase_url = "http://127.0.0.1:9/v1"\nmodel = "bad-model"\n'
                        '[models.broken]\nbase_url = "%s"\nmodel = "broken-model"\n' % (good.url, broken.url))
        state = str(tmp_path / 'state' / 'runs')
        # bad: reachability fails, the previous choice (good) stays active
        assert main(['model', 'use', 'bad', '--config', str(path), '--repo', str(repo), '--state-dir', state]) == 1
        out = capsys.readouterr().out
        assert 'not accepted' in out and 'Keeping good' in out
        assert __import__('kiste_code.config', fromlist=['load_config']).load_config(
            str(path), {'state_dir': state}, repo=repo).profile == 'good'
        # broken: /models answers, the short chat request with a tool call fails -> not accepted
        assert main(['model', 'use', 'broken', '--config', str(path), '--repo', str(repo),
                     '--state-dir', state]) == 1
        assert 'not accepted' in capsys.readouterr().out and len(broken.requests) == 1
        assert broken.requests[0]['tools'][0]['function']['name'] == 'ping'
        assert __import__('kiste_code.config', fromlist=['load_config']).load_config(
            str(path), {'state_dir': state}, repo=repo).profile == 'good'
        # --no-check skips the network checks and remembers the profile
        assert main(['model', 'use', 'broken', '--no-check', '--config', str(path), '--repo', str(repo),
                     '--state-dir', state]) == 0
        assert len(broken.requests) == 1
        # good: acceptance succeeds (with a chat request) and is remembered
        assert main(['model', 'use', 'good', '--config', str(path), '--repo', str(repo),
                     '--state-dir', state]) == 0
        assert good.requests and good.requests[-1]['tools'][0]['function']['name'] == 'ping'
        assert __import__('kiste_code.config', fromlist=['load_config']).load_config(
            str(path), {'state_dir': state}, repo=repo).profile == 'good'
    finally:
        good.close()
        broken.close()
def test_model_use_accepts_a_reply_cut_while_thinking_with_a_note(tmp_path, repo, capsys, monkeypatch):
    from kiste_code import model
    from kiste_code.cli import main
    from kiste_code.models import Health
    monkeypatch.delenv('KCODE_PROFILE', raising=False)
    path = tmp_path / 'k.toml'
    path.write_text('[kcode]\nsandbox = "none"\n[models.thinker]\nbase_url = "http://127.0.0.1:9/v1"\nmodel = "m"\n')
    monkeypatch.setattr('kiste_code.models.check_health', lambda *a, **k: Health(True, 'ok'))
    use = ['model', 'use', 'thinker', '--config', str(path), '--repo', str(repo), '--state-dir', str(tmp_path / 'state')]
    for finish, code, text in (('length', 0, 'tool calls were not checked'), ('stop', 1, 'contained no tool call')):
        monkeypatch.setattr(model.OpenAIChatModel, 'complete', lambda self, *a, **k: model.Reply(
            content='', reasoning='The user wants ...', finish_reason=finish))
        assert main(use) == code and text in capsys.readouterr().out
