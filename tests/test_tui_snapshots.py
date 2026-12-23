"""TUI snapshots: the real escape sequences prompt_toolkit writes, interpreted by a terminal emulator (pyte)
at 100×40 – what a human sees, as text. Golden files under tests/snapshots/; refresh them with
KCODE_UPDATE_SNAPSHOTS=1 (the same screens are in docs/tui-screens.md)."""
import asyncio
import os
import re
import shlex
import sys
from pathlib import Path

import pytest

pytest.importorskip('prompt_toolkit')
pyte = pytest.importorskip('pyte')

from prompt_toolkit.data_structures import Size  # noqa: E402
from prompt_toolkit.input import create_pipe_input  # noqa: E402
from prompt_toolkit.output.color_depth import ColorDepth  # noqa: E402
from prompt_toolkit.output.vt100 import Vt100_Output  # noqa: E402

from kiste_code.cli import _parser  # noqa: E402
from kiste_code.tui.app import KchTUI, prepare  # noqa: E402

from conftest import call, step  # noqa: E402
from test_tui import CONFIG, FIX, ok_health, scripted  # noqa: E402

COLS, ROWS = 100, 40
SNAPSHOTS = Path(__file__).parent / 'snapshots'
UPDATE = bool(os.environ.get('KCODE_UPDATE_SNAPSHOTS'))  # read here: conftest clears KCODE_* for every test


class Terminal:
    """A file-like stdout for prompt_toolkit that feeds a pyte screen."""
    encoding = 'utf-8'

    def __init__(self):
        self.screen = pyte.Screen(COLS, ROWS)
        self.stream = pyte.Stream(self.screen)

    def write(self, data):
        self.stream.feed(data)

    def flush(self):
        pass

    def isatty(self):
        return True

    def text(self) -> str:
        return '\n'.join(line.rstrip() for line in self.screen.display).rstrip() + '\n'


def normalize(text: str, repo: Path) -> str:
    text = re.sub(r'\d{8}-\d{6}(-\d+)?', 'YYYYMMDD-hhmmss', text)
    text = re.sub(r'~?\d+(\.\d+)?k/150k', '~N/150k', text)
    text = re.sub(r'ctx [▰▱]{10}', 'ctx ▱▱▱▱▱▱▱▱▱▱', text)  # the bar follows the token count (tool list per machine)
    text = re.sub(r'↑\S+ ↓\S+', '↑N ↓N', text)
    text = re.sub(r'\d+\.\d+s\b', 'N.NNs', text)
    text = re.sub('[⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏]', '⠿', text)
    return text.replace(str(repo), '<repo>')


def snapshot(name: str, text: str) -> None:
    path = SNAPSHOTS / f'{name}.txt'
    if UPDATE or not path.exists():
        SNAPSHOTS.mkdir(exist_ok=True)
        path.write_text(text, encoding='utf-8')
    assert text == path.read_text(encoding='utf-8'), f'Snapshot {name} differs (KCODE_UPDATE_SNAPSHOTS=1 refreshes)'


def run(args, script, scenario):
    term = Terminal()

    async def main():
        with create_pipe_input() as inp:
            out = Vt100_Output(term, lambda: Size(rows=ROWS, columns=COLS), term='xterm-256color',
                               default_color_depth=ColorDepth.DEPTH_8_BIT, enable_cpr=False)
            tui = KchTUI(args, model_factory=scripted(script), health_fn=ok_health, input=inp, output=out)
            prepare(tui, args)
            task = asyncio.ensure_future(tui.app.run_async())
            try:
                await scenario(tui, inp)
                tui.app.invalidate()
                await asyncio.sleep(0.4)
                return tui, term.text()
            finally:
                tui.exiting = True
                tui.app.exit()
                await asyncio.wait_for(task, 10)
                assert tui.shutdown(10), 'the running step did not end'
    return asyncio.run(main())


@pytest.fixture
def args(repo, tmp_path, monkeypatch):
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path / 'xdg'))
    monkeypatch.setenv('KCODE_TUI_KEY', 'x')
    # the interpreter of the suite under a short name: the length of its path must not change the picture
    python = tmp_path / 'bin' / 'python'
    python.parent.mkdir()
    python.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} "$@"\n')
    python.chmod(0o755)
    monkeypatch.setenv('PATH', f'{python.parent}{os.pathsep}{os.environ["PATH"]}')
    path = tmp_path / 'kcode.toml'
    path.write_text(CONFIG.format(url='http://127.0.0.1:18020/v1', extra='', test_command='"python -m pytest -q"'))
    return _parser().parse_args(['tui', '--repo', str(repo), '--config', str(path), '--state-dir', str(tmp_path / 'state')])


async def _until(cond, timeout=20):
    for _ in range(int(timeout / 0.05)):
        if cond():
            return
        await asyncio.sleep(0.05)
    raise AssertionError('Timeout')


def test_snapshot_task_with_tools_markdown_and_report(args, repo):
    script = [step(call('read_file', path='calc.py'), reasoning='read first'), step(call('edit_file', **FIX)),
              step(call('run_tests')),
              step(call('finish', summary='add fixed', result='changed', changed_files=['calc.py']),
                   content='## Result\n- `calc.add` now adds\n- **Tests** green')]

    async def scenario(tui, inp):
        await _until(lambda: tui.agent is not None and not tui.busy)
        inp.send_text('Fix the bug in calc.add\r')
        await _until(lambda: tui.last_result is not None)
        await _until(lambda: not tui.busy)
    tui, text = run(args, script, scenario)
    text = normalize(text, repo)
    assert '● edit_file  calc.py  +1 −1' in text and 'Auto-edit' in text
    assert 'Result' in text and '• calc.add now adds' in text and '##' not in text
    snapshot('task', text)


def test_snapshot_plan_mode_and_approval_dialog(args, repo):
    script = [step(call('shell', command='git push origin main')),
              step(call('finish', summary='not pushed', result='no_change_needed'))]

    async def scenario(tui, inp):
        await _until(lambda: tui.agent is not None and not tui.busy)
        inp.send_text('Publish the state\r')  # no "push": that asks for a grant first (M4)
        await _until(lambda: tui.modal is not None and tui.modal.kind == 'approval')
        await asyncio.sleep(0.5)
    tui, text = run(args, script, scenario)
    text = normalize(text, repo)
    assert 'Approval needed' in text and '$ git push origin main' in text and 'Always in this project' in text
    snapshot('approval', text)


def test_snapshot_mode_badges(args, repo):
    async def scenario(tui, inp):
        await _until(lambda: tui.agent is not None and not tui.busy)
        inp.send_text('\x1b[Z')  # Shift-Tab: Auto-edit -> Plan
        await asyncio.sleep(0.3)
    tui, text = run(args, [], scenario)
    assert tui.agent.permissions.mode == 'plan'
    last = text.rstrip('\n').splitlines()
    assert any('⏸ Plan' in line for line in last[-3:]), text
    snapshot('plan-mode', normalize(text, repo))
