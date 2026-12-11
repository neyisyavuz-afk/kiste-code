"""glob, multi_edit, apply_patch, outline, diagnostics, git history, run_tests select, write guard."""
import json
import shutil

import pytest

from kch.config import Config
from kch.finalcheck import run_checks
from kch.notepad import Notepad
from kch.sandbox import Shell, Workspace
from kch.storage import OutputStore
from kch.tools import RunFacts, ToolContext, ToolError, build_registry, take_snapshot, with_selection

from conftest import PYTEST, git


@pytest.fixture
def ctx(repo, tmp_path):
    ws = Workspace(repo)
    return ToolContext(ws, Shell(ws, 'none'), OutputStore(tmp_path / 'run'), Notepad(tmp_path / 'n.json'),
                       RunFacts(), inline_chars=12000, cfg=Config(sandbox='none'))


def run(ctx, name, **args):
    tool, clean = build_registry(ctx.cfg).parse(name, json.dumps(args))
    return tool.handler(ctx, clean)


def test_glob_respects_gitignore_and_double_star(ctx, repo):
    (repo / '.gitignore').write_text('build/\n')
    (repo / 'build').mkdir()
    (repo / 'build' / 'out.py').write_text('x = 1\n')
    (repo / 'src' / 'pkg').mkdir(parents=True)
    (repo / 'src' / 'pkg' / 'mod.py').write_text('y = 2\n')
    out = run(ctx, 'glob', pattern='*.py')
    assert 'src/pkg/mod.py' in out and 'calc.py' in out and 'build/out.py' not in out
    assert run(ctx, 'glob', pattern='src/**/*.py').endswith('src/pkg/mod.py')
    assert 'tests/test_calc.py' in run(ctx, 'glob', pattern='**/test_*.py')
    assert 'build/out.py' in run(ctx, 'glob', pattern='*.py', include_ignored=True)
    assert run(ctx, 'glob', pattern='*.{py,md}', path='src').endswith('src/pkg/mod.py')
    assert 'Keine Dateien' in run(ctx, 'glob', pattern='*.rs')


def test_multi_edit_is_all_or_nothing(ctx, repo):
    run(ctx, 'read_file', path='calc.py')
    with pytest.raises(ToolError) as err:
        run(ctx, 'multi_edit', path='calc.py', edits=[{'old_string': 'a - b', 'new_string': 'a + b'},
                                                      {'old_string': 'gibt es nicht', 'new_string': 'x'}])
    assert 'Eintrag 2' in str(err.value) and 'keine der 2 Änderungen' in str(err.value)
    assert 'a - b' in (repo / 'calc.py').read_text()
    out = run(ctx, 'multi_edit', path='calc.py', edits=[{'old_string': 'a - b', 'new_string': 'a + b'},
                                                        {'old_string': 'a * b', 'new_string': 'b * a'}])
    assert '2 Änderungen' in out and '+    return b * a' in out
    assert 'a + b' in (repo / 'calc.py').read_text()


def test_apply_patch_multi_file_with_wrong_line_numbers(ctx, repo):
    patch = '''--- a/calc.py
+++ b/calc.py
@@ -40,2 +40,2 @@
 def add(a, b):
-    return a - b
+    return a + b
--- /dev/null
+++ b/notes/neu.md
@@ -0,0 +1,2 @@
+# Neu
+Zeile
'''
    out = run(ctx, 'apply_patch', patch=patch)
    assert 'Patch angewendet auf 2 Datei(en)' in out
    assert 'return a + b' in (repo / 'calc.py').read_text()
    assert (repo / 'notes' / 'neu.md').read_text() == '# Neu\nZeile\n'


def test_apply_patch_failure_writes_nothing(ctx, repo):
    patch = '''--- a/calc.py
+++ b/calc.py
@@ -1,2 +1,2 @@
 def add(a, b):
-    return a - b
+    return a + b
--- a/tests/test_calc.py
+++ b/tests/test_calc.py
@@ -1,1 +1,1 @@
-from calc import nichts
+from calc import add
'''
    with pytest.raises(ToolError) as err:
        run(ctx, 'apply_patch', patch=patch)
    assert 'Hunk 1 in tests/test_calc.py passt nicht' in str(err.value)
    assert 'a - b' in (repo / 'calc.py').read_text()
    with pytest.raises(ToolError) as err:
        run(ctx, 'apply_patch', patch='nur Text')
    assert 'unified diff' in str(err.value)


def test_apply_patch_delete_and_whitespace_tolerance(ctx, repo):
    patch = '''--- a/calc.py
+++ b/calc.py
@@ -4,3 +4,3 @@
-def mul(a, b):
-  return a * b
+def mul(a, b):
+    return b * a
--- a/conftest.py
+++ /dev/null
@@ -1,2 +0,0 @@
-import sys, os
-sys.path.insert(0, os.path.dirname(__file__))
'''
    out = run(ctx, 'apply_patch', patch=patch)
    assert 'conftest.py gelöscht' in out and not (repo / 'conftest.py').exists()
    assert 'return b * a' in (repo / 'calc.py').read_text()


def test_outline_python_and_regex(ctx, repo):
    (repo / 'm.py').write_text('X = 1\n\nclass A(Base):\n    def f(self, x: int) -> str:\n        return ""\n\n'
                               '@cache\nasync def g(*a, **k):\n    pass\n')
    out = run(ctx, 'outline', path='m.py')
    assert 'Python-AST' in out and 'class A(Base)' in out and 'def f(self, x: int) -> str' in out
    assert '@cache async def g(*a, **k)' in out and 'X = …' in out
    (repo / 'app.ts').write_text('export class Shop {\n  total(items: Item[]): number {\n    return 1\n  }\n}\n'
                                 'export const handler = async (req) => {\n}\nexport interface Item { p: number }\n')
    out = run(ctx, 'outline', path='app.ts')
    assert 'export class Shop' in out and 'total(items' in out and 'handler' in out and 'interface Item' in out
    (repo / 'data.bin').write_bytes(b'\0\1')
    with pytest.raises(ToolError):
        run(ctx, 'outline', path='data.bin')


def test_diagnostics_builtin_and_detected_checkers(ctx, repo):
    (repo / 'bad.py').write_text('def f(:\n')
    (repo / 'ok.json').write_text('{"a": 1}')
    out = run(ctx, 'diagnostics')
    assert 'bad.py' in out and 'Syntax (eingebaut): 1 Befunde' in out
    out = run(ctx, 'diagnostics', paths=['ok.json'])
    assert 'ohne Befund' in out
    if shutil.which('ruff'):
        assert '## ruff' in run(ctx, 'diagnostics', paths=['bad.py'])
    else:
        assert 'Nicht verfügbar' in run(ctx, 'diagnostics', paths=['calc.py'])


def test_diagnostics_uses_repo_local_checker(ctx, repo):
    bin_dir = repo / '.venv' / 'bin'
    bin_dir.mkdir(parents=True)
    fake = bin_dir / 'ruff'
    fake.write_text('#!/bin/sh\necho "calc.py:2:5: F999 fake befund"\nexit 1\n')
    fake.chmod(0o755)
    out = run(ctx, 'diagnostics', paths=['calc.py'], checkers=['ruff'])
    assert '## ruff: Befunde (exit 1)' in out and 'F999 fake befund' in out


def test_git_history_tools(ctx, repo):
    (repo / 'calc.py').write_text((repo / 'calc.py').read_text().replace('a - b', 'a + b'))
    git(repo, '-c', 'user.name=Erika', '-c', 'user.email=e@example.invalid', 'commit', '-qam', 'add repariert')
    log = run(ctx, 'git_log', path='calc.py')
    assert 'add repariert' in log and 'Erika' in log and 'start' in log
    assert 'add repariert' in run(ctx, 'git_log', grep='repariert') and 'start' not in run(ctx, 'git_log', grep='repariert')
    show = run(ctx, 'git_show')
    assert 'Author: Erika' in show and '+    return a + b' in show
    old = run(ctx, 'git_show', rev='HEAD~1', path='calc.py', file_content=True)
    assert 'return a - b' in old
    blame = run(ctx, 'git_blame', path='calc.py', start_line=2, end_line=2)
    assert 'Erika' in blame and 'return a + b' in blame
    with pytest.raises(ToolError) as err:
        run(ctx, 'git_show', rev='--output=/tmp/x')
    assert 'ohne führendes "-"' in str(err.value)


def test_run_tests_select_counts_as_partial(ctx, repo):
    ctx.test_command = PYTEST + ' -q -p no:cacheprovider'
    (repo / 'calc.py').write_text((repo / 'calc.py').read_text().replace('a - b', 'a + b'))
    out = run(ctx, 'run_tests', select='tests/test_calc.py::test_add')
    assert 'grün' in out and '1 passed' in out and 'Teilauswahl' in out
    findings = run_checks(ctx.ws, ctx.facts, {'result': 'geaendert'}, ctx.test_command)
    assert any(f.code == 'K5' and 'Teilauswahl' in f.text for f in findings)
    run(ctx, 'run_tests')
    findings = run_checks(ctx.ws, ctx.facts, {'result': 'geaendert'}, ctx.test_command)
    assert not any(f.code == 'K5' for f in findings)


def test_with_selection_per_runner():
    assert with_selection('python3 -m pytest -q', 'tests/x.py::t') == 'python3 -m pytest -q tests/x.py::t'
    assert with_selection('npm test --silent', 'src/a.test.ts') == 'npm test --silent -- src/a.test.ts'
    assert with_selection('go test ./...', 'TestAdd') == 'go test ./... -run TestAdd'
    assert with_selection('go test ./...', './pkg/calc') == 'go test ./pkg/calc'
    assert with_selection('cargo test', 'adds') == 'cargo test adds'


def test_write_guard_warns_and_keeps_previous_content(ctx, repo):
    """No refusal (it only costs a step): the overwrite happens, the unknown content is stored."""
    out = run(ctx, 'write_file', path='calc.py', content='x = 1\n')
    assert 'nicht gelesen' in out and (repo / 'calc.py').read_text() == 'x = 1\n'
    ident = out.split('liegt als ')[1].split()[0]
    assert 'def add' in ctx.store.get(ident)
    run(ctx, 'read_file', path='calc.py')
    (repo / 'calc.py').write_text('# extern geändert\n')
    out = run(ctx, 'write_file', path='calc.py', content='x = 2\n')
    assert 'seit deinem Lesen geändert' in out
    run(ctx, 'read_file', path='calc.py')
    assert 'Hinweis' not in run(ctx, 'write_file', path='calc.py', content='x = 3\n')
    assert 'neu angelegt' in run(ctx, 'write_file', path='frisch.py', content='y = 2\n')
    ctx.cfg.write_guard = False
    (repo / 'calc.py').write_text('z = 3\n')
    assert 'Hinweis' not in run(ctx, 'write_file', path='calc.py', content='x = 1\n')


def test_edit_unicode_drift_and_preexisting_syntax_error(ctx, repo):
    (repo / 'q.py').write_text('msg = "Grüße – alle"\n')
    out = run(ctx, 'edit_file', path='q.py', old_string='msg = “Grüße - alle”', new_string='msg = "Hallo"')
    assert 'typografischer' in out and (repo / 'q.py').read_text() == 'msg = "Hallo"\n'
    (repo / 'broken.py').write_text('def f(:\n    pass\nx = 1\n')
    out = run(ctx, 'edit_file', path='broken.py', old_string='x = 1', new_string='x = 2')
    assert 'bestand schon vor dieser Änderung' in out and 'ACHTUNG' not in out
    assert take_snapshot(ctx.ws)  # changed files tracked as before


def test_apply_patch_keeps_file_context_crlf_and_repeated_sections(ctx, repo):
    (repo / 'k.py').write_text('class A:\n    def f(self):\n        return 1\n')
    patch = '--- a/k.py\n+++ b/k.py\n@@ -1,3 +1,3 @@\n class A:\n def f(self):\n-        return 1\n+        return 2\n'
    run(ctx, 'apply_patch', patch=patch)
    assert (repo / 'k.py').read_text() == 'class A:\n    def f(self):\n        return 2\n'  # context indentation kept
    (repo / 'w.txt').write_bytes(b'a\r\nb\r\nc\r\n')
    run(ctx, 'apply_patch', patch='--- a/w.txt\n+++ b/w.txt\n@@ -1,3 +1,3 @@\n a\n-b\n+B\n c\n')
    assert (repo / 'w.txt').read_bytes() == b'a\r\nB\r\nc\r\n'
    two = ('--- a/calc.py\n+++ b/calc.py\n@@ -1,2 +1,2 @@\n def add(a, b):\n-    return a - b\n+    return a + b\n'
           '--- a/calc.py\n+++ b/calc.py\n@@ -5,2 +5,2 @@\n def mul(a, b):\n-    return a * b\n+    return b * a\n')
    run(ctx, 'apply_patch', patch=two)
    text = (repo / 'calc.py').read_text()
    assert 'a + b' in text and 'b * a' in text


def test_run_tests_own_command_or_selector_args_are_partial(ctx, repo):
    ctx.test_command = PYTEST + ' -q -p no:cacheprovider'
    out = run(ctx, 'run_tests', args='-k test_mul')
    assert 'Teilauswahl' in out and ctx.facts.tests[-1].partial
    out = run(ctx, 'run_tests', command=PYTEST + ' -q -p no:cacheprovider tests/test_calc.py')
    assert ctx.facts.tests[-1].partial
    run(ctx, 'run_tests', args='-x')
    assert not ctx.facts.tests[-1].partial


def test_git_log_next_page_keeps_filters(ctx, repo):
    for i in range(3):
        (repo / f'f{i}.txt').write_text(str(i))
        git(repo, '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', 'add', '-A')
        git(repo, '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', 'commit', '-qm', f'fix {i}')
    out = run(ctx, 'git_log', grep='fix', limit=1)
    assert "git_log(grep='fix', offset=2)" in out
