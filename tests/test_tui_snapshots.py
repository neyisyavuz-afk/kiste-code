"""TUI snapshots: the real escape sequences prompt_toolkit writes, interpreted by a terminal emulator (pyte)
at 100×40 – what a human sees, as text. Golden files under tests/snapshots/; refresh them with
KCH_UPDATE_SNAPSHOTS=1 (the same screens are in docs/tui-screens.md)."""
import asyncio
import os
import re
from pathlib import Path

import pytest

pytest.importorskip('prompt_toolkit')
pyte = pytest.importorskip('pyte')

from prompt_toolkit.data_structures import Size  # noqa: E402
from prompt_toolkit.input import create_pipe_input  # noqa: E402
from prompt_toolkit.output.color_depth import ColorDepth  # noqa: E402
from prompt_toolkit.output.vt100 import Vt100_Output  # noqa: E402

from kch.cli import _parser  # noqa: E402
from kch.tui.app import KchTUI, prepare  # noqa: E402

from conftest import call, step  # noqa: E402
from test_tui import CONFIG, FIX, PYTEST, ok_health, scripted  # noqa: E402

COLS, ROWS = 100, 40
SNAPSHOTS = Path(__file__).parent / 'snapshots'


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
    text = re.sub(r'\d{8}-\d{6}(-\d+)?', 'JJJJMMTT-hhmmss', text)
    text = re.sub(r'~?\d+(\.\d+)?k/150k', '~N/150k', text)
    text = re.sub(r'ctx [▰▱]{10}', 'ctx ▱▱▱▱▱▱▱▱▱▱', text)  # the bar follows the token count (tool list per machine)
    text = re.sub(r'↑\S+ ↓\S+', '↑N ↓N', text)
    text = re.sub(r'\d+\.\d+s\b', 'N.NNs', text)
    text = re.sub('[⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏]', '⠿', text)
    import sys
    return text.replace(str(repo), '<repo>').replace(sys.executable, 'python')


def snapshot(name: str, text: str) -> None:
    path = SNAPSHOTS / f'{name}.txt'
    if os.environ.get('KCH_UPDATE_SNAPSHOTS') or not path.exists():
        SNAPSHOTS.mkdir(exist_ok=True)
        path.write_text(text, encoding='utf-8')
    assert text == path.read_text(encoding='utf-8'), f'Snapshot {name} weicht ab (KCH_UPDATE_SNAPSHOTS=1 erneuert)'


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
                if tui.worker is not None:
                    tui.worker.join(10)
                if tui.agent is not None:
                    tui.agent.close()
    return asyncio.run(main())


@pytest.fixture
def args(repo, tmp_path, monkeypatch):
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path / 'xdg'))
    monkeypatch.setenv('KCH_TUI_KEY', 'x')
    path = tmp_path / 'kch.toml'
    path.write_text(CONFIG.format(url='http://127.0.0.1:18020/v1', extra='', test_command=f'"{PYTEST} -q"'))
    return _parser().parse_args(['tui', '--repo', str(repo), '--config', str(path), '--state-dir', str(tmp_path / 'state')])


async def _until(cond, timeout=20):
    for _ in range(int(timeout / 0.05)):
        if cond():
            return
        await asyncio.sleep(0.05)
    raise AssertionError('Zeitüberschreitung')


def test_snapshot_task_with_tools_markdown_and_report(args, repo):
    script = [step(call('read_file', path='calc.py'), reasoning='erst lesen'), step(call('edit_file', **FIX)),
              step(call('run_tests')),
              step(call('finish', summary='add repariert', result='geaendert', changed_files=['calc.py']),
                   content='## Ergebnis\n- `calc.add` addiert jetzt\n- **Tests** grün')]

    async def scenario(tui, inp):
        await _until(lambda: tui.agent is not None and not tui.busy)
        inp.send_text('Behebe den Fehler in calc.add\r')
        await _until(lambda: tui.last_result is not None)
        await _until(lambda: not tui.busy)
        tui.scroll_back = 0
    tui, text = run(args, script, scenario)
    text = normalize(text, repo)
    assert '● edit_file  calc.py  +1 −1' in text and 'Auto-Bearbeiten' in text
    assert 'Ergebnis' in text and '• calc.add addiert jetzt' in text and '##' not in text
    snapshot('aufgabe', text)


def test_snapshot_plan_mode_and_approval_dialog(args, repo):
    script = [step(call('shell', command='git push origin main')),
              step(call('finish', summary='nicht gepusht', result='keine_aenderung_noetig'))]

    async def scenario(tui, inp):
        await _until(lambda: tui.agent is not None and not tui.busy)
        inp.send_text('Veröffentliche den Stand\r')  # no "pushe": that asks for a grant first (M4)
        await _until(lambda: tui.modal is not None and tui.modal.kind == 'approval')
        await asyncio.sleep(0.5)
    tui, text = run(args, script, scenario)
    text = normalize(text, repo)
    assert 'Freigabe nötig' in text and '$ git push origin main' in text and 'Immer in diesem Projekt' in text
    snapshot('freigabe', text)


def test_snapshot_mode_badges(args, repo):
    async def scenario(tui, inp):
        await _until(lambda: tui.agent is not None and not tui.busy)
        inp.send_text('\x1b[Z')  # Shift-Tab: Auto-Bearbeiten -> Plan
        await asyncio.sleep(0.3)
    tui, text = run(args, [], scenario)
    assert tui.agent.permissions.mode == 'plan'
    last = text.rstrip('\n').splitlines()
    assert any('⏸ Plan' in line for line in last[-3:]), text
    snapshot('plan-modus', normalize(text, repo))
