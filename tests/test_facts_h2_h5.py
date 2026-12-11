"""H2 – no echoes: a new file comes back as its size, syntax and outline (not its content); a large git_diff
without a path first as an overview (files, +/−, hunks with lines). H5 – facts at edit time: what the AST (and
ruff F821/F811, if installed) says an edit of a Python file introduced. K8 stays the net at finish."""
import os
import stat

from kiste_code.agent import Agent
from kiste_code.config import Config
from kiste_code.model import ScriptedModel
from kiste_code.notepad import Notepad
from kiste_code.sandbox import Shell, Workspace
from kiste_code.storage import OutputStore
from kiste_code.tools import RunFacts, ToolContext, build_registry, diff_overview

from conftest import call, step

MODULE = '''"""Small module."""
LIMIT = 3


class Konto:
    def __init__(self, saldo):
        self.saldo = saldo

    def buche(self, betrag):
        self.saldo += betrag


def summe(werte):
    return sum(werte)
'''


def ctx_for(repo, tmp_path):
    ws = Workspace(repo)
    cfg = Config()
    return ToolContext(ws, Shell(ws, 'none'), OutputStore(tmp_path / 'run'), Notepad(), RunFacts(), cfg=cfg)


def run(ctx, name, **args):
    tool, parsed = build_registry(ctx.cfg).parse(name, __import__('json').dumps(args))
    return tool.handler(ctx, parsed)


def test_new_file_answer_is_size_syntax_and_outline(repo, tmp_path):
    ctx = ctx_for(repo, tmp_path)
    out = run(ctx, 'write_file', path='konto.py', content=MODULE)
    assert out.splitlines()[0] == 'konto.py created: 14 lines, 204 characters, syntax ok.'
    assert 'class Konto' in out and 'def buche(self, betrag)' in out and '    5-10' in out
    assert 'self.saldo += betrag' not in out  # no echo of the content
    broken = run(ctx, 'write_file', path='broken.py', content='def x(:\n')
    assert 'WARNING syntax error' in broken
    text = run(ctx, 'write_file', path='notes.txt', content='one\ntwo\n')
    assert text == 'notes.txt created: 2 lines, 8 characters.'
    # an existing file rewritten as a whole still shows its diff
    again = run(ctx, 'write_file', path='notes.txt', content='one\nthree\n')
    assert '-two' in again and '+three' in again

def test_large_git_diff_without_path_is_an_overview_then_per_file(repo, tmp_path):
    ctx = ctx_for(repo, tmp_path)
    (repo / 'calc.py').write_text((repo / 'calc.py').read_text().replace('a - b', 'a + b'))
    small = run(ctx, 'git_diff')
    assert small.startswith('Diff lines') and '+    return a + b' in small  # small diffs come whole
    (repo / 'big.py').write_text(''.join(f'VALUE_{n} = {n}\n' for n in range(400)))
    overview = run(ctx, 'git_diff')
    assert overview.startswith('Diff: 2 files, +401 −1') and 'git_diff(path=…)' in overview
    assert '- calc.py: +1 −1 · hunks at line 1–5' in overview and '- big.py (new): +400 −0' in overview
    assert 'VALUE_7' not in overview
    page = run(ctx, 'git_diff', path='calc.py')
    assert '+    return a + b' in page
    assert run(ctx, 'git_diff', offset=1).startswith('Diff lines 1–')


def test_overview_counts_hunk_bodies_not_headers():
    diff = ('diff --git a/q.sql b/q.sql\n--- a/q.sql\n+++ b/q.sql\n@@ -1,3 +1,2 @@\n a\n--- comment\n+++ new\n'
            '-b\n')
    text = diff_overview(diff)
    assert '1 files, +1 −2' in text and '- q.sql: +1 −2 · hunks at line 1–2' in text


DUP = '''def test_a():
    assert True


def helper():
    return 1
'''


def test_edit_answers_name_a_function_defined_twice(repo, tmp_path):
    ctx = ctx_for(repo, tmp_path)
    run(ctx, 'write_file', path='tests/test_new.py', content=DUP)
    out = run(ctx, 'edit_file', path='tests/test_new.py', old_string='def helper():\n    return 1\n',
              new_string='def helper():\n    return 1\n\n\ndef test_a():\n    assert 1\n')
    assert 'Fact (AST): test_a is now defined 2× in the same scope (lines 1, 9)' in out
    again = run(ctx, 'edit_file', path='tests/test_new.py', old_string='    return 1\n', new_string='    return 2\n')
    assert 'Fact (AST)' not in again  # an existing duplicate is not repeated on every edit
    patch = run(ctx, 'apply_patch', patch='--- /dev/null\n+++ b/two.py\n@@ -0,0 +1,4 @@\n+def f():\n+    pass\n'
                                           '+def f():\n+    pass\n')
    assert 'Fact (AST): f is now defined 2×' in patch
    multi = run(ctx, 'multi_edit', path='calc.py', edits=[{'old_string': 'def mul(a, b):', 'new_string': 'def add(a, b):'}])
    assert 'Fact (AST): add is now defined 2×' in multi
    prop = run(ctx, 'write_file', path='own.py', content='class K:\n    @property\n    def x(self):\n        return 1\n\n'
                                                            '    @x.setter\n    def x(self, v):\n        pass\n')
    assert 'Fact' not in prop  # a property setter is no duplicate


def test_ruff_findings_when_installed_and_only_new_ones(repo, tmp_path, monkeypatch):
    fake = tmp_path / 'bin' / 'ruff'
    fake.parent.mkdir()
    fake.write_text('#!/bin/sh\ncat > /dev/null\necho "new.py:2:5: F821 Undefined name \\`count\\`"\nexit 1\n')
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv('PATH', f'{fake.parent}{os.pathsep}{os.environ["PATH"]}')
    ctx = ctx_for(repo, tmp_path)
    out = run(ctx, 'write_file', path='new.py', content='def f():\n    return count\n')
    assert 'Fact (ruff, line 2): F821 Undefined name `count`' in out
    again = run(ctx, 'edit_file', path='new.py', old_string='def f():', new_string='def g():')
    assert 'ruff' not in again  # the same finding before and after: nothing new


def test_k8_stays_the_net_at_finish(repo, cfg):
    plan = [step(call('write_file', path='tests/test_dup.py', content=DUP + '\n\ndef test_a():\n    pass\n')),
            step(call('run_tests')), step(call('finish', summary='x', result='geaendert', changed_files=['tests/test_dup.py'])),
            step(call('finish', summary='x', result='geaendert', changed_files=['tests/test_dup.py']))]
    model = ScriptedModel(plan)
    result = Agent(cfg, model, repo).run('Add tests')
    write_answer = next(m['content'] for m in model.requests[1]['messages'] if m['role'] == 'tool')
    assert 'Fact (AST): test_a is now defined 2×' in write_answer
    assert any(f.code == 'K8' for f in result.findings_before)
