"""What a new user meets first: a wrong address, a server that is not there, a typing error in the configuration or
the command line. Every message must say what to do, and nothing may sit through minutes of retries."""
import json
import os
import signal
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from kiste_code import cli, models as mp
from kiste_code.cli import main
from kiste_code.config import Config, endpoint_problem, global_config_path, load_config
from kiste_code.model import ScriptedModel

from conftest import TEST_BASE_URL, TEST_MODEL, call, step
from fake_qwen import FakeQwen, Raw, xml_call

DEAD = 'http://127.0.0.1:9/v1'  # nothing listens there
FIX = dict(path='calc.py', old_string='    return a - b', new_string='    return a + b')
DONE = dict(summary='done', result='no_change_needed')


@pytest.fixture
def web():
    """web(answer): a server whose GET answers with (status, body) = answer(path)."""
    servers = []

    def make(answer):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                status, body = answer(self.path)
                self.send_response(status)
                self.end_headers()
                self.wfile.write(body.encode())

            def log_message(self, *args):
                pass
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return f'http://127.0.0.1:{server.server_port}'
    yield make
    for server in servers:
        server.shutdown()
        server.server_close()


def health(url, model='m', **config):
    prof, others = mp.active(Config(base_url=url, model=model, **config))
    return prof, mp.check_health(prof, others)


def models_json(*ids):
    return json.dumps({'data': [{'id': i} for i in ids]})


# ---- the address -------------------------------------------------------------------------------------------
@pytest.mark.parametrize('url, right', [('127.0.0.1:8000/v1', '"http://127.0.0.1:8000/v1"'),
                                        ('localhost', '"http://localhost"'),
                                        ('http://127.0.0.1:8000/v1/chat/completions', '"http://127.0.0.1:8000/v1"')])
def test_a_wrong_address_is_named_with_the_right_one(url, right):
    problem = endpoint_problem(Config(base_url=url, model='m'))
    assert problem.endswith(right)
    assert endpoint_problem(Config(base_url=right.strip('"'), model='m')) == ''  # the advice itself is accepted


def test_a_missing_v1_is_found_and_named(web):
    url = web(lambda path: (200, models_json('m')) if path == '/v1/models' else (404, 'not found'))
    prof, found = health(url)
    assert found.down and f'set base_url = "{url}/v1"' in found.hint
    assert health(url + '/v1')[1].usable  # the advice works


@pytest.mark.parametrize('answer, said', [((404, 'x'), 'HTTP 404'), ((200, '<html>hello</html>'), 'not with a model list')])
def test_something_else_at_the_address(web, answer, said):
    prof, found = health(web(lambda path: answer) + '/v1')
    assert said in found.summary and 'check base_url' in found.hint and not found.usable
    assert not mp.blocks_task(prof, found)  # a server without a model list may still work


def test_a_loading_server_is_not_ready(web):
    prof, found = health(web(lambda path: (503, 'loading')) + '/v1')
    assert not found.usable and 'still loading' in found.summary and not mp.blocks_task(prof, found)


def test_a_missing_key_names_the_variable(web, monkeypatch):
    monkeypatch.delenv('MY_KEY', raising=False)
    url = web(lambda path: (401, 'no')) + '/v1'
    cfg = Config(models={'p': dict(base_url=url, model='m', api_key_env='MY_KEY')})
    mp.apply_profile(cfg, 'p')
    cfg.api_key = mp.expand_secret(cfg.api_key)
    prof, others = mp.active(cfg)
    found = mp.check_health(prof, others)
    assert mp.blocks_task(prof, found) and 'set MY_KEY in the environment' in found.hint


def test_a_model_id_the_server_does_not_list_is_a_warning_with_the_served_one(web):
    """llama.cpp serves every name and lists its file: no reason to refuse the task."""
    prof, found = health(web(lambda path: (200, models_json('served-id'))) + '/v1')
    assert 'set model = "served-id"' in found.hint and not mp.blocks_task(prof, found)
    match = dict(models={'p': dict(base_url='http://x/v1', model='m', checkpoint_match='*m*')}, profile='p')
    prof, found = health(web(lambda path: (200, models_json('served-id'))) + '/v1', **match)
    assert mp.blocks_task(prof, found)  # a profile that names its checkpoint is never sent to another one


# ---- a run ---------------------------------------------------------------------------------------------------
def test_a_run_without_a_server_ends_at_once_and_says_what_to_do(repo, tmp_path, capsys):
    begin = time.monotonic()
    code = main(['run', 'x', '--repo', str(repo), '--state-dir', str(tmp_path / 'state'), '--base-url', DEAD])
    err = capsys.readouterr().err
    assert code == 2 and time.monotonic() - begin < 10
    assert 'Connection refused' in err and f'start the server at {DEAD}' in err
    assert not (tmp_path / 'state').exists()  # no empty session


def test_the_served_window_counts_in_a_headless_run_too(repo, tmp_path, capsys):
    server = FakeQwen(lambda body, i: Raw(xml_call('finish', **DONE)), window=60000,
                      models=[{'id': TEST_MODEL, 'max_model_len': 60000}])
    try:
        code = main(['run', 'x', '--repo', str(repo), '--state-dir', str(tmp_path / 'state'), '--sandbox', 'none',
                     '--quiet', '--base-url', server.url])
    finally:
        server.close()
    out, err = capsys.readouterr()
    assert code == 0 and 'serves 60000 tokens' in err and 'serves 60000 tokens' in out  # terminal and report
    assert server.requests[0]['max_tokens'] == 2 * 60000 // 7  # doubled while the window is free


@pytest.mark.parametrize('task, said', [('@missing.md', 'task file missing.md not readable: No such file'),
                                        ('  ', 'the task is empty'),
                                        ('/reviw', 'did you mean /review?')])
def test_a_slip_in_the_task_is_an_error_not_a_run(repo, tmp_path, capsys, task, said):
    assert main(['run', task, '--repo', str(repo), '--state-dir', str(tmp_path / 'state')]) == 2
    assert said in capsys.readouterr().err and not (tmp_path / 'state').exists()


@pytest.mark.parametrize('task', ['/etc/hosts is wrong', '/tmp exists', ' /reviw'])
def test_a_path_or_a_blank_in_front_is_text(task):
    assert cli._task_and_grants(task) == (task, None)


def test_a_config_error_names_the_file_and_the_likely_key(tmp_path):
    broken, typo = tmp_path / 'broken.toml', tmp_path / 'typo.toml'
    broken.write_text('[kcode\n')
    typo.write_text('[kcode]\ncontext_windw = 5\n')
    with pytest.raises(ValueError, match='broken.toml: '):
        load_config(str(broken))
    with pytest.raises(ValueError, match="'context_windw' – did you mean 'context_window'"):
        load_config(str(typo))
    typo.write_text('[models.a]\nbase_url = "http://x/v1"\nmodel = "m"\ncontextwindow = 5\n')
    with pytest.raises(ValueError, match='did you mean context_window'):
        load_config(str(typo))


def test_model_list_without_any_endpoint_says_how_to_set_one(capsys):
    global_config_path().unlink()
    assert main(['model']) == 0
    out = capsys.readouterr()
    assert 'standard' not in out.out and str(global_config_path()) in out.err and '--base-url' in out.err


def test_every_option_of_the_help_is_explained():
    import argparse

    def parsers(p):
        yield p
        for action in p._actions:
            if isinstance(action, argparse._SubParsersAction):
                for child in action.choices.values():
                    yield from parsers(child)
    bare = [f'{p.prog} {"/".join(a.option_strings) or a.dest}' for p in parsers(cli._parser())
            for a in p._actions if not a.help and not isinstance(a, argparse._SubParsersAction)]
    assert bare == []


# ---- the last run ----------------------------------------------------------------------------------------------
def run_fix(repo, state, monkeypatch, plan=None):
    plan = plan or [step(call('edit_file', **FIX)), step(call('finish', summary='add fixed', result='changed'))]
    monkeypatch.setattr(cli, 'OpenAIChatModel', lambda c: ScriptedModel(list(plan)))
    main(['run', 'Fix add', '--repo', str(repo), '--state-dir', state, '--sandbox', 'none', '--quiet', '--non-interactive'])
    return max(Path(state).glob('*'), key=lambda p: p.stat().st_mtime)


def test_last_means_the_project_of_the_current_folder(repo, tmp_path, monkeypatch, capsys):
    state = str(tmp_path / 'state')
    other = tmp_path / 'other'
    subprocess.run(['cp', '-r', str(repo), str(other)], check=True)
    mine = run_fix(repo, state, monkeypatch)
    newest = run_fix(other, state, monkeypatch)
    cfg = Config(state_dir=state)
    monkeypatch.chdir(repo / 'tests')  # a subfolder counts as the project
    assert cli._find_run(cfg, 'last') == mine
    monkeypatch.chdir(tmp_path)  # no project here: the newest of all
    assert cli._find_run(cfg, 'last') == newest
    (tmp_path / 'last').mkdir()  # a folder of the current directory is no run: a path has a "/"
    (tmp_path / 'last' / 'session.json').write_text('{}')
    assert cli._find_run(cfg, 'last') == newest
    (tmp_path / 'last').rename(tmp_path / mine.name)
    assert cli._find_run(cfg, mine.name) == mine and cli._find_run(cfg, f'./{mine.name}') == Path(mine.name)
    capsys.readouterr()
    assert main(['undo', '--state-dir', state]) == 2
    assert f'kcode undo {newest.name}' in capsys.readouterr().err
    assert main(['undo', newest.name, '--yes', '--state-dir', state]) == 0  # the command named in the message
    assert 'a - b' in (other / 'calc.py').read_text() and 'a + b' in (repo / 'calc.py').read_text()


def test_undo_after_a_question_takes_back_the_change_before_it(repo, tmp_path, monkeypatch, capsys):
    state = str(tmp_path / 'state')
    run = run_fix(repo, state, monkeypatch)
    monkeypatch.setattr(cli, 'OpenAIChatModel', lambda c: ScriptedModel([step(call('finish', **DONE))]))
    assert main(['resume', run.name, 'Why was it wrong?', '--state-dir', state, '--sandbox', 'none', '--quiet']) == 0
    assert main(['undo', run.name, '--yes', '--state-dir', state]) == 0
    assert 'a - b' in (repo / 'calc.py').read_text()
    assert main(['undo', run.name, '--yes', '--state-dir', state]) == 1  # nothing left


def test_undo_without_a_terminal_says_how(repo, tmp_path, monkeypatch, capsys):
    state = str(tmp_path / 'state')
    run_fix(repo, state, monkeypatch)
    assert main(['undo', '--repo', str(repo), '--state-dir', state]) == 1
    assert 'Nothing changed.' in (err := capsys.readouterr().err) and 'kcode undo --yes' in err
    assert 'a + b' in (repo / 'calc.py').read_text()


def test_chat_shows_the_short_report_without_empty_sections(repo, cfg):
    import io
    from kiste_code.agent import Agent
    agent = Agent(cfg, ScriptedModel([step(call('edit_file', **FIX)), step(call('run_tests')),
                                      step(call('finish', summary='add fixed', result='changed')),
                                      step(content='add adds now.')]), repo)
    out, lines = io.StringIO(), iter(['Fix add', 'What did you do?', '/dif', '/exit'])
    cli.chat_loop(agent, None, out=out, reader=lambda: next(lines))
    first, second = out.getvalue().split('── Report: completed')[1:]
    assert 'add fixed' in first and 'calc.py | 2 +-' in first
    assert 'add adds now.' in second and 'Files' not in second and 'finish call' not in second
    assert 'none' not in second and 'did you mean /diff?' in second


# ---- the end ---------------------------------------------------------------------------------------------------
@pytest.mark.parametrize('signum', [signal.SIGTERM, signal.SIGHUP])
def test_a_killed_run_leaves_no_background_process(repo, tmp_path, signum):
    """kill or a closed terminal window: what the run started ends with it (here without the sandbox's own guard)."""
    pidfile = tmp_path / 'pid'

    def model(body, i):
        if i == 0:
            return Raw(xml_call('proc_start', command=f'echo $$ > {pidfile}; exec sleep 300'))
        time.sleep(30)
        return Raw('late')
    server = FakeQwen(model)
    proc = subprocess.Popen([sys.executable, '-m', 'kiste_code', 'run', 'Start it', '--repo', str(repo), '--sandbox', 'none',
                             '--state-dir', str(tmp_path / 'state'), '--base-url', server.url, '--model', 'm', '--quiet'],
                            stdin=subprocess.DEVNULL, cwd=Path(cli.__file__).parents[1])
    try:
        end = time.time() + 30
        while not (pidfile.exists() and pidfile.read_text().strip() and len(server.requests) > 1):
            assert time.time() < end and proc.poll() is None
            time.sleep(0.1)
        child = int(pidfile.read_text())
        os.kill(child, 0)
        proc.send_signal(signum)
        assert proc.wait(30) == 128 + signum
        with pytest.raises(ProcessLookupError):
            os.kill(child, 0)
    finally:
        proc.kill()
        server.close()
