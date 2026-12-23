"""A session started in a subfolder of a Git repository: every path is meant from that folder, the rest of the repository
is named when it changed and never touched."""
import json
import re
import subprocess

import pytest

from conftest import CALC, TEST_CALC, call, git, step
from kiste_code import cli
from kiste_code.agent import Agent
from kiste_code.model import ScriptedModel

ME = ('-c', 'user.name=t', '-c', 'user.email=t@example.invalid')
TASK = 'Bring the texts and the calculator up to date and show that the tests pass'
FINISH = dict(summary='done', result='changed')
# what a task does in its folder: change, remove and create, by a command and by the file tools
WORK = [step(call('shell', command="echo new >> x.txt; rm in/y.txt; echo n > 'in/new file.txt'; echo grün >> 'Übersicht neu.txt'")),
        step(call('edit_file', path='calc.py', old_string='return a - b', new_string='return a + b')),
        step(call('write_file', path='in/more.txt', content='more\n')),
        step(call('run_tests'))]
CHANGED = ['calc.py', 'in/more.txt', 'in/new file.txt', 'in/y.txt', 'x.txt', 'Übersicht neu.txt']


def files(top):
    return {str(p.relative_to(top)): p.read_bytes() for p in top.rglob('*')
            if p.is_file() and not {'.git', '__pycache__', '.pytest_cache'} & set(p.relative_to(top).parts)}


@pytest.fixture(params=['repository', 'worktree'])
def top(tmp_path, request):
    """A repository with a project in ``pkg``; in it lies a folder ``pkg`` again, with files of the same names."""
    root = tmp_path / 'big'
    texts = {'x.txt': 'x\n', 'Übersicht neu.txt': 'alt\n', 'in/y.txt': 'y\n', 'calc.py': CALC, 'tests/test_calc.py': TEST_CALC,
             'conftest.py': 'import sys, os\nsys.path.insert(0, os.path.dirname(__file__))\n'}
    for where in ('', 'pkg/', 'pkg/pkg/'):
        for name, text in texts.items():
            if not (where == 'pkg/pkg/' and name.endswith('.py')):
                (root / where / name).parent.mkdir(parents=True, exist_ok=True)
                (root / where / name).write_text(text)
    git(root, 'init', '-q', '-b', 'main')
    git(root, 'add', '-A')
    git(root, *ME, 'commit', '-qm', 'start')
    if request.param == 'worktree':
        git(root, 'worktree', 'add', '-q', str(tmp_path / 'tree'))
        root = tmp_path / 'tree'
    for name in ('x.txt', 'pkg/pkg/x.txt', 'pkg/pkg/in/y.txt'):  # what the human has not committed yet
        (root / name).write_text('text of the human\n')
    return root


def ran(top, cfg, *steps, finish=FINISH, task=TASK):
    agent = Agent(cfg, ScriptedModel([*steps, step(call('finish', **finish)), step(call('finish', **finish))]), top / 'pkg')
    return agent, agent.ask(task)


@pytest.mark.parametrize('where', ['session', 'shell'])
def test_undo_puts_exactly_the_files_of_the_task_back_and_the_printed_command_them_again(top, cfg, capsys, where):
    before = files(top)
    agent, result = ran(top, cfg, *WORK, finish={**FINISH, 'changed_files': CHANGED})
    after = files(top)
    assert result.files == CHANGED and result.findings_after == [] and result.status == 'completed'
    assert {name.removeprefix('pkg/') for name in set(before) ^ set(after)} == {'in/more.txt', 'in/new file.txt', 'in/y.txt'}
    agent.close()

    def undo():
        if where == 'session':
            return agent.undo_plan() + agent.undo().text()
        assert cli.main(['undo', agent.run_dir.name, '--yes', '--state-dir', str(cfg.state_dir)]) == 0
        return capsys.readouterr().out

    for _ in range(2):
        text = undo()
        assert files(top) == before
        assert '– kept' not in text and 'stays (' not in text and '  remove: in/new file.txt\n' in text
        subprocess.run(['bash', '-c', text.split('To get it back:\n', 1)[1].splitlines()[0]], check=True)
        assert files(top) == after


def test_kcode_run_names_the_files_from_the_folder(top, cfg, monkeypatch, capsys):
    (top / 'pkg/x.txt').write_text('changed by the human before\n')
    answers = iter([*WORK, step(call('finish', **FINISH, changed_files=['./x.txt', '../pkg/calc.py', str(top / 'pkg/in/y.txt')]))])
    monkeypatch.setattr(cli, 'OpenAIChatModel', lambda cfg, **kw: ScriptedModel(lambda m, t, i: next(answers)))
    assert cli.main(['run', TASK, '--json', '--repo', str(top / 'pkg'), '--sandbox', 'none', '--quiet', '--state-dir', cfg.state_dir,
                     '--test-command', cfg.test_command]) == 0
    result = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert result['files'] == CHANGED and result['findings'] == [] and result['status'] == 'completed'


def test_the_git_tools_and_facts_name_what_the_file_tools_take(top, cfg):
    before = '# before\ndef add(a):\n    return a\n'
    (top / 'calc.py').write_text(before)  # the file of the same name at the root says something else
    git(top, *ME, 'commit', '-qm', 'root', 'calc.py')
    agent, result = ran(top, cfg, step(call('edit_file', path='calc.py', old_string='def add(a, b)', new_string='def add(a, b, c)')),
                        step(call('git_diff'), call('git_show', path='calc.py', file_content=True)))
    seen = [m['content'] for m in agent.messages if m.get('role') == 'tool']
    assert '+++ b/calc.py' in seen[1] and 'pkg/calc.py' not in seen[1]
    assert 'def add(a, b)' in seen[2] and '# before' not in seen[2]
    assert 'add(a, b) → add(a, b, c)' in ' '.join(f.line() for f in result.findings_after)  # K10: against this folder's file
    for text in (result.report, agent.boundary_structure()):
        assert re.search(r'^ ?calc\.py +\|', text, re.M) and 'pkg/calc.py' not in text
    agent.close()


@pytest.mark.parametrize('command', ['git add x.txt in', 'git add -A'])
def test_undo_in_a_subfolder_takes_back_what_the_task_staged(top, cfg, capsys, command):
    git(top, 'add', 'x.txt', 'pkg/pkg/x.txt')

    def staged():
        return subprocess.run(['git', 'diff', '--cached', '--no-renames'], cwd=top, capture_output=True, text=True).stdout
    before = staged()
    (top / 'calc.py').write_text(CALC + '# not staged by the human\n')
    agent, _ = ran(top, cfg, WORK[0], step(call('shell', command=command)))
    agent.close()
    assert 'new file.txt' in staged()
    assert cli.main(['undo', agent.run_dir.name, '--yes', '--state-dir', str(cfg.state_dir)]) == 0
    text = capsys.readouterr().out
    if command == 'git add -A':  # stages the whole repository
        assert f'(the next commit would contain it): {top / "calc.py"}, pkg/in/y.txt\n' in text
        subprocess.run(['bash', '-c', text.split('unstage: ', 1)[1].splitlines()[0]], cwd=top / 'pkg', check=True)
    assert staged() == before


@pytest.mark.parametrize('command', ["echo task >> ../x.txt; echo task > '../für später.txt'",
                                     "echo task >> ../x.txt; echo task > '../für später.txt'; git add -A ..; git commit -qm more"])
def test_a_change_in_the_rest_of_the_repository_is_named_and_left_alone(top, cfg, capsys, command):
    cfg.grants = ['commit']
    git(top, 'config', 'user.name', 't')
    git(top, 'config', 'user.email', 't@example.invalid')
    (top / 'mine.txt').write_text('of the human\n')
    outside = [str(top / 'für später.txt'), str(top / 'x.txt')]
    agent, result = ran(top, cfg, step(call('edit_file', path='x.txt', old_string='x', new_string='z')),
                        step(call('shell', command=command)), finish={**FINISH, 'changed_files': ['x.txt', '../x.txt']})
    after = files(top)
    assert set(outside) < set(result.files) and 'x.txt' in result.files and result.status == 'completed'
    plan = agent.undo_plan()
    agent.close()
    assert cli.main(['undo', agent.run_dir.name, '--yes', '--state-dir', str(cfg.state_dir)]) == 0
    text = capsys.readouterr().out
    assert files(top) == {**after, 'pkg/x.txt': b'x\n'}
    for shown in (plan, text):
        assert f'  stays (changed since the task started, outside this folder): {", ".join(outside)}\n' in shown
    assert f'changed since the task started, outside this folder – kept: {", ".join(outside)}' in text


def test_a_task_that_changed_only_the_rest_of_the_repository_is_not_said_to_have_changed_nothing(top, cfg, capsys):
    agent, _ = ran(top, cfg, step(call('shell', command='echo task >> ../calc.py')))
    agent.close()
    after = files(top)
    assert cli.main(['undo', agent.run_dir.name, '--yes', '--state-dir', str(cfg.state_dir)]) == 0
    assert f'outside this folder – kept: {top / "calc.py"}\n' in capsys.readouterr().out and files(top) == after


def test_the_stored_state_leaves_out_what_the_repository_ignores(top, cfg):
    (top / '.gitignore').write_text('*.log\n.env\npkg/data/\n[[]a[]] b?.txt\n')
    git(top, 'config', 'core.excludesFile', str(top.parent / 'mine'))
    (top.parent / 'mine').write_text('scratch.txt\n')
    git(top, 'add', '.gitignore')
    git(top, *ME, 'commit', '-qm', 'ignore', '.gitignore')
    (top / 'pkg/data').mkdir()
    ignored = {'.env', 'data/big.bin', 'a.log', 'in/scratch.txt', '[a] b1.txt'}
    for name in ignored - {'a.log'}:
        (top / 'pkg' / name).write_text('1\n')
    (top / 'pkg/a b1.txt').write_text('not ignored\n')
    agent, _ = ran(top, cfg, step(call('shell', command='echo new >> x.txt; echo 1 > a.log')))
    points = agent.checkpoints
    stored = points._git('ls-tree', '-r', '-z', '--name-only', points.stack[0][0]).stdout.split('\0')
    text = agent.undo_plan() + agent.undo().text()
    agent.close()
    assert 'a b1.txt' in stored and not ignored & set(stored)
    assert 'stays (' not in text and '– kept' not in text and (top / 'pkg/a.log').exists()
