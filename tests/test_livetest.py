"""Regressions from the first live test against a real Qwen.

Every test reproduces a finding of that report with the mock/fake model only (no real model).
"""
import json
import os
import socket
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

from kiste_code.agent import Agent
from kiste_code.browser import BrowserSession, browser_available
from kiste_code.cli import main
from kiste_code.config import Config
from kiste_code.model import OpenAIChatModel, ScriptedModel
from kiste_code.notepad import Notepad
from kiste_code.procs import ProcessManager, wait_until
from kiste_code.prompt import NOTES_TURN
from kiste_code.sandbox import Shell, Workspace
from kiste_code.storage import OutputStore
from kiste_code.tools import RunFacts, ToolContext, ToolError, build_registry, changed_files, detect_test_command

from conftest import PYTEST, call, git, last_user, step, TEST_MODEL
from fake_qwen import FakeQwen, xml_call

FIX = dict(path='calc.py', old_string='    return a - b', new_string='    return a + b')


def tool(ctx, name, **args):
    t, clean = build_registry(browser=name.startswith('browser_')).parse(name, json.dumps(args))
    return t.handler(ctx, clean)


def make_ctx(repo, tmp_path, shell=None, cfg=None):
    ws = shell.ws if shell else Workspace(repo)
    return ToolContext(ws, shell or Shell(ws, 'none'), OutputStore(tmp_path / 'run'), Notepad(tmp_path / 'n.json'),
                       RunFacts(), inline_chars=12000, cfg=cfg)


def fake_python(path: Path, with_pytest: bool) -> None:
    """An interpreter in a project environment (a marker file shows if kcode ever executed it)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f'#!/bin/sh\ntouch "$(dirname "$0")/EXECUTED"\nexec {sys.executable} -S "$@"\n')
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    if with_pytest:
        (path.parent.parent / 'lib' / 'python3.12' / 'site-packages' / 'pytest').mkdir(parents=True)


# ---- P1: the project's interpreter, a clear message when pytest is missing ------------------------
@pytest.mark.parametrize('env', ['.venv', 'venv', 'env'])
def test_test_command_uses_the_project_environment(repo, env):
    fake_python(repo / env / 'bin' / 'python', with_pytest=True)
    assert detect_test_command(repo) == f'{env}/bin/python -m pytest -q'


def test_test_command_finds_a_poetry_environment(repo, tmp_path, monkeypatch):
    import base64
    import hashlib
    (repo / 'pyproject.toml').write_text('[tool.poetry]\nname = "My Project"\n\n[tool.pytest.ini_options]\n')
    digest = base64.urlsafe_b64encode(hashlib.sha256(str(repo.resolve()).encode()).digest()).decode()[:8]
    envs = tmp_path / 'poetry-envs'
    fake_python(envs / f'my_project-{digest}-py3.12' / 'bin' / 'python', with_pytest=True)
    monkeypatch.setenv('POETRY_VIRTUALENVS_PATH', str(envs))
    assert detect_test_command(repo.resolve()) == f'{envs}/my_project-{digest}-py3.12/bin/python -m pytest -q'


def test_missing_pytest_in_venv_names_the_exact_install_command(repo, tmp_path):
    fake_python(repo / '.venv' / 'bin' / 'python', with_pytest=False)
    ctx = make_ctx(repo, tmp_path)
    with pytest.raises(ToolError) as err:
        tool(ctx, 'run_tests')
    text = str(err.value)
    assert '.venv/bin/python -m pip install pytest' in text and 'nothing run' in text and 'Shim' not in text
    assert not ctx.facts.tests  # nothing ran, no red run to "repair"
    assert not (repo / '.venv' / 'bin' / 'EXECUTED').exists()  # the env's python is never run outside the sandbox


def test_missing_pytest_everywhere_names_venv_alternatives(repo, tmp_path, monkeypatch):
    import kiste_code.tools as tools
    monkeypatch.setattr(tools, 'has_pytest', lambda python, repo: False)
    ctx = make_ctx(repo, tmp_path)
    with pytest.raises(ToolError) as err:
        tool(ctx, 'run_tests')
    text = str(err.value)
    assert 'python3 -m venv .venv' in text and 'uv venv .venv' in text
    model = ScriptedModel([step(call('finish', summary='x', result='keine_aenderung_noetig'))])
    Agent(Config(model=TEST_MODEL, sandbox='none', state_dir=str(tmp_path / 'state')), model, repo).run('Look')
    assert 'ATTENTION' in model.requests[0]['messages'][1]['content']  # said up front, before any step


def test_venv_and_caches_are_never_a_change(repo):
    for rel in ('.venv/lib/site.py', '.venv/pyvenv.cfg', 'node_modules/x/index.js', 'pkg/__pycache__/a.pyc',
                '.pytest_cache/v', 'odd-env/pyvenv.cfg', 'odd-env/lib/x.py', 'calc.egg-info/PKG-INFO', 'dist/calc.whl',
                'build/lib/calc.py'):
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text('x\n')
    (repo / 'new.py').write_text('x = 1\n')
    assert changed_files(Workspace(repo)) == ['new.py']


def test_a_versioned_build_directory_still_counts(repo):
    (repo / 'build').mkdir()
    (repo / 'build' / 'gen.py').write_text('a = 1\n')
    git(repo, 'add', '-A')
    git(repo, '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', 'commit', '-q', '-m', 'build')
    (repo / 'build' / 'gen.py').write_text('a = 2\n')
    (repo / 'build' / 'new.py').write_text('b = 1\n')
    assert changed_files(Workspace(repo)) == ['build/gen.py', 'build/new.py']


# ---- P2: commits of the task count as its change -------------------------------------------------
def test_commit_with_grant_is_a_change_for_the_final_check(repo, tmp_path):
    cfg = Config(model=TEST_MODEL, sandbox='none', state_dir=str(tmp_path / 'state'), test_command=PYTEST + ' -q', grants=['commit'])
    plan = [step(call('edit_file', **FIX)), step(call('run_tests')),
            step(call('shell', command='git -c user.name=t -c user.email=t@example.invalid commit -qam "add fixed"')),
            step(call('finish', summary='fixed and committed', result='geaendert', changed_files=['calc.py']))]
    result = Agent(cfg, ScriptedModel(plan), repo).run('Fix add and commit')
    assert result.findings_before == [] and result.correction_turns == 0, result.report
    assert result.status == 'abgeschlossen'
    assert 'Commits of this task (1)' in result.report and 'add fixed' in result.report


def test_commit_in_a_repo_without_first_commit_counts(tmp_path):
    repo = tmp_path / 'empty'
    repo.mkdir()
    git(repo, 'init', '-q', '-b', 'main')
    cfg = Config(model=TEST_MODEL, sandbox='none', state_dir=str(tmp_path / 'state'), test_command='echo "1 passed in 0.01s"', grants=['commit'])
    plan = [step(call('write_file', path='app.py', content='x = 1\n')), step(call('run_tests')),
            step(call('shell', command='git add -A && git -c user.name=t -c user.email=t@example.invalid commit -qm start')),
            step(call('finish', summary='created', result='geaendert', changed_files=['app.py']))]
    result = Agent(cfg, ScriptedModel(plan), repo).run('Create app.py and commit')
    assert result.findings_before == [] and result.status == 'abgeschlossen', result.report


# ---- P3: open points are open -----------------------------------------------------------------------
@pytest.mark.parametrize('finish', [dict(result='keine_aenderung_noetig', open_points=['commit needs permission']),
                                    dict(result='offen')])
def test_open_points_or_result_offen_give_status_and_exit_1(repo, tmp_path, monkeypatch, finish):
    import kiste_code.cli as cli
    monkeypatch.setattr(cli, 'OpenAIChatModel', lambda c: ScriptedModel([step(call('finish', summary='x', **finish))]))
    code = main(['run', 'Commit', '--repo', str(repo), '--state-dir', str(tmp_path / 'state'), '--sandbox', 'none',
                 '--quiet', '--non-interactive', '--test-command', 'true'])
    assert code == 1
    report = sorted((tmp_path / 'state').glob('*/report.md'))[-1].read_text()
    assert report.startswith('# Report – completed with open points')


# ---- P4: deleting below /tmp is free only for what this session created --------------------------
def test_delete_in_tmp_asks_for_paths_older_than_the_session(repo, tmp_path):
    old = Path(f'/tmp/kcode-victim-{os.getpid()}')
    old.mkdir(exist_ok=True)
    try:
        asked = []
        shell = Shell(Workspace(repo), 'none', approver=lambda c, r: asked.append(c) or False)
        shell.started += 10  # the directory is older than the session
        assert shell.check(f'rm -rf {old}') is not None and asked
        assert shell.check(f'rm -rf /tmp/kcode-victim-{os.getpid()}*') is not None  # a glob reaching it, too
        link = Path(f'/tmp/kcode-link-{os.getpid()}')
        link.symlink_to(old)  # new link (session-made) to the old directory: rm -rf link/ empties it
        try:
            assert shell.check(f'rm -rf {link}/') is not None
        finally:
            link.unlink()
        assert old.exists()
    finally:
        old.rmdir()


def test_delete_in_tmp_is_free_for_paths_the_session_created(repo):
    asked = []
    shell = Shell(Workspace(repo), 'none', approver=lambda c, r: asked.append(c) or False)
    out = shell.run('d=$(mktemp -d /tmp/kcode-own-XXXX); echo $d').output.strip().splitlines()[-1]
    assert shell.check(f'rm -rf {out}') is None
    assert shell.check(f'rm -rf /tmp/kcode-does-not-exist-{os.getpid()}') is None
    assert shell.check('rm -rf /tmp') is not None
    shell.run(f'rm -rf {out}')
    assert not Path(out).exists() and asked == ['rm -rf /tmp']


# ---- P5: --no-network: one local network for shell, processes, web_fetch and browser -------------
def _localnet_shell(repo, mode='auto'):
    shell = Shell(Workspace(repo), mode, network=False)
    if shell.localnet is None:
        shell.close()
        pytest.skip('no shared network namespace possible (bwrap/nsenter/user namespaces)')
    return shell


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def test_no_network_localhost_works_across_commands_processes_and_web_fetch(repo, tmp_path):
    shell = _localnet_shell(repo)
    try:
        (repo / 'index.html').write_text('<html><head><title>Local</title></head><body><h1>Hello local</h1></body></html>')
        port = _free_port()
        mgr = ProcessManager(shell, tmp_path / 'run')
        proc = mgr.start(f'{sys.executable} -m http.server {port} --bind 127.0.0.1')
        assert wait_until(mgr, proc, f'port:{port}', 20) == f'Port {port} reachable'
        out = shell.run(f'{sys.executable} -c "import urllib.request as u; print(u.urlopen(\'http://127.0.0.1:{port}/\').status)"')
        assert out.exit_code == 0 and '200' in out.output, out.output
        ctx = make_ctx(repo, tmp_path, shell=shell, cfg=Config(model=TEST_MODEL, sandbox_network=False))
        page = tool(ctx, 'web_fetch', url=f'http://127.0.0.1:{port}/index.html')
        assert 'Hello local' in page
        with pytest.raises(ToolError):
            tool(ctx, 'web_fetch', url='https://example.com/')
        # Nothing outside: no route out of the namespace.
        outside = shell.run(f'{sys.executable} -c "import socket; s=socket.socket(); s.settimeout(3); s.connect((\'1.1.1.1\', 53))"')
        assert outside.exit_code != 0
        mgr.stop_all()
    finally:
        shell.close()


@pytest.mark.skipif(not browser_available(Config(model=TEST_MODEL))[0], reason='Browser not available')
def test_no_network_browser_reaches_the_dev_server(repo, tmp_path):
    shell = _localnet_shell(repo)
    cfg = Config(model=TEST_MODEL, sandbox_network=False)
    browser = BrowserSession(cfg, tmp_path / 'run', repo, shell.localnet)
    (tmp_path / 'run').mkdir(exist_ok=True)
    try:
        (repo / 'index.html').write_text('<html><head><title>Local</title></head><body><h1>Hello local</h1></body></html>')
        port = _free_port()
        mgr = ProcessManager(shell, tmp_path / 'run')
        proc = mgr.start(f'{sys.executable} -m http.server {port} --bind 127.0.0.1')
        assert wait_until(mgr, proc, f'port:{port}', 20).startswith('Port')
        ctx = make_ctx(repo, tmp_path, shell=shell, cfg=cfg)
        ctx.browser = browser
        page = tool(ctx, 'browser_open', url=f'http://127.0.0.1:{port}/index.html')
        assert 'Hello local' in page and 'ERR_CONNECTION_REFUSED' not in page
        mgr.stop_all()
    finally:
        browser.close()
        shell.close()


# ---- further findings ---------------------------------------------------------------------------
def test_followup_baseline_is_reset_per_task(repo, cfg):
    """Uncommitted work of an earlier task is no change of the next one (resume/chat)."""
    first = Agent(cfg, ScriptedModel([step(call('edit_file', **FIX)), step(call('run_tests'), call('git_diff')),
                                      step(call('finish', summary='x', result='geaendert'))]), repo)
    assert first.run('Fix add').status == 'abgeschlossen'
    again = Agent.resume(cfg, ScriptedModel([step(call('read_file', path='calc.py')),
                                             step(call('finish', summary='only explained', result='keine_aenderung_noetig'))]),
                         first.run_dir)
    result = again.run('Explain calc.py')
    assert result.findings_before == [] and result.status == 'abgeschlossen', result.report


def test_reasoning_field_follows_the_server(repo, tmp_path):
    plan = ['<think>Read first.</think>\n' + xml_call('read_file', path='calc.py'),
            xml_call('finish', summary='read', result='keine_aenderung_noetig')]
    server = FakeQwen(lambda body, i: plan[min(i, 1)], reasoning_key='reasoning')
    try:
        cfg = Config(model=TEST_MODEL, sandbox='none', state_dir=str(tmp_path / 'state'), base_url=server.url, test_command='true')
        assert cfg.reasoning_field == 'auto'
        Agent(cfg, OpenAIChatModel(cfg, retries=0), repo).run('Read')
    finally:
        server.close()
    replayed = next(m for m in server.requests[1]['messages'] if m['role'] == 'assistant')
    assert replayed.get('reasoning') == 'Read first.' and 'reasoning_content' not in replayed


def test_k2_accepts_a_test_run_after_the_last_change(repo, cfg):
    plan = [step(call('edit_file', **FIX)), step(call('run_tests')),
            step(call('finish', summary='x', result='geaendert', changed_files=['calc.py']))]
    result = Agent(cfg, ScriptedModel(plan), repo).run('Fix add')
    assert result.findings_before == [] and result.correction_turns == 0, result.report


def test_k2_accepts_diagnostics_after_the_last_change(repo, cfg):
    plan = [step(call('write_file', path='README.md', content='# Calculator\n')), step(call('diagnostics')),
            step(call('run_tests')), step(call('finish', summary='x', result='geaendert'))]
    result = Agent(cfg, ScriptedModel(plan), repo).run('Docs')
    assert not [f for f in result.findings_before if f.code == 'K2'], result.report


def test_system_prompt_is_byte_stable_and_states_no_permission_rules(repo, cfg):
    prompts = []
    for _ in range(2):
        model = ScriptedModel([step(call('finish', summary='x', result='keine_aenderung_noetig'))])
        Agent(cfg, model, repo).run('Look')
        prompts.append(model.requests[0]['messages'][0]['content'])
    assert prompts[0] == prompts[1]  # byte-stable across runs
    # Rights are kcode's (Shell.check, the gate): commit/push is said once, in the shell description (0.4.2).
    assert 'AGENTS.md' not in prompts[0] and 'git_diff ansehen' not in prompts[0]
    assert 'commit/push' not in prompts[0] and 'stash' not in prompts[0]
    shell = next(t for t in build_registry(cfg).schemas() if t['function']['name'] == 'shell')
    assert 'commit/push' in shell['function']['description']


# ---- undo keeps human edits ---------------------------------------------------------------------
def test_undo_takes_back_only_the_runs_own_hunks(repo, cfg):
    """X1: a human adds a line to the same file during the run (before and after the model's edit)."""
    calc = repo / 'calc.py'

    def script(messages, tools, i):
        if i == 0:
            calc.write_text('# Human before\n' + calc.read_text())  # human edit before the model's edit
            return step(call('edit_file', **FIX))
        if i == 1:
            calc.write_text(calc.read_text() + '# Human after\n')  # and one after it
            (repo / 'human.txt').write_text('only from the human\n')
            return step(call('write_file', path='new.py', content='x = 1\n'), call('run_tests'), call('git_diff'))
        return step(call('finish', summary='x', result='geaendert'))
    agent = Agent(cfg, ScriptedModel(script), repo)
    agent.ask('Fix add')
    label, done = agent.undo()
    text = calc.read_text()
    assert 'return a - b' in text and '# Human before' in text and '# Human after' in text, (done, text)
    assert not (repo / 'new.py').exists() and (repo / 'human.txt').exists()
    agent.close()


def test_undo_keeps_an_overlapping_human_change_and_asks_separately(repo, tmp_path, monkeypatch):
    import kiste_code.cli as cli
    calc = repo / 'calc.py'

    def script(messages, tools, i):
        if i == 0:
            return step(call('edit_file', **FIX))
        if i == 1:
            calc.write_text(calc.read_text().replace('return a + b', 'return a + b  # human check'))
        return step(call('finish', summary='x', result='geaendert'))
    monkeypatch.setattr(cli, 'OpenAIChatModel', lambda c: ScriptedModel(script))
    state = str(tmp_path / 'state')
    main(['run', 'Fix add', '--repo', str(repo), '--state-dir', state, '--sandbox', 'none', '--quiet',
          '--non-interactive', '--test-command', 'true'])
    args = cli._parser().parse_args(['undo', 'last', '--repo', str(repo), '--state-dir', state, '--yes'])
    assert cli.undo_run(args, confirm_conflicts=lambda path, text: pytest.fail('--yes must not ask')) == 0
    assert '# human check' in calc.read_text()  # kept: --yes alone never drops a human change


# ---- compaction under real pressure, end to end over HTTP ------------------------------------------
def test_compaction_under_heavy_context_pressure_end_to_end(repo, tmp_path):
    """The live test never reached a compaction (offloading sufficed). Here every step adds ~13k
    tokens of reasoning that offloading cannot remove: the default 150k configuration has to
    compact (more than once), the notepad carries the progress across, the task completes."""
    names = [f'W{n}' for n in range(1, 16)]
    (repo / 'calc.py').write_text((repo / 'calc.py').read_text().replace('a - b', 'a + b'))
    (repo / 'werte.py').write_text(''.join(f'{w} = 0\n' for w in names))
    (repo / 'tests' / 'test_werte.py').write_text(
        'import werte\n\n\ndef test_werte():\n' + ''.join(f'    assert werte.{w} == {n * 10}\n'
                                                       for n, w in enumerate(names, 1)))
    git(repo, 'add', '-A')
    git(repo, '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', 'commit', '-q', '-m', 'werte')
    thinking = 'I check the plan step by step and stick to the notepad. ' * 730  # ~41k chars

    def progress(body) -> list[str]:
        """What the "model" knows it has done: only from the visible context (its notes_write calls,
        or the notepad in the compaction boundary) – never from reading the file."""
        done = []
        for msg in body['messages']:
            texts = [msg['content']] if msg['role'] == 'user' and isinstance(msg['content'], str) else []
            for c in msg.get('tool_calls') or []:
                if c['function']['name'] == 'notes_write':
                    texts.append(c['function']['arguments'])
            for text in texts:
                if 'done:' in text:
                    done = text.split('done:', 1)[1].split('|', 1)[0].strip(' "\\n').split(',')
        return [d for d in done if d]

    def notes(done):
        return xml_call('notes_write', state={'ziel': 'set W1..W15 to n*10',
                                              'aufgaben': 'done:' + ','.join(done) + '|'})

    def script(body, i):
        user = [m for m in body['messages'] if m['role'] == 'user'][-1]['content']
        done = progress(body)
        if user.startswith('[Context boundary]'):
            return f'<think>Save state.</think>\n{notes(done)}'
        todo = [w for w in names if w not in done]
        if todo:
            w = todo[0]
            n = names.index(w) + 1
            return (f'<think>{thinking}</think>\n'
                    + xml_call('edit_file', path='werte.py', old_string=f'{w} = 0\n', new_string=f'{w} = {n * 10}\n')
                    + notes(done + [w]))
        tools_seen = [m['content'] for m in body['messages'] if m['role'] == 'tool']
        if not any(t.startswith('Tests green') for t in tools_seen[-3:]):
            return '<think>All set, now test.</think>\n' + xml_call('run_tests') + xml_call('git_diff')
        return xml_call('finish', summary='15 values set, tests green', result='geaendert', changed_files=['werte.py'])

    server = FakeQwen(script, window=150000, chars_per_token=3.0)
    try:
        cfg = Config(model=TEST_MODEL, sandbox='none', state_dir=str(tmp_path / 'state'), base_url=server.url,
                     test_command=f'{sys.executable} -m pytest -q -p no:cacheprovider')
        agent = Agent(cfg, OpenAIChatModel(cfg, retries=0), repo)
        result = agent.run('Set W1 to W15 in werte.py to n*10 (W3 = 30 etc.)')
    finally:
        server.close()
    assert not server.errors, server.errors[:2]  # every request fit the window
    assert result.compactions >= 2, result.report
    assert result.status == 'abgeschlossen', result.report
    text = (repo / 'werte.py').read_text()
    assert all(f'{w} = {n * 10}\n' in text for n, w in enumerate(names, 1))
    errors = [m['content'] for r in server.requests for m in r['messages'] if m['role'] == 'tool'
              and m['content'].startswith('Error')]
    assert not errors, errors[:2]  # no edit repeated or lost across the compactions
    boundaries = [m['content'] for r in server.requests for m in r['messages']
                  if m['role'] == 'user' and m['content'].startswith('[Context compacted')]
    assert boundaries and all('done:W1,' in b for b in boundaries)  # the notepad crossed verbatim
