"""Regressions from the sixth live test.

Mock/fake model only: an HTTP 500 from the model server, a start command that fails or comes
up, and the shell tool's hint towards the structured file tools.
"""
import os
import signal
import time

import pytest

from conftest import TEST_MODEL
from kiste_code import models as mp
from kiste_code.config import Config
from kiste_code.model import ModelError, OpenAIChatModel
from kiste_code.prompt import system_prompt
from kiste_code.tools import build_registry

from test_model import FakeServer

OOM = {'error': {'message': 'EngineCore encountered an issue. torch.OutOfMemoryError: CUDA out of memory'}}


def _model(cfg, retries=2):
    model = OpenAIChatModel(cfg, retries=retries)
    waits = []
    model._back_off = waits.append  # the back-off is kept, the test does not sleep through it
    return model, waits


def _fail_500(cfg_kwargs, tmp_path, retries=2):
    server = FakeServer(lambda body, i: (500, OOM))
    try:
        cfg = Config(base_url=server.url, model=TEST_MODEL, state_dir=str(tmp_path / 'state'), **cfg_kwargs)
        model, waits = _model(cfg, retries)
        with pytest.raises(ModelError) as err:
            model.complete([{'role': 'user', 'content': 'x'}], [])
        return str(err.value), waits, len(server.requests)
    finally:
        server.close()


def test_http_500_says_check_the_vllm_log_and_keeps_the_retry(tmp_path):
    text, waits, requests = _fail_500({}, tmp_path)
    assert 'Model server error 500 – check the vLLM log (e.g. CUDA out of memory)' in text
    assert 'EngineCore encountered an issue' in text  # the server's own words stay
    assert requests == 3 and waits == [2.0, 4.0]       # retry/back-off unchanged


def test_http_500_names_the_profiles_log_path(tmp_path):
    prof = {'base_url': 'http://unused/v1', 'model': 'qwen', 'log': '~/models/logs/vllm.log', 'service': 'vllm-serving'}
    text, _, _ = _fail_500({'models': {'qwen': prof}, 'profile': 'qwen'}, tmp_path, retries=0)
    assert 'Log: ~/models/logs/vllm.log' in text


def test_http_500_names_the_start_log_of_a_profile_with_a_start_command(tmp_path):
    prof = {'base_url': 'http://unused/v1', 'model': 'moe', 'start': './start.sh'}
    log_dir = tmp_path / 'services'
    log_dir.mkdir()
    (log_dir / 'service-20261126-120000.log').write_text('old\n')
    (log_dir / 'service-20261126-130000.log').write_text('new\n')
    text, _, _ = _fail_500({'models': {'moe': prof}, 'profile': 'moe'}, tmp_path, retries=0)
    assert f'last kcode start log: {log_dir / "service-20261126-130000.log"}' in text


def test_http_500_of_a_service_profile_points_to_its_journal(tmp_path):
    prof = {'base_url': 'http://unused/v1', 'model': 'qwen', 'service': 'vllm-serving'}
    text, _, _ = _fail_500({'models': {'qwen': prof}, 'profile': 'qwen'}, tmp_path, retries=0)
    assert 'journalctl' in text and 'vllm-serving' in text


def test_log_key_is_a_valid_profile_key():
    mp.check_profiles({'q': {'base_url': 'http://x/v1', 'model': 'q', 'log': '/var/log/vllm.log',
                             'start_timeout_s': 300}}, 'test')
    with pytest.raises(ValueError):
        mp.check_profiles({'q': {'base_url': 'http://x/v1', 'model': 'q', 'start_timeout_s': 'long'}}, 'test')
    prof = mp.profiles({'q': {'base_url': 'http://x/v1', 'model': 'q', 'log': '/l', 'start_timeout_s': 300}},
                       Config(model=TEST_MODEL))[0]
    assert prof.log == '/l' and prof.start_timeout_s == 300


# ---- start command: exit status, log tail, health until ready ------------------------------
def _health(ready):
    def check():
        if ready():
            return mp.Health(reachable=True, level='ok', summary='reachable', model_present=True)
        return mp.Health(reachable=False, summary='unreachable (refused)')
    return check


def test_failing_start_reports_exit_status_and_the_last_log_lines(tmp_path):
    command = ('for i in $(seq 1 40); do echo line$i; done; '
               "echo \"error: unknown model architecture: 'newarch2'\" >&2; exit 3")
    log, proc = mp.spawn_service_command(command, tmp_path / 'services')
    ok, text = mp.follow_start(proc, log, _health(lambda: False), timeout_s=30, interval_s=0.05)
    assert not ok and text.startswith('start failed')
    assert 'exit 3' in text and "unknown model architecture: 'newarch2'" in text and str(log) in text
    assert 'line40' in text and 'line20' not in text  # only the last ~20 lines


def test_start_that_comes_up_is_reported_ready(tmp_path):
    calls = []
    log, proc = mp.spawn_service_command('echo vllm starting', tmp_path / 'services')
    ok, text = mp.follow_start(proc, log, _health(lambda: calls.append(1) or len(calls) >= 3),
                               timeout_s=30, interval_s=0.05)
    assert ok and 'ready' in text and 'exit 0' in text and 'vllm starting' in text


def test_start_that_never_gets_ready_times_out_honestly(tmp_path):
    log, proc = mp.spawn_service_command('echo waiting; sleep 30', tmp_path / 'services')
    try:
        ok, text = mp.follow_start(proc, log, _health(lambda: False), timeout_s=0.5, interval_s=0.05)
        assert not ok and text.startswith('start failed') and 'not ready' in text
        assert 'still running' in text and 'waiting' in text
    finally:
        os.killpg(proc.pid, signal.SIGTERM)
        proc.wait(5)


def test_follow_start_can_be_stopped(tmp_path):
    import threading
    log, proc = mp.spawn_service_command('sleep 30', tmp_path / 'services')
    stop = threading.Event()
    threading.Timer(0.2, stop.set).start()
    try:
        started = time.time()
        ok, text = mp.follow_start(proc, log, _health(lambda: False), timeout_s=30, interval_s=0.05, stop=stop)
        assert not ok and time.time() - started < 5
    finally:
        os.killpg(proc.pid, signal.SIGTERM)
        proc.wait(5)


# ---- shell tool points to the structured file tools (Hermes style), prompt byte-stable ------
def test_shell_description_points_to_read_file_and_edit_file(cfg):
    shell = build_registry(cfg).tools['shell']
    # 0.4.4: a recommendation, no ban – the shell stays right for bytes, line lengths and bulk operations
    assert 'read_file/edit_file are usually' in shell.description and 'bulk operations' in shell.description
    assert 'not cat/sed' not in shell.description


def test_shell_hint_stays_out_of_the_system_prompt(cfg, repo):
    assert 'read_file/edit_file' not in system_prompt(str(repo))  # the hint lives in the tool, not the prompt


def test_http_500_of_a_remote_provider_does_not_blame_vllm():
    from kiste_code.model import _local
    assert _local('http://127.0.0.1:18020/v1') and _local('http://gpu-box:18020/v1') and _local('http://10.0.0.5:8000/v1')
    assert not _local('https://api.example.com/v1') and not _local('https://8.8.8.8/v1')


def test_service_journal_wins_over_a_kch_start_log(tmp_path):
    cfg = Config(model=TEST_MODEL, state_dir=str(tmp_path / 'state'), profile='q',
                 models={'q': {'base_url': 'http://x/v1', 'model': 'q', 'service': 'vllm-serving', 'switch': './sw.sh'}})
    (tmp_path / 'services').mkdir()
    (tmp_path / 'services' / 'service-1.log').write_text('systemctl restart\n')
    assert 'journalctl' in mp.server_error_hint(cfg)


def test_result_dialog_keeps_the_error_line_of_a_long_log_tail():
    from kiste_code.tui.panels import choice_panel
    body = ['Start failed: command ended with exit 1', 'Log: /x/service.log', '--- last lines ---',
            *[f'line{i}' for i in range(19)], "error: unknown model architecture: 'newarch2'"]
    text = ''.join(t for _s, t in choice_panel('moe: start failed', body, ['Close'], 0, 'h',
                                               {'keep_tail': True}, 100, 22))
    assert 'start failed' in text and "unknown model architecture: 'newarch2'" in text and ' more lines' in text


def test_http_500_of_a_dying_server_keeps_the_hint_after_refused_retries(tmp_path):
    # live retest: the real OOM answered 500 once, then the port was gone
    server = FakeServer(lambda body, i: (500, OOM))
    cfg = Config(model=TEST_MODEL, base_url=server.url, state_dir=str(tmp_path / 'state'),
                 models={'qwen': {'base_url': server.url, 'model': 'qwen', 'log': '/var/log/vllm.log'}}, profile='qwen')
    model, _ = _model(cfg, retries=2)
    def die(_delay):  # the server goes away after its 500: the port refuses from now on
        if server.httpd.socket.fileno() != -1:
            server.close()
            server.httpd.server_close()
    model._back_off = die
    with pytest.raises(ModelError) as err:
        model.complete([{'role': 'user', 'content': 'x'}], [])
    text = str(err.value)
    assert 'Model server error 500 – check the vLLM log' in text and 'Log: /var/log/vllm.log' in text
    assert 'Unreachable afterwards' in text
