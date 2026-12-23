"""Leaving kcode while a task runs: the real program on a terminal. After the end nothing asks the model or writes."""
import fcntl
import json
import os
import select
import signal
import struct
import subprocess
import sys
import termios
import time
from pathlib import Path

import pytest

from fake_qwen import FakeQwen, Raw, xml_call
from kiste_code.agent import Agent
from kiste_code.model import ScriptedModel

pytestmark = pytest.mark.skipif(not hasattr(os, 'login_tty'), reason='needs a terminal')


class Terminal:
    """kcode on its own controlling terminal, as in a window that can also be closed."""

    def __init__(self, repo, tmp_path, server, *args):
        config = tmp_path / 'kcode.toml'
        config.write_text(f'[kcode]\nsandbox = "none"\nbase_url = "{server.url}"\nmodel = "qwen3.8-27b"\n')
        self.master, slave = os.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack('HHHH', 30, 110, 0, 0))
        self.proc = subprocess.Popen(
            [sys.executable, '-m', 'kiste_code', *args], cwd=repo, pass_fds=[slave],
            preexec_fn=lambda: os.login_tty(slave),
            env={**os.environ, 'KCODE_CONFIG': str(config), 'XDG_STATE_HOME': str(tmp_path / 'xdg'), 'TERM': 'xterm-256color',
                 'PROMPT_TOOLKIT_NO_CPR': '1', 'PYTHONPATH': str(Path(__file__).resolve().parents[1])})
        os.close(slave)
        self.seen = b''

    def read(self, seconds=0.2):
        if self.master is None or not select.select([self.master], [], [], seconds)[0]:
            return
        try:
            self.seen += os.read(self.master, 65536)
        except OSError:
            time.sleep(seconds)

    def until(self, what, timeout=30):
        end = time.time() + timeout
        while not what():
            assert time.time() < end, self.seen[-3000:].decode(errors='replace')
            self.read()

    def shows(self, text, timeout=30):
        self.until(lambda: text.encode() in self.seen, timeout)

    def keys(self, text):
        os.write(self.master, text.encode())

    def close_window(self):
        os.close(self.master)
        self.master = None

    def end(self, timeout=12):
        """The exit code; the program must be gone long before the command it was running (sleep 60) ends."""
        self.until(lambda: self.proc.poll() is not None, timeout)
        return self.proc.returncode


@pytest.fixture
def busy(repo, tmp_path):
    """Start kcode with a task whose first two steps are long commands and whose next steps write into the project."""
    marker = tmp_path / 'running'
    opened = []

    def model(body, i):
        if i < 2:
            return Raw(xml_call('shell', command=f'touch {marker}; echo half-way; sleep 60'))
        if i < 6:
            return Raw(xml_call('write_file', path=f'after_{i}.py', content='x = 1\n'))
        return Raw(xml_call('finish', summary='all written', result='changed'))
    server = FakeQwen(model)

    def start(*args, task=None):
        term = Terminal(repo, tmp_path, server, *args)
        opened.append(term)
        if task:
            term.shows('new session' if not args else 'kcode>')
            term.keys(task + '\r')
        term.until(marker.exists)
        term.server = server
        return term
    yield start
    for term in opened:
        if term.proc.poll() is None:
            term.proc.kill()
        term.proc.wait()
        if term.master is not None:
            os.close(term.master)
    server.close()


def stored(tmp_path):
    session, = tmp_path.glob('xdg/**/session.json')
    return json.loads(session.read_text(encoding='utf-8'))


def leave_by_dialog(term):
    term.keys('/exit\r')
    term.shows('quit kcode?')
    time.sleep(0.6)  # the dialog listens after a short pause in typing
    term.keys('y')


def leave_by_ctrl_c(term):
    term.keys('\x03')
    time.sleep(0.2)
    term.keys('\x03')
    term.shows('quit kcode?')
    time.sleep(0.6)
    term.keys('y')


@pytest.mark.parametrize('leave, code', [
    (leave_by_dialog, 0), (leave_by_ctrl_c, 0),
    (lambda term: term.proc.send_signal(signal.SIGTERM), 128 + signal.SIGTERM),
    (Terminal.close_window, None)], ids=['dialog', 'ctrl-c twice', 'SIGTERM', 'window closed'])
def test_after_leaving_the_interface_no_step_follows(repo, tmp_path, busy, leave, code):
    pytest.importorskip('prompt_toolkit')
    term = busy(task='Write the modules')
    leave(term)
    assert term.end() == code or code is None
    assert not list(repo.glob('after_*.py'))
    # the first Ctrl-C ended the first command only: the task went on with the second one until the "y"
    assert len(term.server.requests) == (2 if leave is leave_by_ctrl_c else 1)
    assert stored(tmp_path)['last_status'] == 'aborted'


@pytest.mark.parametrize('leave, code', [
    (lambda term: term.keys('\x03'), 3), (lambda term: term.proc.send_signal(signal.SIGTERM), 128 + signal.SIGTERM),
    (Terminal.close_window, None)], ids=['ctrl-c', 'SIGTERM', 'window closed'])
@pytest.mark.parametrize('command', ['run', 'chat'])
def test_after_the_end_of_the_plain_commands_no_step_follows(repo, tmp_path, busy, command, leave, code):
    term = busy(command, 'Write the modules')
    leave(term)
    if (command, code) == ('chat', 3):  # Ctrl-C ends the task, not the dialogue
        term.shows('aborted by the human (Ctrl-C)')
        term.keys('/exit\r')
    assert term.end() == code or code is None
    assert not list(repo.glob('after_*.py')) and len(term.server.requests) == 1
    session = stored(tmp_path)
    assert session['last_status'] == 'aborted'
    if code == 3:  # what the command had printed is there for a follow-up
        assert 'half-way' in session['messages'][-1]['content'] and 'and the task with it' in session['messages'][-1]['content']


def test_ctrl_c_while_the_tests_are_counted_aborts_the_task(repo, cfg):
    (repo / 'tests/test_calc.py').write_text('import time\ntime.sleep(20)\n')
    model = ScriptedModel([])
    agent = Agent(cfg, model, repo)
    agent.shell.progress_every = 0.2

    def press_ctrl_c(*_):
        raise KeyboardInterrupt
    agent.shell.progress = press_ctrl_c
    result = agent.ask('Fix add')
    agent.close()
    assert result.status == 'aborted' and 'Ctrl-C' in result.report and not model.requests
