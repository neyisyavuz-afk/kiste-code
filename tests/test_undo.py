"""Undo as the human sees it: named before, a copy kept that the printed command brings back, the Git index included."""
import io
import json
import subprocess

import pytest

from conftest import call, git, step
from kiste_code import cli
from kiste_code.agent import Agent
from kiste_code.model import ScriptedModel
from kiste_code.sandbox import Workspace
from kiste_code.tools import StagedChanges

FIX = dict(path='calc.py', old_string='    return a - b', new_string='    return a + b')
DONE = step(call('finish', summary='done', result='changed'))


def files(repo):
    return {str(p.relative_to(repo)): p.read_bytes() for p in repo.rglob('*')
            if p.is_file() and not {'.git', '__pycache__', '.pytest_cache'} & set(p.parts)}


def staged(repo):
    return subprocess.run(['git', 'diff', '--cached', '--no-renames'], cwd=repo, capture_output=True, text=True).stdout


def ran(repo, cfg, *steps):
    agent = Agent(cfg, ScriptedModel([*steps, DONE, DONE]), repo)
    agent.ask('Fix add in calc.py and everything that depends on it, then show that the tests pass')
    return agent


def test_undo_names_the_files_first_and_the_printed_command_brings_them_back(repo, cfg):
    (repo / '.gitignore').write_text('.env\n')
    (repo / 'old.txt').write_text('old\n')
    git(repo, 'add', '-A')
    git(repo, '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', 'commit', '-qm', 'more')
    before = files(repo)
    # what the human saves in the editor while the command runs cannot be told from the command's own writes
    saved = "printf 'def human(): pass\\n' >> calc.py; echo mine > 'my notes.txt'"
    agent = ran(repo, cfg, step(call('edit_file', **FIX)), step(call('write_file', path='.env', content='A=1\n')),
                step(call('shell', command=f'{saved}; echo a > from_a.txt; rm old.txt')))
    after = files(repo)
    out, answers = io.StringIO(), iter(['/undo', '/exit'])
    cli.chat_loop(agent, None, out=out, reader=lambda: next(answers))
    text = out.getvalue()
    assert files(repo) == before
    plan, done = text.split('Taken back: ')
    assert 'task 1: Fix add in calc.py and everything that depends on it, then s…' in ' '.join(plan.split())
    for line in ('  restore: calc.py\n', '  remove: my notes.txt\n', '  remove: .env\n', '  restore: old.txt\n',
                 'Changed while a command of the task ran: calc.py, from_a.txt, my notes.txt, old.txt.'):
        assert line in plan
    command = done.split('To get it back:\n', 1)[1].splitlines()[0]
    subprocess.run(['bash', '-c', command], cwd=repo.parent, check=True)
    assert files(repo) == after and staged(repo) == ''


@pytest.mark.parametrize('ignored', ['', 'sub.py\n', '.env\nold.env\n'])
@pytest.mark.parametrize('where', ['session', 'shell'])
def test_what_was_brought_back_is_what_the_next_undo_means(repo, cfg, capsys, where, ignored):
    """Undo, the printed command, undo again: the same task twice, never the one before it – also for files git ignores."""
    (repo / '.gitignore').write_text(ignored)
    (repo / 'old.env').write_text('A=1\n')
    first = step(call('edit_file', **FIX))
    second = [step(call('write_file', path='sub.py', content='def sub(a, b):\n    return a - b\n')),
              step(call('edit_file', path='calc.py', old_string='def add(', new_string='def plus(')),
              step(call('write_file', path='.env', content='B=1\n'),
                   call('apply_patch', patch='--- a/old.env\n+++ /dev/null\n@@ -1 +0,0 @@\n-A=1\n'))]
    agent = Agent(cfg, ScriptedModel([first, DONE, DONE, *second, DONE, DONE]), repo)
    agent.ask('Fix add in calc.py')
    fixed = files(repo)
    agent.ask('Add sub.py and rename add')
    both = files(repo)
    assert '.env' in both and 'old.env' not in both
    agent.close()

    def undo():
        if where == 'session':
            return agent.undo().text()
        assert cli.main(['undo', agent.run_dir.name, '--yes', '--state-dir', str(cfg.state_dir)]) == 0
        return capsys.readouterr().out

    text = undo()
    assert files(repo) == fixed
    for _ in range(2):
        subprocess.run(['bash', '-c', text.split('To get it back:\n', 1)[1].splitlines()[0]], check=True)
        assert files(repo) == both
        text = undo()
        assert files(repo) == fixed
    undo()  # not brought back: now the task before it
    assert 'return a - b' in (repo / 'calc.py').read_text() and (repo / 'old.env').read_text() == 'A=1\n'
    note = agent.pending_note if where == 'session' else json.loads((agent.run_dir / 'session.json').read_text())['pending_note']
    assert 'removed sub.py' in note and note.rstrip().endswith('Read the files again before further changes.')


def test_undo_takes_back_what_the_task_staged_and_nothing_else(repo, cfg):
    (repo / 'mine.py').write_text('m = 1\n')
    (repo / 'conftest.py').write_text((repo / 'conftest.py').read_text() + '# staged by the human\n')
    git(repo, 'add', 'mine.py', 'conftest.py')
    (repo / 'conftest.py').write_text((repo / 'conftest.py').read_text() + '# and not staged\n')
    before = staged(repo)
    agent = ran(repo, cfg, step(call('edit_file', **FIX)), step(call('shell', command='echo x >> conftest.py; git mv mine.py other.py; '
                                                                                         'echo 1 > new.py; git add -A')))
    assert 'return a + b' in staged(repo) and 'other.py' in staged(repo)
    outcome = agent.undo()
    agent.close()
    assert staged(repo) == before and outcome.staged == [] and 'Staged in Git' not in outcome.text()
    assert 'staged by the human\n# and not staged\n' in (repo / 'conftest.py').read_text()


def test_undo_leaves_what_the_human_staged_and_names_it_with_a_command_that_works(repo, cfg):
    agent = ran(repo, cfg, step(call('edit_file', **FIX)), step(call('shell', command='git add -A')))
    (repo / 'calc.py').write_text((repo / 'calc.py').read_text() + '# reviewed\n')
    git(repo, 'add', 'calc.py')
    mine = staged(repo)
    outcome = agent.undo()
    agent.close()
    assert staged(repo) == mine and outcome.staged == ['calc.py']
    command = outcome.text().split('unstage: ', 1)[1].splitlines()[0]
    subprocess.run(['bash', '-c', command], cwd=repo, check=True)
    assert staged(repo) == '' and '# reviewed' in (repo / 'calc.py').read_text()


def test_undo_names_the_changes_of_the_human_that_the_task_staged_with_its_own(repo, cfg):
    for name, text in (('noted.txt', 'staged\n'), ('tests/test_calc.py', (repo / 'tests/test_calc.py').read_text() + '# later\n'),
                       ('my notes.txt', 'new\n')):
        (repo / name).write_text(text)
        if name == 'noted.txt':
            git(repo, 'add', name)
    before, kept = staged(repo), files(repo)
    agent = ran(repo, cfg, step(call('edit_file', **FIX)), step(call('shell', command='git add -A')))
    outcome = agent.undo()
    agent.close()
    assert files(repo) == kept and outcome.staged == ['my notes.txt', 'tests/test_calc.py']
    text = outcome.text()
    assert "Staged in Git since the task started, left so (the next commit would contain it): my notes.txt, tests/test_calc.py\n" in text
    subprocess.run(['bash', '-c', text.split('unstage: ', 1)[1].splitlines()[0]], cwd=repo, check=True)
    assert staged(repo) == before and files(repo) == kept


@pytest.mark.parametrize('command', ['git commit -qam "Fix add"', 'git add -A && git reset -q'])
def test_undo_after_a_commit_or_reset_of_the_task_stages_nothing(repo, cfg, command):
    cfg.grants = ['commit']
    git(repo, 'config', 'user.name', 't')
    git(repo, 'config', 'user.email', 't@example.invalid')
    agent = ran(repo, cfg, step(call('edit_file', **FIX)), step(call('shell', command=command)))
    log = subprocess.run(['git', 'log', '--format=%s'], cwd=repo, capture_output=True, text=True).stdout
    assert log.startswith('Fix add\n') == ('commit' in command)
    outcome = agent.undo()
    agent.close()
    assert 'return a - b' in (repo / 'calc.py').read_text() and staged(repo) == '' and outcome.staged == []


def test_a_stored_session_without_the_index_only_names_what_is_staged(repo, cfg):
    agent = ran(repo, cfg, step(call('edit_file', **FIX)), step(call('shell', command='git add -A')))
    del agent.undo_stack[-1][3]['index']  # as stored by 0.5.0
    kept = staged(repo)
    outcome = agent.undo()
    agent.close()
    assert staged(repo) == kept and outcome.staged == ['calc.py']


def test_the_index_of_a_new_repository(tmp_path):
    repo = tmp_path / 'new'
    repo.mkdir()
    git(repo, 'init', '-q')
    (repo / 'a.txt').write_text('a\n')
    git(repo, 'add', 'a.txt')
    state = StagedChanges(Workspace(repo)).at_start()
    assert list(state['staged']) == ['a.txt']


def test_kcode_undo_asks_with_the_same_words(repo, cfg, monkeypatch, capsys):
    agent = ran(repo, cfg, step(call('edit_file', **FIX)), step(call('shell', command='git add calc.py')))
    agent.close()
    assert cli.main(['undo', '--yes', '--repo', str(repo), '--state-dir', cfg.state_dir]) == 0
    out = capsys.readouterr().out
    assert '  restore: calc.py\n' in out and 'Taken back: restored calc.py' in out and 'git -C ' in out and staged(repo) == ''


def undo_with(where, agent, cfg, capsys):
    """The text of an undo in the session (what is shown before it included) or by ``kcode undo``."""
    if where == 'session':
        return f'{agent.undo_plan()}\n{agent.undo().text()}'
    cli.main(['undo', agent.run_dir.name, '--yes', '--state-dir', str(cfg.state_dir)])
    return capsys.readouterr().out


def bring_back(text):
    subprocess.run(['bash', '-c', text.split('To get it back:\n', 1)[1].splitlines()[0]], check=True)


SAVED = step(call('shell', command='echo saved by the human meanwhile >> notes.txt'))


@pytest.mark.parametrize('where', ['session', 'shell'])
@pytest.mark.parametrize('kind', ['submodule', 'nested repository', 'outside the project'])
def test_undo_stores_every_file_before_it_changes_it(repo, cfg, capsys, tmp_path, where, kind):
    other = tmp_path / 'other'
    other.mkdir()
    git(other, 'init', '-q')
    (other / 'x.txt').write_text('x\n')
    (other / 'run me.sh').write_text('echo 1\n')
    git(other, 'add', '-A')
    git(other, '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', 'commit', '-qm', 'other')
    if kind == 'submodule':
        git(repo, '-c', 'protocol.file.allow=always', 'submodule', '--quiet', 'add', str(other), 'sm')
    elif kind == 'nested repository':
        git(tmp_path, 'clone', '-q', str(other), str(repo / 'sm'))
    folder = other if kind == 'outside the project' else repo / 'sm'
    cfg.grants = [f'outside:{other}'] if folder == other else []
    (folder / 'x.txt').write_text('x\r\nnot committed by the human\n')
    (folder / 'run me.sh').chmod(0o755)
    (repo / 'notes.txt').write_text('of the human\n')

    def state():
        return files(repo), files(folder), {p.name: p.stat().st_mode & 0o111 for p in folder.iterdir()}
    before = state()
    name = str(folder) if folder == other else 'sm'
    agent = ran(repo, cfg, SAVED, step(call('write_file', path=f'{name}/x.txt', content='by the task\n')),
                step(call('write_file', path=f'{name}/run me.sh', content='echo 2\n')), step(call('write_file', path=f'{name}/new.txt', content='n\n')))
    agent.close()
    after = state()
    assert len(after[1]) == 3
    for _ in range(2):
        text = undo_with(where, agent, cfg, capsys)
        assert state() == before and 'ERROR' not in text and 'no copy' not in text
        bring_back(text)
        assert state() == after


def test_undo_does_not_promise_what_a_command_changed_in_a_nested_repository(repo, cfg):
    (repo / 'sm').mkdir()
    (repo / 'sm/x.txt').write_text('x\n')
    git(repo / 'sm', 'init', '-q')
    git(repo / 'sm', 'add', '-A')
    git(repo / 'sm', '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', 'commit', '-qm', 'nested')
    agent = ran(repo, cfg, step(call('shell', command='echo y >> sm/x.txt; echo z >> calc.py; git add -A')))
    plan, text = agent.undo_plan(), agent.undo().text()
    agent.close()
    assert 'Changed while a command of the task ran: calc.py. What' in plan and 'Taken back: restored calc.py' in text
    assert (repo / 'sm/x.txt').read_text() == 'x\ny\n'


def test_the_state_before_an_undo_comes_back_byte_for_byte(repo, cfg, monkeypatch, tmp_path):
    (tmp_path / 'gitconfig').write_text('[core]\n\tautocrlf = true\n')
    monkeypatch.setenv('GIT_CONFIG_GLOBAL', str(tmp_path / 'gitconfig'))
    (repo / '.gitattributes').write_text('*.txt text eol=crlf\n*.c ident\n')
    contents = {'unix.txt': b'a\nb\n', 'dos.txt': b'a\r\nb\r\n', 'mixed.md': b'a\r\nb\n', 'plain.md': b'a\n', 'id.c': b'/* $Id$ */\n'}
    for name, data in contents.items():
        (repo / name).write_bytes(data)
    more = '; '.join(f'echo task >> {name}' for name in contents)
    agent = ran(repo, cfg, step(call('shell', command=more)))
    after = files(repo)
    for _ in range(2):
        text = agent.undo().text()
        assert {name: files(repo)[name] for name in contents} == contents
        bring_back(text)
        assert files(repo) == after
    agent.close()


@pytest.mark.parametrize('where', ['session', 'shell'])
def test_undo_leaves_a_file_alone_whose_folder_became_a_link(repo, cfg, capsys, where):
    (repo / 'lib').mkdir()
    (repo / 'lib/a.txt').write_text('a\n')
    (repo / 'notes.txt').write_text('of the human\n')
    git(repo, 'add', '-A')
    git(repo, '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', 'commit', '-qm', 'more')
    agent = ran(repo, cfg, SAVED, step(call('write_file', path='lib/a.txt', content='by the task\n')),
                step(call('write_file', path='lib/new.txt', content='n\n')))
    agent.close()
    (repo / 'lib').rename(repo / 'real')
    (repo / 'lib').symlink_to('real')
    (repo / 'real/new.txt').unlink()
    after = files(repo)
    text = undo_with(where, agent, cfg, capsys)
    assert files(repo) == {**after, 'notes.txt': b'of the human\n'} and (repo / 'lib').is_symlink()
    for name in ('lib/a.txt', 'lib/new.txt'):
        assert f'  stays (cannot be stored first: its folder is a link now): {name}\n' in text
        assert f'ERROR, not reverted: {name} (cannot be stored first: its folder is a link now)' in text
    bring_back(text)
    assert files(repo) == after and (repo / 'lib').is_symlink()
    assert 'restored notes.txt' in undo_with(where, agent, cfg, capsys)  # the same task again


@pytest.mark.parametrize('where', ['session', 'shell'])
def test_a_folder_that_becomes_a_link_after_the_undo(repo, cfg, capsys, where):
    (repo / 'lib').mkdir()
    (repo / 'lib/a.txt').write_text('a\n')
    agent = Agent(cfg, ScriptedModel([step(call('edit_file', **FIX)), DONE, DONE,
                                      step(call('write_file', path='lib/a.txt', content='by the task\n')), DONE, DONE]), repo)
    agent.ask('Fix add in calc.py')
    agent.ask('Write the text')
    agent.close()
    assert 'restored lib/a.txt' in undo_with(where, agent, cfg, capsys)
    (repo / 'lib').rename(repo / 'real')
    (repo / 'lib').symlink_to('real')
    assert 'Taken back: restored calc.py' in undo_with(where, agent, cfg, capsys)
    assert (repo / 'real/a.txt').read_text() == 'a\n' and (repo / 'lib').is_symlink()


EDIT = step(call('edit_file', path='x.txt', old_string='two', new_string='three'))


def with_a_text(repo, *more):
    (repo / 'x.txt').write_text('one\ntwo\n')
    for command in more:
        subprocess.run(['bash', '-c', command], cwd=repo, check=True)
    git(repo, 'add', '-A')
    git(repo, '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', 'commit', '-qm', 'more')


@pytest.mark.parametrize('where', ['session', 'shell'])
@pytest.mark.parametrize('steps', [
    ['rm x.txt; mkdir x.txt; echo a > x.txt/a'], ['mkdir t; mv x.txt t/x.txt; mv t x.txt'], [EDIT, 'rm x.txt; mkdir -p x.txt/b; echo a > x.txt/b/a'],
    ['mkdir conf.d; mv x.txt conf.d/x.txt; ln -s conf.d x.txt'], ['rm x.txt', 'mkdir x.txt; echo a > x.txt/a'],
    ['rm x.txt; ln -s calc.py x.txt', 'rm x.txt; mkdir x.txt; echo a > x.txt/a'], ['ln -sf calc.py x.txt', 'mkdir conf.d; touch conf.d/b; ln -sfn conf.d x.txt']])
def test_a_file_comes_back_that_a_folder_or_a_link_to_one_replaced(repo, cfg, capsys, where, steps):
    with_a_text(repo)
    before = files(repo)
    agent = ran(repo, cfg, *(step(call('shell', command=one)) if isinstance(one, str) else one for one in steps))
    agent.close()
    after, link = files(repo), (repo / 'x.txt').is_symlink()
    assert (repo / 'x.txt').is_dir()
    for _ in range(2):
        text = undo_with(where, agent, cfg, capsys)
        assert files(repo) == before and 'restored x.txt' in text and 'ERROR' not in text and 'not written by the task' not in text
        command = text.split('To get it back:\n', 1)[1].splitlines()[0]
        back = subprocess.run(['bash', '-c', command], capture_output=True, text=True)
        assert (back.returncode, back.stderr) == (0, '') and files(repo) == after and (repo / 'x.txt').is_symlink() == link


def test_undo_clears_no_folder_with_other_files_in_it_and_an_empty_one(repo, cfg):
    with_a_text(repo)
    agent = ran(repo, cfg, step(call('shell', command='rm x.txt; mkdir x.txt; echo a > x.txt/a')))
    (repo / 'x.txt/mine').write_text('of the human\n')
    assert 'ERROR, not reverted: x.txt (' in agent.undo().text() and (repo / 'x.txt/mine').read_text() == 'of the human\n'
    (repo / 'x.txt/mine').unlink()
    assert agent.undo().ok and (repo / 'x.txt').read_text() == 'one\ntwo\n'
    agent.close()


def test_undo_leaves_a_link_to_a_folder_as_it_is(repo, cfg):
    with_a_text(repo, 'mkdir v1 v2; touch v1/a v2/a; ln -s v1 current')
    agent = ran(repo, cfg, step(call('shell', command='ln -sfn v2 current; echo three >> x.txt')))
    assert 'stays (not written by the task): current' in agent.undo_plan()
    assert agent.undo().ok and (repo / 'current').is_symlink() and (repo / 'x.txt').read_text() == 'one\ntwo\n'
    agent.close()


def test_undo_changes_nothing_when_the_state_before_it_cannot_be_stored(repo, cfg, monkeypatch):
    agent = ran(repo, cfg, step(call('edit_file', **FIX)))
    after = files(repo)

    def full(*args, **kwargs):
        raise RuntimeError('checkpoint git write-tree: no space left')
    monkeypatch.setattr(agent.checkpoints, 'snapshot', full)
    outcome = agent.undo()
    agent.close()
    assert files(repo) == after and 'ERROR, not reverted: everything (checkpoint git write-tree: no space left)' in outcome.text()
    monkeypatch.undo()
    assert agent.undo().ok


@pytest.mark.parametrize('where', ['session', 'shell'])
def test_undo_names_what_a_task_staged_that_changed_no_file(repo, cfg, capsys, where):
    (repo / 'mine.txt').write_text('of the human\n')
    agent = ran(repo, cfg, step(call('shell', command='git add -A')))
    agent.close()
    if where == 'session':
        assert agent.undo_plan() == ''
        out = io.StringIO()
        cli.chat_loop(agent, None, out=out, reader=iter(['/undo', '/exit']).__next__)
        text = out.getvalue()
    else:
        text = undo_with(where, agent, cfg, capsys)
    assert 'Nothing to take back' in text and 'left so (the next commit would contain it): mine.txt\n  unstage: git restore --staged -- mine.txt' in text
    assert 'mine.txt' in staged(repo)
