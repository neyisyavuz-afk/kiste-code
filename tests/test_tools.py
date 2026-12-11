"""Paging, correcting error messages, shell policy, output storage."""
import pytest

from kiste_code.notepad import Notepad
from kiste_code.sandbox import Shell, Workspace, deny_all
from kiste_code.storage import OutputStore
from kiste_code.tools import RunFacts, ToolContext, ToolError, build_registry


@pytest.fixture
def ctx(repo, tmp_path):
    ws = Workspace(repo)
    return ToolContext(ws, Shell(ws, 'none'), OutputStore(tmp_path / 'run'), Notepad(tmp_path / 'n.json'),
                       RunFacts(), inline_chars=12000)


def run(ctx, name, **args):
    import json
    tool, clean = build_registry().parse(name, json.dumps(args))
    return tool.handler(ctx, clean)


def test_read_file_pages_and_names_next_call(ctx, repo):
    (repo / 'big.txt').write_text('\n'.join(f'line {i}' for i in range(1, 1001)) + '\n')
    first = run(ctx, 'read_file', path='big.txt', limit=100)
    assert first.startswith('big.txt lines 1–100 of 1000')
    assert "900 more lines: read_file(path='big.txt', offset=101)" in first
    last = run(ctx, 'read_file', path='big.txt', offset=951, limit=100)
    assert '1000| line 1000' in last and 'more lines' not in last


def test_read_file_offset_error_names_received_and_allowed(ctx):
    with pytest.raises(ToolError) as err:
        run(ctx, 'read_file', path='calc.py', offset=99)
    assert 'offset got 99' in str(err.value) and 'allowed: 1–6' in str(err.value)


def test_search_pages(ctx, repo):
    (repo / 'many.py').write_text(''.join(f'x_{i} = {i}\n' for i in range(120)))
    out = run(ctx, 'search', pattern=r'x_\d+', glob='many.py', limit=50)
    assert out.startswith('Hits 1–50 of 120')
    assert '70 more' in out and 'offset=51' in out
    assert run(ctx, 'search', pattern='x_1', fixed=True, glob='many.py', offset=2, limit=5).startswith('Hits 2–6')


def test_read_output_pages_stored_text(ctx):
    ident = ctx.store.put('\n'.join(f'r{i}' for i in range(500)), 'test')
    out = run(ctx, 'read_output', id=ident, offset=10, limit=5)
    assert 'lines 10–14 of 500' in out and 'r9' in out and 'offset=15' in out
    with pytest.raises(ToolError) as err:
        run(ctx, 'read_output', id='T99')
    assert 'T99' in str(err.value) and ident in str(err.value)


@pytest.mark.parametrize('name,args,expected', [
    ('nope', {}, 'allowed: read_file'),
    ('finish', {'summary': 's', 'result': 'done'}, "result got 'done'; allowed: geaendert, keine_aenderung_noetig"),
    ('read_file', {'path': 'calc.py', 'lines': 3}, 'unknown parameters lines; allowed: path, offset, limit'),
    ('edit_file', {'path': 'calc.py'}, 'required parameter missing: old_string (text), new_string (text)'),
    ('read_file', {'path': 'calc.py', 'limit': 'many'}, "limit got 'many'; allowed: integer"),
    ('read_file', {'path': 'calc.py', 'offset': 0}, 'offset got 0; allowed: ≥ 1'),
])
def test_argument_errors_are_correctable(name, args, expected):
    import json
    with pytest.raises(ToolError) as err:
        build_registry().parse(name, json.dumps(args))
    assert expected in str(err.value)


def test_invalid_json_names_position():
    with pytest.raises(ToolError) as err:
        build_registry().parse('read_file', '{"path": "calc.py",}')
    assert 'not valid JSON' in str(err.value) and 'path, offset, limit' in str(err.value)


def test_path_outside_repo_refused(ctx):
    with pytest.raises(ValueError) as err:
        run(ctx, 'read_file', path='../../etc/passwd')
    assert 'outside the repository' in str(err.value) and 'allowed' in str(err.value)
    with pytest.raises(ValueError):
        run(ctx, 'write_file', path='.git/config', content='x')


def test_edit_not_found_shows_closest_and_ambiguous_lists_lines(ctx, repo):
    with pytest.raises(ToolError) as err:
        run(ctx, 'edit_file', path='calc.py', old_string='def add(a, c):\n    return a - b', new_string='x')
    assert 'not found' in str(err.value) and 'Closest match from line 1' in str(err.value)
    (repo / 'dup.py').write_text('x = 1\nx = 1\n')
    with pytest.raises(ToolError) as err:
        run(ctx, 'edit_file', path='dup.py', old_string='x = 1', new_string='x = 2')
    assert 'occurs 2× (lines 1, 2)' in str(err.value) and 'replace_all=true' in str(err.value)


def test_edit_tolerates_indentation_drift_and_reports_syntax(ctx, repo):
    out = run(ctx, 'edit_file', path='calc.py', old_string='return a - b', new_string='return a + b')
    assert '+    return a + b' in out
    out = run(ctx, 'edit_file', path='calc.py', old_string='  def mul(a, b):\n      return a * b',
              new_string='def mul(a, b):\n    return a * b\n')
    assert 'indentation' in out
    out = run(ctx, 'write_file', path='bad.py', content='def f(:\n')
    assert 'WARNING syntax error' in out


@pytest.mark.parametrize('command', ['git stash', 'git reset --hard HEAD', 'git clean -fd', 'git checkout -- calc.py',
                                     'rm -rf ~/elsewhere', 'git push origin main', 'sudo ls'])
def test_risky_commands_need_human_approval(ctx, command):
    with pytest.raises(ToolError) as err:
        run(ctx, 'shell', command=command)
    assert 'Refused without human approval' in str(err.value) and 'Alternative' in str(err.value)


def test_approved_command_runs(repo, tmp_path):
    asked = []
    ws = Workspace(repo)
    shell = Shell(ws, 'none', approver=lambda c, r: asked.append(c) or True)
    ctx = ToolContext(ws, shell, OutputStore(tmp_path / 'r'), Notepad(), RunFacts())
    assert run(ctx, 'shell', command='git stash list').startswith('exit 0')  # read-only stash list: no approval
    assert not asked
    assert run(ctx, 'shell', command='git stash').startswith('exit')
    assert asked == ['git stash']


def test_shell_and_git_tools(ctx, repo):
    assert run(ctx, 'shell', command='echo hello') == 'exit 0\nhello'
    (repo / 'new.py').write_text('x = 1\n')
    status = run(ctx, 'git_status')
    assert '?? new.py' in status
    diff = run(ctx, 'git_diff')
    assert '+x = 1' in diff


def test_shell_timeout_is_visible(repo, tmp_path):
    ws = Workspace(repo)
    ctx = ToolContext(ws, Shell(ws, 'none', timeout_s=1), OutputStore(tmp_path / 'r'), Notepad(), RunFacts())
    out = run(ctx, 'shell', command='sleep 5')
    assert out.startswith('exit 124') and 'time limit 1s' in out


def test_notepad_is_free_markdown_and_never_refuses(tmp_path):
    pad = Notepad(tmp_path / 'notepad.md')
    assert pad.write(None).startswith('Nothing passed') and not pad.text.strip()
    out = pad.write('## Goal\nFix bug\n- [x] read\n- [ ] test')
    assert out.startswith('Notepad saved (revision 1')
    assert Notepad(tmp_path / 'notepad.md').text.endswith('- [ ] test')  # persisted verbatim
    assert 'Goal' in pad.write({'Goal': 'x', 'Open': ['a', 'b']}) or True  # any shape becomes text
    assert pad.text == '## Goal\nx\n## Open\n- a\n- b'


def test_old_json_notepad_of_a_resumed_session_becomes_text(tmp_path):
    import json
    (tmp_path / 'notepad.json').write_text(json.dumps({'state': {'ziel': 'fix bug', 'eigener_abschnitt': 'free'},
                                                        'entries': [{'id': 'N1', 'notiz': 'done', 'ref': '', 'aktiv': False},
                                                                    {'id': 'N2', 'notiz': 'second', 'ref': 'a.py:3', 'aktiv': True}],
                                                        'revision': 4}))
    pad = Notepad(tmp_path / 'notepad.md')
    assert pad.text == '## Goal\nfix bug\n\n## eigener_abschnitt\nfree\n\n## Notes\n- second [a.py:3]'
    assert pad.revision == 4 and (tmp_path / 'notepad.md').read_text() == pad.text


def test_bwrap_sandbox_keeps_writes_in_repo(repo):
    import shutil
    if not shutil.which('bwrap'):
        pytest.skip('bwrap not installed')
    shell = Shell(Workspace(repo), 'auto')
    if not shell.use_bwrap:
        pytest.skip('bwrap not usable here (e.g. a container without user namespaces)')
    res = shell.run('echo ok > inside.txt && (echo x > /usr/kcode-test 2>/dev/null || echo blocked)')
    assert (repo / 'inside.txt').exists() and 'blocked' in res.output


def test_full_page_of_typical_source_stays_inline(ctx, repo):
    (repo / 'mod.py').write_text(''.join(f'    value_{i} = compute_something(argument_{i}, other)  # c\n' for i in range(300)))
    out = run(ctx, 'read_file', path='mod.py')
    assert len(out) <= ctx.inline_chars  # never cut in the middle by the loop's size handling
    assert 'more' in out  # the page ends early and names the next call instead


def test_build_artifacts_are_no_changes(ctx, repo):
    from kiste_code.tools import changed_files
    (repo / '__pycache__').mkdir()
    (repo / '__pycache__' / 'calc.cpython-314.pyc').write_bytes(b'\0')
    (repo / 'x.pyc').write_bytes(b'\0')
    assert changed_files(ctx.ws) == []


@pytest.mark.parametrize('command', ['git checkout calc.py', 'git checkout HEAD calc.py', 'git -C . reset --hard',
                                     'git reset HEAD~1', 'git commit -am x', 'git switch -f main', 'rm ~/build -rf'])
def test_more_risky_git_forms(ctx, command):
    with pytest.raises(ToolError):
        run(ctx, 'shell', command=command)


@pytest.mark.parametrize('command', ['rm --force a.txt', 'git merge-base HEAD HEAD', 'rm -f /tmp/kcode-x.log',
                                     'git log --oneline -1', 'git checkout -b new-test-branch', 'git reset'])
def test_harmless_commands_run_without_approval(ctx, command):
    assert run(ctx, 'shell', command=command).startswith('exit')


def test_paged_or_directory_git_diff(ctx, repo):
    (repo / 'src').mkdir()
    (repo / 'src' / 'a.py').write_text(''.join(f'a{i} = {i}\n' for i in range(50)))
    first = run(ctx, 'git_diff', path='src', limit=20)
    assert 'src/a.py' in first and 'offset=21' in first and "path='src'" in first
    assert 'lines 21–' in run(ctx, 'git_diff', path='src', offset=21, limit=100)
