"""Snapshots and undo stay inside the project."""
import os
import subprocess

import pytest

from kiste_code.checkpoints import Checkpoints

IDENT = '-c user.name=t -c user.email=t@example.invalid'


@pytest.fixture
def project(tmp_path):
    repo = tmp_path / 'repo'
    repo.mkdir()
    (repo / 'a.txt').write_text('one\n')
    host(f'git init -q -b main . && git add -A && git {IDENT} commit -qm start', repo)
    return repo


def host(command, folder):
    subprocess.run(['bash', '-c', command], cwd=folder, check=True, capture_output=True, env=dict(os.environ, GIT_CONFIG_GLOBAL='/dev/null'))


def test_a_snapshot_runs_no_program_of_a_nested_repository(project, tmp_path):
    mark, points = tmp_path / 'mark', Checkpoints(project, tmp_path / 'points')
    host(f'git init -q sub && cd sub && echo x > f.txt && git add -A && git {IDENT} commit -qm s', project)
    first = points.snapshot('before')
    host(f'git config filter.x.clean "touch {mark}; cat" && echo "*.txt filter=x" > .gitattributes && echo y > f.txt', project / 'sub')
    (project / 'a.txt').write_text('two\n')
    points.snapshot('after')
    assert points.changes_since(first) == [('M', 'a.txt')] and not mark.exists()


def test_undo_never_writes_through_a_folder_that_became_a_link(project, tmp_path):
    other = tmp_path / 'other'
    other.mkdir()
    (project / 'src').symlink_to(other)
    with pytest.raises(RuntimeError, match='out of the project'):
        Checkpoints(project, tmp_path / 'points')._write('src/a.py', b'x')
    assert not (other / 'a.py').exists()


def test_a_store_of_an_older_version_gives_back_what_it_got(project, tmp_path, monkeypatch):
    """What it holds went through the line-end rules and filters of the project, so everything goes that way there."""
    (tmp_path / 'config').write_text('[filter "swap"]\n\tclean = tr a-z b-za\n\tsmudge = tr b-za a-z\n')
    monkeypatch.setenv('GIT_CONFIG_GLOBAL', str(tmp_path / 'config'))
    (project / '.gitattributes').write_text('*.txt text=auto eol=crlf\n*.sec filter=swap\n')
    contents = {'a.txt': b'one\r\ntwo\r\n', 'b.sec': b'hello\n', 'c.md': b'one\r\ntwo\n'}

    def write(change=lambda data: data):
        for name, data in contents.items():
            (project / name).write_bytes(change(data))

    def points():
        return Checkpoints(project, tmp_path / 'points')
    write()
    store = str(points().git_dir)
    subprocess.run(['git', 'init', '-q', '--bare', store], check=True)
    old = subprocess.run(['bash', '-c', f'git add -A && git {IDENT} commit-tree -m old $(git write-tree)'], cwd=project, check=True, capture_output=True, text=True,
                         env=dict(os.environ, GIT_DIR=store, GIT_WORK_TREE=str(project), GIT_INDEX_FILE=f'{store}/kcode-index')).stdout.strip()
    write(lambda data: data + b'later\n')
    points().snapshot('after the update')
    points().restore(old)
    assert {name: (project / name).read_bytes() for name in contents} == contents
    contents[str(tmp_path / 'outside.sec')] = b'hello\n'
    write()
    new = points().snapshot('before an undo', contents)
    write(lambda data: b'undone\n')
    subprocess.run(['bash', '-c', points().way_back(new, contents)], check=True)
    assert {name: (project / name).read_bytes() for name in contents} == contents
