"""H2 – no echoes: a new file comes back as its size, syntax and outline (not its content); a large git_diff
without a path first as an overview (files, +/−, hunks with lines). H5 – facts at edit time: what the AST (and
ruff F821/F811, if installed) says an edit of a Python file introduced. K8 stays the net at finish."""
import os
import stat

from kch.agent import Agent
from kch.config import Config
from kch.model import ScriptedModel
from kch.notepad import Notepad
from kch.sandbox import Shell, Workspace
from kch.storage import OutputStore
from kch.tools import RunFacts, ToolContext, build_registry, diff_overview

from conftest import call, step

MODULE = '''"""Kleines Modul."""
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
    assert out.splitlines()[0] == 'konto.py neu angelegt: 14 Zeilen, 205 Zeichen, Syntax ok.'
    assert 'class Konto' in out and 'def buche(self, betrag)' in out and '    5-10' in out
    assert 'self.saldo += betrag' not in out  # no echo of the content
    broken = run(ctx, 'write_file', path='kaputt.py', content='def x(:\n')
    assert 'ACHTUNG Syntaxfehler' in broken
    text = run(ctx, 'write_file', path='notiz.txt', content='eins\nzwei\n')
    assert text == 'notiz.txt neu angelegt: 2 Zeilen, 10 Zeichen.'
    # an existing file rewritten as a whole still shows its diff
    again = run(ctx, 'write_file', path='notiz.txt', content='eins\ndrei\n')
    assert '-zwei' in again and '+drei' in again

def test_large_git_diff_without_path_is_an_overview_then_per_file(repo, tmp_path):
    ctx = ctx_for(repo, tmp_path)
    (repo / 'calc.py').write_text((repo / 'calc.py').read_text().replace('a - b', 'a + b'))
    small = run(ctx, 'git_diff')
    assert small.startswith('Diff Zeilen') and '+    return a + b' in small  # small diffs come whole
    (repo / 'gross.py').write_text(''.join(f'WERT_{n} = {n}\n' for n in range(400)))
    overview = run(ctx, 'git_diff')
    assert overview.startswith('Diff: 2 Dateien, +401 −1') and 'git_diff(path=…)' in overview
    assert '- calc.py: +1 −1 · Hunks bei Zeile 1–5' in overview and '- gross.py (neu): +400 −0' in overview
    assert 'WERT_7' not in overview
    page = run(ctx, 'git_diff', path='calc.py')
    assert '+    return a + b' in page
    assert run(ctx, 'git_diff', offset=1).startswith('Diff Zeilen 1–')


def test_overview_counts_hunk_bodies_not_headers():
    diff = ('diff --git a/q.sql b/q.sql\n--- a/q.sql\n+++ b/q.sql\n@@ -1,3 +1,2 @@\n a\n--- kommentar\n+++ neu\n'
            '-b\n')
    text = diff_overview(diff)
    assert '1 Dateien, +1 −2' in text and '- q.sql: +1 −2 · Hunks bei Zeile 1–2' in text


DUP = '''def test_a():
    assert True


def helfer():
    return 1
'''


def test_edit_answers_name_a_function_defined_twice(repo, tmp_path):
    ctx = ctx_for(repo, tmp_path)
    run(ctx, 'write_file', path='tests/test_neu.py', content=DUP)
    out = run(ctx, 'edit_file', path='tests/test_neu.py', old_string='def helfer():\n    return 1\n',
              new_string='def helfer():\n    return 1\n\n\ndef test_a():\n    assert 1\n')
    assert 'Fakt (AST): test_a ist jetzt 2× im selben Gültigkeitsbereich definiert (Zeilen 1, 9)' in out
    again = run(ctx, 'edit_file', path='tests/test_neu.py', old_string='    return 1\n', new_string='    return 2\n')
    assert 'Fakt (AST)' not in again  # an existing duplicate is not repeated on every edit
    patch = run(ctx, 'apply_patch', patch='--- /dev/null\n+++ b/zwei.py\n@@ -0,0 +1,4 @@\n+def f():\n+    pass\n'
                                           '+def f():\n+    pass\n')
    assert 'Fakt (AST): f ist jetzt 2×' in patch
    multi = run(ctx, 'multi_edit', path='calc.py', edits=[{'old_string': 'def mul(a, b):', 'new_string': 'def add(a, b):'}])
    assert 'Fakt (AST): add ist jetzt 2×' in multi
    prop = run(ctx, 'write_file', path='eigen.py', content='class K:\n    @property\n    def x(self):\n        return 1\n\n'
                                                            '    @x.setter\n    def x(self, v):\n        pass\n')
    assert 'Fakt' not in prop  # a property setter is no duplicate


def test_ruff_findings_when_installed_and_only_new_ones(repo, tmp_path, monkeypatch):
    fake = tmp_path / 'bin' / 'ruff'
    fake.parent.mkdir()
    fake.write_text('#!/bin/sh\ncat > /dev/null\necho "neu.py:2:5: F821 Undefined name \\`zahl\\`"\nexit 1\n')
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv('PATH', f'{fake.parent}{os.pathsep}{os.environ["PATH"]}')
    ctx = ctx_for(repo, tmp_path)
    out = run(ctx, 'write_file', path='neu.py', content='def f():\n    return zahl\n')
    assert 'Fakt (ruff, Zeile 2): F821 Undefined name `zahl`' in out
    again = run(ctx, 'edit_file', path='neu.py', old_string='def f():', new_string='def g():')
    assert 'ruff' not in again  # the same finding before and after: nothing new


def test_k8_stays_the_net_at_finish(repo, cfg):
    plan = [step(call('write_file', path='tests/test_dup.py', content=DUP + '\n\ndef test_a():\n    pass\n')),
            step(call('run_tests')), step(call('finish', summary='x', result='geaendert', changed_files=['tests/test_dup.py'])),
            step(call('finish', summary='x', result='geaendert', changed_files=['tests/test_dup.py']))]
    model = ScriptedModel(plan)
    result = Agent(cfg, model, repo).run('Tests ergänzen')
    write_answer = next(m['content'] for m in model.requests[1]['messages'] if m['role'] == 'tool')
    assert 'Fakt (AST): test_a ist jetzt 2×' in write_answer
    assert any(f.code == 'K8' for f in result.findings_before)
