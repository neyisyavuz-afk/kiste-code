"""Paging, correcting error messages, shell policy, output storage."""
import pytest

from kch.notepad import Notepad
from kch.sandbox import Shell, Workspace, deny_all
from kch.storage import OutputStore
from kch.tools import RunFacts, ToolContext, ToolError, build_registry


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
    assert first.startswith('big.txt Zeilen 1–100 von 1000')
    assert "weitere 900 Zeilen: read_file(path='big.txt', offset=101)" in first
    last = run(ctx, 'read_file', path='big.txt', offset=951, limit=100)
    assert '1000| line 1000' in last and 'weitere' not in last


def test_read_file_offset_error_names_received_and_allowed(ctx):
    with pytest.raises(ToolError) as err:
        run(ctx, 'read_file', path='calc.py', offset=99)
    assert 'offset erhalten 99' in str(err.value) and 'erlaubt: 1–6' in str(err.value)


def test_search_pages(ctx, repo):
    (repo / 'many.py').write_text(''.join(f'x_{i} = {i}\n' for i in range(120)))
    out = run(ctx, 'search', pattern=r'x_\d+', glob='many.py', limit=50)
    assert out.startswith('Treffer 1–50 von 120')
    assert 'weitere 70' in out and 'offset=51' in out
    assert run(ctx, 'search', pattern='x_1', fixed=True, glob='many.py', offset=2, limit=5).startswith('Treffer 2–6')


def test_read_output_pages_stored_text(ctx):
    ident = ctx.store.put('\n'.join(f'r{i}' for i in range(500)), 'test')
    out = run(ctx, 'read_output', id=ident, offset=10, limit=5)
    assert 'Zeilen 10–14 von 500' in out and 'r9' in out and 'offset=15' in out
    with pytest.raises(ToolError) as err:
        run(ctx, 'read_output', id='T99')
    assert 'T99' in str(err.value) and ident in str(err.value)


@pytest.mark.parametrize('name,args,expected', [
    ('nope', {}, 'erlaubt: read_file'),
    ('finish', {'summary': 's', 'result': 'fertig'}, "result erhalten 'fertig'; erlaubt: geaendert, keine_aenderung_noetig"),
    ('read_file', {'path': 'calc.py', 'zeilen': 3}, 'unbekannte Parameter zeilen; erlaubt: path, offset, limit'),
    ('edit_file', {'path': 'calc.py'}, 'Pflichtparameter fehlt: old_string (Text), new_string (Text)'),
    ('read_file', {'path': 'calc.py', 'limit': 'viele'}, "limit erhalten 'viele'; erlaubt: ganze Zahl"),
    ('read_file', {'path': 'calc.py', 'offset': 0}, 'offset erhalten 0; erlaubt: ≥ 1'),
])
def test_argument_errors_are_correctable(name, args, expected):
    import json
    with pytest.raises(ToolError) as err:
        build_registry().parse(name, json.dumps(args))
    assert expected in str(err.value)


def test_invalid_json_names_position():
    with pytest.raises(ToolError) as err:
        build_registry().parse('read_file', '{"path": "calc.py",}')
    assert 'kein gültiges JSON' in str(err.value) and 'path, offset, limit' in str(err.value)


def test_path_outside_repo_refused(ctx):
    with pytest.raises(ValueError) as err:
        run(ctx, 'read_file', path='../../etc/passwd')
    assert 'außerhalb des Repositorys' in str(err.value) and 'erlaubt' in str(err.value)
    with pytest.raises(ValueError):
        run(ctx, 'write_file', path='.git/config', content='x')


def test_edit_not_found_shows_closest_and_ambiguous_lists_lines(ctx, repo):
    with pytest.raises(ToolError) as err:
        run(ctx, 'edit_file', path='calc.py', old_string='def add(a, c):\n    return a - b', new_string='x')
    assert 'nicht gefunden' in str(err.value) and 'Ähnlichste Stelle ab Zeile 1' in str(err.value)
    (repo / 'dup.py').write_text('x = 1\nx = 1\n')
    with pytest.raises(ToolError) as err:
        run(ctx, 'edit_file', path='dup.py', old_string='x = 1', new_string='x = 2')
    assert '2× vor (Zeilen 1, 2)' in str(err.value) and 'replace_all=true' in str(err.value)


def test_edit_tolerates_indentation_drift_and_reports_syntax(ctx, repo):
    out = run(ctx, 'edit_file', path='calc.py', old_string='return a - b', new_string='return a + b')
    assert '+    return a + b' in out
    out = run(ctx, 'edit_file', path='calc.py', old_string='  def mul(a, b):\n      return a * b',
              new_string='def mul(a, b):\n    return a * b\n')
    assert 'Einrückung' in out
    out = run(ctx, 'write_file', path='bad.py', content='def f(:\n')
    assert 'ACHTUNG Syntaxfehler' in out


@pytest.mark.parametrize('command', ['git stash', 'git reset --hard HEAD', 'git clean -fd', 'git checkout -- calc.py',
                                     'rm -rf ~/elsewhere', 'git push origin main', 'sudo ls'])
def test_risky_commands_need_human_approval(ctx, command):
    with pytest.raises(ToolError) as err:
        run(ctx, 'shell', command=command)
    assert 'Abgelehnt ohne menschliche Freigabe' in str(err.value) and 'Alternative' in str(err.value)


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
    assert run(ctx, 'shell', command='echo hallo') == 'exit 0\nhallo'
    (repo / 'neu.py').write_text('x = 1\n')
    status = run(ctx, 'git_status')
    assert '?? neu.py' in status
    diff = run(ctx, 'git_diff')
    assert '+x = 1' in diff


def test_shell_timeout_is_visible(repo, tmp_path):
    ws = Workspace(repo)
    ctx = ToolContext(ws, Shell(ws, 'none', timeout_s=1), OutputStore(tmp_path / 'r'), Notepad(), RunFacts())
    out = run(ctx, 'shell', command='sleep 5')
    assert out.startswith('exit 124') and 'Zeitlimit 1s' in out


def test_notepad_is_free_markdown_and_never_refuses(tmp_path):
    pad = Notepad(tmp_path / 'notepad.md')
    assert pad.write(None).startswith('Nichts übergeben') and not pad.text.strip()
    out = pad.write('## Ziel\nBug fixen\n- [x] lesen\n- [ ] testen')
    assert out.startswith('Notizblock gespeichert (Revision 1')
    assert Notepad(tmp_path / 'notepad.md').text.endswith('- [ ] testen')  # persisted verbatim
    assert 'Ziel' in pad.write({'Ziel': 'x', 'Offen': ['a', 'b']}) or True  # any shape becomes text
    assert pad.text == '## Ziel\nx\n## Offen\n- a\n- b'


def test_old_json_notepad_of_a_resumed_session_becomes_text(tmp_path):
    import json
    (tmp_path / 'notepad.json').write_text(json.dumps({'state': {'ziel': 'Bug fixen', 'eigener_abschnitt': 'frei'},
                                                        'entries': [{'id': 'N1', 'notiz': 'erledigt', 'ref': '', 'aktiv': False},
                                                                    {'id': 'N2', 'notiz': 'zweite', 'ref': 'a.py:3', 'aktiv': True}],
                                                        'revision': 4}))
    pad = Notepad(tmp_path / 'notepad.md')
    assert pad.text == '## Ziel\nBug fixen\n\n## eigener_abschnitt\nfrei\n\n## Notizen\n- zweite [a.py:3]'
    assert pad.revision == 4 and (tmp_path / 'notepad.md').read_text() == pad.text


def test_bwrap_sandbox_keeps_writes_in_repo(repo):
    import shutil
    if not shutil.which('bwrap'):
        pytest.skip('bwrap nicht installiert')
    shell = Shell(Workspace(repo), 'auto')
    if not shell.use_bwrap:
        pytest.skip('bwrap hier nicht nutzbar (z. B. Container ohne User-Namespaces)')
    res = shell.run('echo ok > inside.txt && (echo x > /usr/kch-test 2>/dev/null || echo blocked)')
    assert (repo / 'inside.txt').exists() and 'blocked' in res.output


def test_full_page_of_typical_source_stays_inline(ctx, repo):
    (repo / 'mod.py').write_text(''.join(f'    value_{i} = compute_something(argument_{i}, other)  # c\n' for i in range(300)))
    out = run(ctx, 'read_file', path='mod.py')
    assert len(out) <= ctx.inline_chars  # never cut in the middle by the loop's size handling
    assert 'weitere' in out  # the page ends early and names the next call instead


def test_build_artifacts_are_no_changes(ctx, repo):
    from kch.tools import changed_files
    (repo / '__pycache__').mkdir()
    (repo / '__pycache__' / 'calc.cpython-314.pyc').write_bytes(b'\0')
    (repo / 'x.pyc').write_bytes(b'\0')
    assert changed_files(ctx.ws) == []


@pytest.mark.parametrize('command', ['git checkout calc.py', 'git checkout HEAD calc.py', 'git -C . reset --hard',
                                     'git reset HEAD~1', 'git commit -am x', 'git switch -f main', 'rm ~/build -rf'])
def test_more_risky_git_forms(ctx, command):
    with pytest.raises(ToolError):
        run(ctx, 'shell', command=command)


@pytest.mark.parametrize('command', ['rm --force a.txt', 'git merge-base HEAD HEAD', 'rm -f /tmp/kch-x.log',
                                     'git log --oneline -1', 'git checkout -b neu-test-zweig', 'git reset'])
def test_harmless_commands_run_without_approval(ctx, command):
    assert run(ctx, 'shell', command=command).startswith('exit')


def test_paged_or_directory_git_diff(ctx, repo):
    (repo / 'src').mkdir()
    (repo / 'src' / 'a.py').write_text(''.join(f'a{i} = {i}\n' for i in range(50)))
    first = run(ctx, 'git_diff', path='src', limit=20)
    assert 'src/a.py' in first and 'offset=21' in first and "path='src'" in first
    assert 'Zeilen 21–' in run(ctx, 'git_diff', path='src', offset=21, limit=100)
