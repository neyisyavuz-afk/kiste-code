"""The TUI driven headless: prompt_toolkit pipe input + DummyOutput (the "pilot"), fake models only.

Covers start in a repository and outside one, header/status, multiline input, history, slash
completion, tool blocks with diff highlighting, approvals as non-blocking dialogs, Ctrl+C on a
running command and on a streaming model step, collapsible reasoning, model switch -> new
session, unreachable profiles and secret masking. Plus a PTY smoke of the real ``kcode`` entry."""
import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

pytest.importorskip('prompt_toolkit')

from prompt_toolkit.input import create_pipe_input  # noqa: E402
from prompt_toolkit.output import DummyOutput  # noqa: E402

from kiste_code import models as mp  # noqa: E402
from kiste_code.cli import _parser  # noqa: E402
from kiste_code.model import Reply, ScriptedModel  # noqa: E402
from kiste_code.tui.app import KchTUI, prepare  # noqa: E402
from kiste_code.tui.transcript import render  # noqa: E402

from conftest import PYTEST, call, step  # noqa: E402
from fake_qwen import FakeQwen, Raw, xml_call  # noqa: E402

ENTER, CTRL_J, CTRL_C, CTRL_O, UP, ESC = '\r', '\n', '\x03', '\x0f', '\x1b[A', '\x1b'

CONFIG = '''
[kcode]
default_model = "qwen38-uncensored"
sandbox = "none"
test_command = {test_command}
{extra}

[models.qwen38-uncensored]
label = "Qwen 3.8 27B Uncensored (Long)"
base_url = "{url}"
model = "qwen3.8-27b-uncensored"
context_window = 150000
api_key = "${{KCODE_TUI_KEY}}"

[models.qwen38-stock]
label = "Qwen 3.8 27B Stock (Long)"
base_url = "{url}"
model = "qwen3.8-27b"
context_window = 150000

[models.local-moe-mini]
base_url = "http://127.0.0.1:9/v1"
model = "local-moe-mini"
context_window = 200000
start = "echo moe"
'''
SECRET = 'sk-tui-geheim-0987654321'


def ok_health(profile, others=()):
    if profile.base_url.startswith('http://127.0.0.1:9/'):
        return mp.Health(reachable=False, summary='unreachable (refused)', hint=mp.start_hint(profile))
    return mp.Health(reachable=True, level='ok', summary='reachable', model_present=True,
                     max_model_len=profile.context_window)


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv('KCODE_TUI_KEY', SECRET)
    monkeypatch.delenv('KCODE_PROFILE', raising=False)
    monkeypatch.delenv('KCODE_MODEL', raising=False)
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path / 'xdg'))

    def make(repo, url='http://127.0.0.1:18020/v1', extra='', args=()):
        path = tmp_path / 'kcode.toml'
        path.write_text(CONFIG.format(url=url, extra=extra, test_command=json.dumps(PYTEST + ' -q')))
        return _parser().parse_args(['tui', '--repo', str(repo), '--config', str(path),
                                     '--state-dir', str(tmp_path / 'state'), *args])
    return make


def plain(fragments) -> str:
    return ''.join(text for _style, text, *_ in fragments)


def conversation(tui) -> str:
    return plain(render(tui.transcript.blocks, tui.show_details, 100))


def screen(tui) -> str:
    return '\n'.join([plain(tui._header_fragments()), conversation(tui), plain(tui._modal_fragments()),
                      plain(tui._status_fragments())])


class Pilot:
    def __init__(self, tui, inp):
        self.tui, self.inp = tui, inp

    async def keys(self, text: str, pause: float = 0.05):
        self.inp.send_text(text)
        await asyncio.sleep(pause)

    async def type(self, text: str):
        await self.keys(text + ENTER)

    async def until(self, cond, timeout: float = 20.0, what: str = ''):
        end = time.time() + timeout
        while time.time() < end:
            if cond():
                return
            await asyncio.sleep(0.05)
        raise AssertionError(f'Timeout: {what}\n{screen(self.tui)}')

    async def idle(self):
        await self.until(lambda: not self.tui.busy, what='TUI does not become free')


def drive(args, scenario, model_factory=None, health_fn=ok_health):
    async def main():
        with create_pipe_input() as inp:
            tui = KchTUI(args, model_factory=model_factory, health_fn=health_fn, input=inp, output=DummyOutput())
            prepare(tui, args)
            task = asyncio.ensure_future(tui.app.run_async())
            pilot = Pilot(tui, inp)
            try:
                await scenario(pilot)
            finally:
                tui.exiting = True
                if not task.done():
                    try:
                        tui.app.exit()
                    except Exception:
                        task.cancel()
                try:
                    await asyncio.wait_for(task, 10)
                except asyncio.CancelledError:
                    pass
                assert tui.shutdown(10), 'the running step did not end'
            return tui
    return asyncio.run(main())


def scripted(script):
    return lambda cfg, on_delta: ScriptedModel(script)


FIX = dict(path='calc.py', old_string='    return a - b', new_string='    return a + b')


def test_start_header_task_tool_blocks_and_diff(repo, setup):
    args = setup(repo)
    script = [step(call('read_file', path='calc.py'), reasoning='read first'), step(call('edit_file', **FIX)),
              step(call('run_tests')), step(call('finish', summary='add fixed'))]

    async def scenario(p):
        await p.until(lambda: p.tui.agent is not None and p.tui.branch, what='session')  # the branch is read right after
        head = screen(p.tui).splitlines()[0]
        assert ' repo ' in head and '⎇ main' in head and '◆ qwen38-uncensored' in head
        assert 'ctx ' in head and '/150k' in head and '⚠ without sandbox' in head
        assert 'Auto-edit' in screen(p.tui).splitlines()[-1]  # the mode is always in the status line
        await p.type('Fix the bug in calc.add')
        await p.until(lambda: p.tui.last_result is not None, what='report')
        await p.idle()
        text = screen(p.tui)
        assert '› Fix the bug' in text and '● read_file  calc.py' in text
        assert '● edit_file  calc.py  +1 −1' in text and '● run_tests' in text and 'green' in text
        assert '── Report: completed' in text and 'Tests  green' in text and '↑' in text
        styles = {style for style, _t, *_ in render(p.tui.transcript.blocks, p.tui.show_details, 100)}
        assert 'class:diff-add' in styles and 'class:diff-del' in styles
        assert '∴ Reasoning (' in text  # collapsed by default
        await p.keys(CTRL_O)
        assert '∴ Reasoning\n' in screen(p.tui) and 'read first' in screen(p.tui)
        await p.type('/exit')
        await p.until(lambda: p.tui.exiting, what='end')
    tui = drive(args, scenario, scripted(script))
    assert tui.exiting and (repo / 'calc.py').read_text().count('a + b') == 1


def test_multiline_history_and_slash_completion(repo, setup):
    args = setup(repo)

    async def scenario(p):
        await p.until(lambda: p.tui.agent is not None)
        await p.keys('first line' + CTRL_J + 'second line')
        assert p.tui.input.buffer.text == 'first line\nsecond line'
        await p.keys(ENTER)
        await p.until(lambda: p.tui.last_result is not None)
        await p.idle()
        assert '› first line\n  second line' in screen(p.tui)
        await p.keys(UP)
        assert p.tui.input.buffer.text == 'first line\nsecond line'  # history
        p.tui.input.buffer.reset()
        await p.keys('/mo', pause=0.3)
        state = p.tui.input.buffer.complete_state
        assert state is not None and {c.text for c in state.completions} >= {'model', 'models'}
        p.tui.input.buffer.reset()
        await p.keys('/model q', pause=0.3)
        assert {c.text for c in p.tui.input.buffer.complete_state.completions} == {'qwen38-uncensored', 'qwen38-stock'}
        p.tui.input.buffer.reset()
        await p.type('/nosuchcommand')
        assert 'unknown command' in screen(p.tui)
    drive(args, scenario, scripted([step(call('finish', summary='ok'))] * 2))


def test_approval_is_a_dialog_and_the_tui_stays_live(repo, setup):
    args = setup(repo)
    script = [step(call('shell', command='git push origin main')), step(call('shell', command='git push origin main')),
              step(call('finish', summary='done'))]

    async def scenario(p):
        await p.until(lambda: p.tui.agent is not None)
        await p.type('Publish')
        await p.until(lambda: p.tui.modal is not None and p.tui.modal.kind == 'approval', what='approval')
        text = screen(p.tui)
        assert 'Approval needed' in text and '$ git push origin main' in text and 'Yes, once' in text
        # non-blocking: the UI still takes input and commands while the worker waits
        await p.keys('n', pause=0.0)  # typed in the moment it appeared: not an answer
        assert p.tui.modal is not None
        await p.keys(CTRL_O)  # the TUI keeps working while the worker waits for the answer
        assert p.tui.viewer and not p.tui.show_details
        await asyncio.sleep(0.5)
        await p.keys('n')
        await p.until(lambda: p.tui.modal is not None and p.tui.modal.kind == 'approval', what='second approval')
        await asyncio.sleep(0.5)
        await p.keys('j')
        await p.until(lambda: p.tui.last_result is not None)
        await p.idle()
        results = [b.result for b in p.tui.transcript.blocks if b.kind == 'tool' and b.name == 'shell']
        assert 'did NOT agree' in results[0] and 'did NOT agree' not in results[1]
    drive(args, scenario, scripted(script))


def test_ctrl_c_ends_only_the_running_command(repo, setup):
    args = setup(repo)
    script = [step(call('shell', command='sleep 30')), step(call('finish', summary='continue after abort'))]

    async def scenario(p):
        await p.until(lambda: p.tui.agent is not None)
        await p.type('Wait')
        await p.until(lambda: p.tui.phase == 'tool', what='command running')
        await asyncio.sleep(0.5)
        start = time.time()
        await p.keys(CTRL_C)
        await p.until(lambda: p.tui.last_result is not None, timeout=10, what='task continues')
        assert time.time() - start < 8
        await p.idle()
        shell = next(b for b in p.tui.transcript.blocks if b.kind == 'tool' and b.name == 'shell')
        assert 'only this command, the task continues' in shell.result
        assert p.tui.last_result.status != 'aborted'  # the task finished after the interrupted command
    drive(args, scenario, scripted(script))


def test_streaming_reasoning_and_ctrl_c_on_a_model_step(repo, setup):
    long = '<think>' + 'I am thinking. ' * 300 + '</think>\n' + xml_call('finish', summary='x', result='no_change_needed')
    server = FakeQwen(lambda b, i: Raw(long) if i == 0 else Raw('<think>short</think>\n' + xml_call(
        'finish', summary='second task done', result='no_change_needed')), delay=0.01)
    try:
        args = setup(repo, url=server.url)

        async def scenario(p):
            await p.until(lambda: p.tui.agent is not None)
            assert p.tui.model.stream is True  # TUI streams (stream = "auto")
            await p.type('Think long')
            await p.until(lambda: any(b.kind == 'reasoning' and b.live and len(b.text) > 50
                                      for b in p.tui.transcript.blocks), what='reasoning streams')
            assert 'Reasoning (' in screen(p.tui) and ', running' in screen(p.tui)
            await p.keys(CTRL_C)
            await p.until(lambda: p.tui.last_result is not None, timeout=8, what='abort')
            await p.idle()
            assert p.tui.last_result.status == 'aborted' and 'Ctrl-C' in p.tui.last_result.report
            await p.type('Continue')  # interrupt-and-redirect: the follow-up continues the session
            await p.until(lambda: p.tui.last_result.status != 'aborted', what='follow-up')
            await p.idle()
            assert p.tui.ctx_measured  # usage came with the stream
        drive(args, scenario)
        assert server.aborted >= 1 or len(server.requests) >= 2
    finally:
        server.close()


def test_model_switch_starts_a_new_session_and_unreachable_is_no_crash(repo, setup, tmp_path):
    args = setup(repo)

    async def scenario(p):
        await p.until(lambda: p.tui.agent is not None)
        first = p.tui.agent
        await p.type('/model')
        await p.until(lambda: p.tui.modal is not None and p.tui.modal.kind == 'picker')
        await p.until(lambda: 'local-moe-mini' in p.tui.health, what='health in the picker')
        assert 'unreachable' in screen(p.tui) and '(refused)' in screen(p.tui)
        text = screen(p.tui)
        assert '(Long) (active)' in text and 'qwen38-stock' in text and 'local-moe-mini' in text
        assert 'standard' in text
        await asyncio.sleep(0.5)
        await p.keys('3')  # moe: unreachable
        await p.until(lambda: p.tui.modal is not None and 'not ready' in p.tui.modal.title)
        assert 'run the start command: echo moe' in screen(p.tui)
        await p.keys(ESC)
        assert p.tui.agent is first  # nothing switched
        await p.type('/model qwen38-stock')
        await p.until(lambda: p.tui.agent is not None and p.tui.agent is not first, what='new session')
        await p.idle()
        assert p.tui.agent.cfg.profile == 'qwen38-stock' and p.tui.agent.run_dir != first.run_dir
        assert first.closed and 'model switch → new session · profile qwen38-stock' in screen(p.tui)
    drive(args, scenario, scripted([step(call('finish', summary='ok'))]))
    remembered = json.loads((tmp_path / 'profiles.json').read_text())
    assert remembered['repos'][str(repo)] == 'qwen38-stock'


def test_short_window_warning_and_real_budget(repo, setup):
    args = setup(repo)

    def short(profile, others=()):
        return mp.Health(
            reachable=True, level='warning', summary='reachable', model_present=True, max_model_len=60000,
            notes=['Server runs at 60k instead of 150k – start the server with the full context? (until then kcode uses the real value)'])

    async def scenario(p):
        await p.until(lambda: p.tui.agent is not None)
        await p.idle()
        assert p.tui.agent.cfg.context_window == 60000 and '/60k' in screen(p.tui).splitlines()[0]
        assert 'the server serves 60000 tokens of context, the configuration says 150000' in screen(p.tui)
    drive(args, scenario, scripted([]), health_fn=short)


def test_no_secret_anywhere_on_screen(repo, setup):
    args = setup(repo)

    async def scenario(p):
        await p.until(lambda: p.tui.agent is not None)
        await p.idle()
        assert p.tui.agent.cfg.api_key == SECRET
        for command in ('/status', '/models', '/trace', '/help'):
            await p.type(command)
            await p.idle()
            assert SECRET not in screen(p.tui), command
            await p.keys(ESC, pause=0.3)
    drive(args, scenario, scripted([]))
    trace = next((Path(args.state_dir)).glob('*/trace.jsonl'), None)
    assert trace is None or SECRET not in trace.read_text()


def test_outside_a_repo_shows_the_session_picker(repo, setup, tmp_path):
    from kiste_code.agent import Agent
    from kiste_code.config import load_config
    plain = tmp_path / 'no-repo'
    plain.mkdir()
    args = setup(plain)
    cfg = load_config(args.config, {'state_dir': args.state_dir}, repo=repo)
    Agent(cfg, ScriptedModel([step(call('finish', summary='ok'))]), repo).run('Old task')

    async def scenario(p):
        await p.until(lambda: p.tui.modal is not None and p.tui.modal.kind == 'sessions', what='picker')
        text = screen(p.tui)
        assert 'No Git repository' in text and 'repo: Old task' in text, text
        assert 'no project selected' in text and f'repo:{repo}' in p.tui.modal.choices
        # Package 1: a folder without Git is offered first (shadow copy), the stored session second
        assert p.tui.modal.choices[0] == f'repo:{plain.resolve()}' and 'work here' in text
        await asyncio.sleep(0.5)
        await p.keys('2')
        await p.until(lambda: p.tui.agent is not None, what='session resumed')
        await p.idle()
        assert '› Old task' in screen(p.tui) and 'session resumed' in screen(p.tui)
    drive(args, scenario, scripted([]))


@pytest.mark.skipif(not hasattr(os, 'openpty'), reason='needs a PTY')
def test_pty_smoke_kch_without_arguments(repo, tmp_path):
    """The real entry: ``kcode`` without arguments on a terminal opens the TUI in the repo, /exit ends."""
    import fcntl
    import select
    import struct
    import termios
    server = FakeQwen(lambda b, i: Raw(xml_call('finish', summary='ok', result='no_change_needed')))
    try:
        config = tmp_path / 'kcode.toml'
        config.write_text(f'[kcode]\nsandbox = "none"\nbase_url = "{server.url}"\nmodel = "qwen3.8-27b"\n')
        master, slave = os.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack('HHHH', 30, 110, 0, 0))
        env = {**os.environ, 'KCODE_CONFIG': str(config), 'XDG_STATE_HOME': str(tmp_path / 'xdg'),
               'TERM': 'xterm-256color', 'PROMPT_TOOLKIT_NO_CPR': '1',
               'PYTHONPATH': str(Path(__file__).resolve().parents[1])}  # the code of this tree, not an installed copy
        proc = subprocess.Popen([sys.executable, '-m', 'kiste_code'], cwd=repo, stdin=slave, stdout=slave, stderr=slave,
                                env=env, start_new_session=True)
        os.close(slave)
        seen = b''

        def read_until(token: bytes, timeout: float = 20):
            nonlocal seen
            end = time.time() + timeout
            while time.time() < end and token not in seen:
                ready, _, _ = select.select([master], [], [], 0.2)
                if ready:
                    try:
                        seen += os.read(master, 65536)
                    except OSError:
                        break
            return token in seen
        assert read_until(b'new session'), seen[-2000:]
        assert 'kcode'.encode() in seen and '⎇'.encode() in seen and 'Auto-edit'.encode() in seen
        os.write(master, b'/exit\r')
        assert proc.wait(20) == 0
        read_until(b'session stored', 3)
        assert b'continue: kcode --resume ' in seen  # back into the same interface, not into the plain dialogue
        assert b'Traceback' not in seen
        os.close(master)
    finally:
        server.close()


def test_without_a_terminal_kch_keeps_the_classic_cli(capsys):
    from kiste_code.cli import main
    assert main([]) == 2  # pytest has no terminal: help as before, no TUI
    assert 'usage: kcode' in capsys.readouterr().err


def test_undo_shows_the_files_and_asks(repo, setup):
    script = [step(call('edit_file', path='calc.py', old_string='return a - b', new_string='return a + b')),
              step(call('finish', summary='fixed', result='changed'))]

    async def scenario(p):
        await p.until(lambda: p.tui.agent is not None)
        await p.type('/undo')
        assert 'Nothing to take back' in screen(p.tui) and p.tui.modal is None
        await p.type('Fix add')
        await p.until(lambda: p.tui.last_result is not None and not p.tui.busy)
        for key, text in (('n', 'return a + b'), ('y', 'return a - b')):
            await p.type('/undo')
            assert 'restore: calc.py' in plain(p.tui._modal_fragments())
            await asyncio.sleep(0.5)
            await p.keys(key)
            assert text in (repo / 'calc.py').read_text() and p.tui.modal is None
        assert 'To get it back' in screen(p.tui)
    drive(setup(repo), scenario, scripted(script))


def test_wrong_checkpoint_blocks_the_task_and_input_while_busy_waits(repo, setup):
    args = setup(repo)
    state = {'wrong': False}

    def health(profile, others=()):
        if state['wrong']:
            return mp.Health(reachable=True, level='error', summary='wrong checkpoint loaded', model_present=True,
                             checkpoint='Qwen3.8-27B-W4A16-AutoRound', checkpoint_ok=False,
                             hint='switch needs a restart of vllm-serving (only after confirmation)')
        return ok_health(profile)
    script = [step(call('shell', command='sleep 1')), step(call('finish', summary='one')),
              step(call('finish', summary='two'))]

    async def scenario(p):
        await p.until(lambda: p.tui.agent is not None)
        await p.type('First task')
        await p.until(lambda: p.tui.phase == 'tool')
        await p.type('Second task')  # typed while busy: sent afterwards, never a second ask in parallel
        await p.until(lambda: len(p.tui.agent.tasks) == 2 and not p.tui.busy, what='both tasks')
        assert p.tui.agent.tasks == ['First task', 'Second task']
        state['wrong'] = True  # the service was switched to another checkpoint meanwhile
        await p.type('Third task')
        await p.until(lambda: 'Not sent – the text is in the history' in screen(p.tui) and not p.tui.busy)
        assert len(p.tui.agent.tasks) == 2 and 'checkpoint Qwen3.8-27B-W4A16-AutoRound' in screen(p.tui)
        assert '⚠ loaded: Qwen3.8' in screen(p.tui).splitlines()[0]
    drive(args, scenario, scripted(script), health_fn=health)


def test_two_quick_model_switches_start_one_session(repo, setup):
    args = setup(repo)

    async def scenario(p):
        await p.until(lambda: p.tui.agent is not None)
        await p.idle()
        first = p.tui.agent
        p.tui.choose_profile('qwen38-stock')
        p.tui.choose_profile('qwen38-stock')
        await p.until(lambda: p.tui.agent is not None and p.tui.agent is not first)
        await p.idle()
        await asyncio.sleep(0.5)
        await p.idle()
        runs = [d for d in Path(args.state_dir).iterdir() if (d / 'trace.jsonl').exists()]
        assert len(runs) == 2, runs
        assert screen(p.tui).count('model switch → new session') == 1
    drive(args, scenario, scripted([]))


def _start_command(monkeypatch, command):
    monkeypatch.setitem(globals(), 'CONFIG', CONFIG.replace('start = "echo moe"', f'start = {json.dumps(command)}'))
    monkeypatch.setattr(KchTUI, 'start_poll_s', 0.05)


async def _confirm_start(p):
    await p.until(lambda: p.tui.agent is not None)
    await p.idle()
    await p.type('/model')
    await p.until(lambda: p.tui.modal is not None and p.tui.modal.kind == 'picker')
    await asyncio.sleep(0.5)  # a fresh dialog ignores keys for a moment (typed-ahead protection)
    await p.keys('3')  # moe: unreachable
    await p.until(lambda: p.tui.modal is not None and 'not ready' in p.tui.modal.title)
    await asyncio.sleep(0.5)
    await p.keys('1')  # run the start command
    await p.until(lambda: p.tui.modal is not None and p.tui.modal.title == 'run command?')
    await asyncio.sleep(0.5)
    await p.keys('j')


def test_failed_start_command_shows_exit_status_and_log_tail(repo, setup, monkeypatch):
    """N6: the MoE-Server start died on the vision helper while the dialog said "Command started"."""
    _start_command(monkeypatch, 'echo "error: unknown model architecture: newarch2" >&2; exit 1')
    args = setup(repo)

    async def scenario(p):
        await _confirm_start(p)
        first = p.tui.agent
        await p.until(lambda: p.tui.modal is not None and 'start failed' in screen(p.tui), what='result')
        text = screen(p.tui)
        assert 'exit 1' in text and 'unknown model architecture: newarch2' in text
        assert 'Command started' not in text and p.tui.agent is first
        await asyncio.sleep(0.5)
        await p.keys(ESC)
        await p.until(lambda: p.tui.modal is None)
        assert 'start failed' in screen(p.tui)  # also kept in the conversation
    drive(args, scenario, scripted([]))


def test_start_command_that_comes_up_offers_the_switch(repo, setup, monkeypatch, tmp_path):
    marker = tmp_path / 'moe-running'
    _start_command(monkeypatch, f'echo Server is up; touch {marker}')
    args = setup(repo)

    def health(profile, others=()):
        if profile.name == 'local-moe-mini' and not marker.exists():
            return mp.Health(reachable=False, summary='unreachable (refused)', hint=mp.start_hint(profile))
        return mp.Health(reachable=True, level='ok', summary='reachable', model_present=True,
                         max_model_len=profile.context_window)

    async def scenario(p):
        await _confirm_start(p)
        await p.until(lambda: p.tui.modal is not None and 'ready' in p.tui.modal.title, what='ready')
        text = screen(p.tui)
        assert 'exit 0' in text and 'Server is up' in text and 'switch to local-moe-mini' in text
        await asyncio.sleep(0.5)
        await p.keys('1')
        await p.until(lambda: p.tui.agent is not None and p.tui.agent.cfg.profile == 'local-moe-mini', what='switch')
        await p.idle()
    drive(args, scenario, scripted([]), health_fn=health)


def test_effort_command_and_status_line(repo, setup):
    """/effort is the human's choice: shown in the status line, sent with every step of the next task."""
    args = setup(repo)
    holder = {}

    def factory(cfg, on_delta):
        holder['model'] = ScriptedModel([step(call('finish', summary='nothing', result='no_change_needed'))])
        return holder['model']

    async def scenario(p):
        await p.until(lambda: p.tui.agent is not None, what='session')
        assert 'effort xhigh' in screen(p.tui).splitlines()[-1]
        await p.type('/effort medium')
        assert 'effort medium' in screen(p.tui).splitlines()[-1]
        await p.type('/effort turbo')
        assert 'unknown' in screen(p.tui)
        await p.type('Just check')
        await p.until(lambda: p.tui.last_result is not None, what='report')
        await p.idle()
        await p.type('/exit')
        await p.until(lambda: p.tui.exiting, what='end')
    drive(args, scenario, factory)
    assert [r['effort'] for r in holder['model'].requests] == ['medium']


def test_report_hints_not_replaced_by_a_notepad_section():
    """The report's ## Hints stays the hints even when the notepad (also in the report) has a section of that name."""
    from kiste_code.tui.transcript import _section, report_sections
    report = ('# Report – completed\n\n## Hints\n- final check: K3 finding\n\n'
              '## Notepad (kept by the model)\n## Hints\n- private scratch\n')
    assert _section(report_sections(report), 'hints') == '- final check: K3 finding'
