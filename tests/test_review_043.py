"""0.4.3: fixes P1–P3 of the independent review of 0.4.2. Each test was red on v0.4.2.

P1 outside contract: one meaningful proof of the riskiest behaviour (rule 4), facts K10 (public signature) and K11 (UI
   without a narrow browser check) as hints of the first finish, browser checks as verification entries (Probe).
P2 one write path: staged, all or nothing (apply_patch rollback), a trace record per mutation, the edit advice before a
   rewrite (first read of a long file), concrete places for a repeated old_string.
P3 measurement first (notes turn, rereads, segment, measured size after a boundary), then compact facts at the source
   (rewrite answer, green test output) and an honest boundary inventory.
"""
import json
import os

import pytest

from kiste_code.agent import Agent
from kiste_code.config import Config
from kiste_code.context import Meter, estimate_tokens
from kiste_code.finalcheck import run_checks, signature_breaks
from kiste_code.model import ScriptedModel
from kiste_code.prompt import EDIT_HINT, SYSTEM_PROMPT
from kiste_code.tools import Probe, ToolError, take_snapshot

from conftest import PYTEST, call, estimate, git, last_user, step
from test_tools import run  # noqa: F401  (fixture-free helper: run(ctx, name, **args))
from test_tools import ctx  # noqa: F401  (fixture)


def _trace(agent):
    return [json.loads(line) for line in (agent.run_dir / 'trace.jsonl').read_text().splitlines()]


LONG = ''.join(f'def f{n}(x):\n    return x + {n}\n\n\n' for n in range(20))


# ---- P2 ------------------------------------------------------------------------------------------------------
def test_apply_patch_is_all_or_nothing_also_when_a_write_fails(ctx, repo, monkeypatch):
    (repo / 'b.py').write_text('b = 1\n')
    patch = ('--- a/calc.py\n+++ b/calc.py\n@@ -1,2 +1,2 @@\n def add(a, b):\n-    return a - b\n+    return a + b\n'
             '--- a/b.py\n+++ b/b.py\n@@ -1 +1 @@\n-b = 1\n+b = 2\n')
    before = (repo / 'calc.py').read_text()
    real, calls = os.replace, []

    def failing(src, dst):
        calls.append(dst)
        if len(calls) == 2:
            raise OSError(28, 'No space left on device')
        return real(src, dst)
    monkeypatch.setattr(os, 'replace', failing)
    with pytest.raises(ToolError, match='rolled back'):
        run(ctx, 'apply_patch', patch=patch)
    assert (repo / 'calc.py').read_text() == before and (repo / 'b.py').read_text() == 'b = 1\n'
    assert not list(repo.rglob('.kcode-*'))


def test_each_mutation_is_a_trace_record(repo, cfg):
    plan = [step(call('write_file', path='new.py', content='x = 1\n')),
            step(call('edit_file', path='calc.py', old_string='a - b', new_string='a + b')),
            step(call('edit_file', path='calc.py', old_string='does not exist', new_string='y')),
            step(call('finish', summary='x', result='geaendert', changed_files=['new.py', 'calc.py']))]
    agent = Agent(cfg, ScriptedModel(plan + [plan[-1]]), repo)
    agent.run('Change')
    tools = [e for e in _trace(agent) if e['kind'] == 'tool']
    new, edit, failed = tools[0], tools[1], tools[2]
    assert new['mutations'] == [{'tool': 'write_file', 'path': 'new.py', 'kind': 'new', 'sent_chars': 6,
                                 'added': 1, 'removed': 0}]
    assert edit['mutations'][0]['kind'] == 'existing' and edit['mutations'][0]['sent_chars'] == 10
    assert edit['mutations'][0]['added'] == 1 and edit['mutations'][0]['removed'] == 1
    assert failed['error'] and 'mutations' not in failed and failed['args_chars'] > 0


def test_edit_advice_comes_before_a_rewrite_at_the_first_long_read(ctx, repo):
    (repo / 'long.py').write_text(LONG)
    (repo / 'long2.py').write_text(LONG)
    assert EDIT_HINT not in run(ctx, 'read_file', path='calc.py')  # short file: nothing
    assert EDIT_HINT in run(ctx, 'read_file', path='long.py')
    assert EDIT_HINT not in run(ctx, 'read_file', path='long2.py')  # once per context segment


def test_repeated_old_string_shows_the_places_with_neighbour_lines(ctx, repo):
    (repo / 'dup.py').write_text('def a():\n    return 0\n\n\ndef b():\n    return 0\n')
    with pytest.raises(ToolError) as err:
        run(ctx, 'edit_file', path='dup.py', old_string='    return 0', new_string='    return 1')
    text = str(err.value)
    assert 'occurs 2× (lines 2, 6)' in text and 'def a():' in text and 'def b():' in text and '    2*|' in text


def test_rewrite_of_an_existing_file_answers_with_an_overview_not_the_whole_diff(ctx, repo):
    (repo / 'long.py').write_text(LONG)
    run(ctx, 'read_file', path='long.py')
    out = run(ctx, 'write_file', path='long.py', content=LONG.replace('return x +', 'return x -'))
    assert "read_output(id='T1')" in out and 'return x - 7' not in out and '+20 −20' in out
    assert '-    return x + 7\n+    return x - 7' in ctx.store.get('T1')


# ---- P1 ------------------------------------------------------------------------------------------------------
def test_rule_4_asks_for_a_proof_of_the_riskiest_contract_behaviour():
    # 0.4.4: the contract proof stays; no fixed browser size in the prompt (K11 only when the task asks for it)
    assert 'outside contract' in SYSTEM_PROMPT and '390x844' not in SYSTEM_PROMPT and 'error path including cleanup' in SYSTEM_PROMPT


def test_signature_breaks_are_facts_of_the_two_asts():
    old = 'def resolve(path, default=None):\n    pass\n\nclass R:\n    def __init__(self, a):\n        pass\n'
    assert signature_breaks(old, old) == []
    assert signature_breaks(old, old.replace('path, default=None', 'path, default=None, region=None')) == []
    moved = signature_breaks(old, old.replace('path, default=None', 'path, region=None, default=None'))
    assert len(moved) == 1 and 'resolve(path, default=None) → resolve(path, region=None, default=None)' in moved[0]
    assert 'new required parameter b' in signature_breaks(old, old.replace('self, a', 'self, a, b'))[0]
    assert 'resolve removed' in signature_breaks(old, 'class R:\n    def __init__(self, a):\n        pass\n')


def test_k10_is_a_hint_of_the_first_finish_and_never_opens_the_task(repo, cfg):
    new = 'def add(a, c=0, b=0):\n    return a + b + c\n'  # tests stay green, old keyword calls (b=…) bind anew
    plan = [step(call('write_file', path='calc.py', content=(repo / 'calc.py').read_text().replace(
        'def add(a, b):\n    return a - b\n', new))), step(call('run_tests')),
        step(call('finish', summary='x', result='geaendert', changed_files=['calc.py'])),
        step(call('finish', summary='old call form deliberately changed', result='geaendert', changed_files=['calc.py']))]
    model = ScriptedModel(plan)
    result = Agent(cfg, model, repo).run('Change signature')
    answer = [m['content'] for m in model.requests[3]['messages'] if m['role'] == 'tool'][-1]
    assert '[K10, hint]' in answer and 'add(a, b) → add(a, c=0, b=0)' in answer
    assert result.status != 'abgebrochen' and not any(f.blocking for f in result.findings_after)
    hints = result.report.split('## Hints', 1)[1].split('##', 1)[0]
    assert 'K10' in hints and 'K10' not in result.report.split('## Open points', 1)[1].split('##', 1)[0]


def test_k11_ui_change_needs_a_narrow_browser_check_of_its_current_state(repo, cfg):
    agent = Agent(cfg, ScriptedModel([]), repo)
    (repo / 'style.css').write_text('.bar { display: flex; }\n')
    ws, facts = agent.ws, agent.facts
    # 0.4.4: K11 only when the task asks for a narrow/mobile view
    assert not [f for f in run_checks(ws, facts, None, '', agent.baseline, browser=True, task='Change color')
                if f.code == 'K11']
    from functools import partial
    checks = partial(run_checks, task='The bar must fit on mobile (phone)')
    found = [f for f in checks(ws, facts, None, '', agent.baseline, browser=True) if f.code == 'K11']
    assert found and not found[0].blocking and 'no successful browser check' in found[0].text
    assert not [f for f in checks(ws, facts, None, '', agent.baseline, browser=False) if f.code == 'K11']
    snap = take_snapshot(ws)
    facts.probes.append(Probe(1, 'browser', 'http://127.0.0.1:8000/', '1280x900', 'no overflow', snap))
    wide = [f for f in checks(ws, facts, None, '', agent.baseline, browser=True) if f.code == 'K11']
    assert wide and 'checked only at 1280x900' in wide[0].text
    facts.probes.append(Probe(2, 'browser', 'http://127.0.0.1:8000/', '390x844', 'no overflow', snap))
    assert not [f for f in checks(ws, facts, None, '', agent.baseline, browser=True) if f.code == 'K11']
    (repo / 'style.css').write_text('.bar { display: flex; flex-wrap: wrap; }\n')  # changed since: stale again
    assert [f for f in checks(ws, facts, None, '', agent.baseline, browser=True) if f.code == 'K11']
    agent.close()


def test_probes_are_in_report_facts_and_session(repo, cfg):
    agent = Agent(cfg, ScriptedModel([step(call('finish', summary='x', result='keine_aenderung_noetig'))]), repo)
    agent.facts.probes.append(Probe(0, 'browser', 'http://127.0.0.1:8000/', '390x844', 'no overflow', {}))
    assert 'Browser 390x844' in agent.facts_text()
    result = agent.run('Look')
    assert '## Further checks' in result.report and 'Browser 390x844: http://127.0.0.1:8000/' in result.report
    stored = json.loads((agent.run_dir / 'session.json').read_text())['facts']['probes']
    assert stored[0]['scope'] == '390x844'


# ---- P3 ------------------------------------------------------------------------------------------------------
def _small(tmp_path):
    return Config(sandbox='none', state_dir=str(tmp_path / 'state'), context_window=12000, inline_result_chars=4000,
                  keep_recent_tool_results=2)


def _chatty(stop_after=30):
    def script(messages, tools, i):
        tokens = estimate(messages)
        if last_user(messages).startswith('[Context boundary]'):
            return step(call('notes_write', text='## Ziel\nLogs\n'), prompt_tokens=tokens)
        if i >= stop_after:
            return step(call('finish', summary='ok', result='keine_aenderung_noetig'), prompt_tokens=tokens)
        if i % 3 == 0:
            return step(call('shell', command='echo short'), prompt_tokens=tokens)
        return step(call('shell', command=f'python3 -c "print(\'line{i} \' * 600)"'), reasoning='x ' * 200,
                    prompt_tokens=tokens)
    return script


def test_notes_turn_segment_and_measured_size_after_the_boundary_are_in_the_trace(repo, tmp_path):
    agent = Agent(_small(tmp_path), ScriptedModel(_chatty()), repo)
    result = agent.run('Evaluate')
    assert result.compactions >= 1
    events = _trace(agent)
    done = [e for e in events if e['kind'] == 'notes_turn_done']
    assert done and done[0]['ok'] and 'seconds' in done[0] and 'completion_tokens' in done[0] and done[0]['notes_chars'] > 0
    assert {e['segment'] for e in events if e['kind'] == 'model'} >= {0, 1}
    measured = [e for e in events if e['kind'] == 'compaction_measured']
    assert measured and measured[0]['prompt_tokens'] > 0 and 'ratio' in next(e for e in events if e['kind'] == 'compaction')


def test_boundary_names_only_what_the_store_holds_short_results_included(repo, tmp_path):
    agent = Agent(_small(tmp_path), ScriptedModel(_chatty()), repo)
    agent.run('Evaluate')
    short = [e for e in _trace(agent) if e['kind'] == 'tool' and e['name'] == 'shell' and e['chars'] < 100]
    assert short
    stored = [agent.store.get(i) for i in agent.store.ids()]
    assert any(text.startswith('exit 0\nshort') for text in stored)  # a short result that left the context


def test_meter_calibrates_the_estimate_with_the_last_measurement():
    meter = Meter(tools_chars=0)
    msgs = [{'role': 'user', 'content': 'x' * 3000}]
    raw = estimate_tokens(msgs)
    meter.record(1, raw // 2, 10, raw)  # the server counts half the estimate
    meter.invalidate()
    assert meter.tokens(msgs) == raw // 2 and abs(meter.ratio - 0.5) < 0.01


def test_a_read_that_comes_back_after_leaving_the_context_is_marked(repo, cfg):
    plan = [step(call('read_file', path='calc.py')), step(call('read_file', path='calc.py')),
            step(call('finish', summary='x', result='keine_aenderung_noetig'))]
    agent = Agent(cfg, ScriptedModel(plan), repo)
    original = agent._run_tools

    def forget(reply, *a, **k):  # what a compaction does between the two reads
        agent.ctx.reads.clear()
        return original(reply, *a, **k)
    agent._run_tools = forget
    agent.run('Read')
    reads = [e for e in _trace(agent) if e['kind'] == 'tool' and e['name'] == 'read_file']
    assert 'reread' not in reads[0] and reads[1]['reread'] is True


def test_green_test_output_is_its_end_and_a_stored_reference(repo, cfg):
    (repo / 'tests' / 'test_many.py').write_text(''.join(f'def test_{n}():\n    assert True\n\n\n' for n in range(60)))
    (repo / 'calc.py').write_text((repo / 'calc.py').read_text().replace('a - b', 'a + b'))
    git(repo, 'add', '-A')
    cfg.test_command = PYTEST + ' -v'
    plan = [step(call('run_tests')), step(call('finish', summary='x', result='keine_aenderung_noetig'))]
    model = ScriptedModel(plan)
    Agent(cfg, model, repo).run('Test')
    answer = [m['content'] for m in model.requests[1]['messages'] if m['role'] == 'tool'][-1]
    assert 'Tests green' in answer and 'read_output(id=' in answer and 'test_many.py::test_3 PASSED' not in answer
    assert 'passed' in answer.splitlines()[-1]


DELETE_CALC = ('--- a/calc.py\n+++ /dev/null\n@@ -1,6 +0,0 @@\n'
               '-def add(a, b):\n-    return a - b\n-\n-\n-def mul(a, b):\n-    return a * b\n')
CHANGE_B = '--- a/b.txt\n+++ b/b.txt\n@@ -1 +1 @@\n-before\n+after\n'


def test_staging_failure_removes_partial_file_and_created_parents(ctx, repo, monkeypatch):
    from kiste_code import tools

    real_stage = tools._stage
    (repo / 'b.txt').write_text('before\n')

    def partial_write(path, state):
        if path.parent.parent.name == 'deep':
            path.write_bytes(b'partial')
            raise OSError('staging interrupted')
        return real_stage(path, state)

    monkeypatch.setattr(tools, '_stage', partial_write)
    with pytest.raises(ToolError, match='nothing written'):
        run(ctx, 'apply_patch', patch=CHANGE_B + '--- /dev/null\n+++ b/new/deep/a.txt\n@@ -0,0 +1 @@\n+x\n')
    assert (repo / 'b.txt').read_text() == 'before\n'
    assert not (repo / 'new').exists()
    assert not list(repo.rglob('.kcode-*'))


@pytest.mark.parametrize('rollback_fails', [False, True])
def test_rollback_restores_crlf_and_mode_and_names_only_unrestored_paths(ctx, repo, monkeypatch, rollback_fails):
    calc = repo / 'calc.py'
    before = calc.read_bytes().replace(b'\n', b'\r\n')
    calc.write_bytes(before)
    calc.chmod(0o751)
    (repo / 'b.txt').write_text('before\n')
    real_replace = os.replace
    calls = []

    def replace(src, dst):
        calls.append((src.name, dst.name))
        if dst.name == 'b.txt' or (rollback_fails and src.name == 'before'):
            raise OSError('injected')
        real_replace(src, dst)

    monkeypatch.setattr(os, 'replace', replace)
    with pytest.raises(ToolError) as exc:
        run(ctx, 'apply_patch', patch=DELETE_CALC + CHANGE_B)
    assert calls == [('after', 'b.txt'), ('before', 'calc.py')]
    assert (repo / 'b.txt').read_text() == 'before\n'
    if rollback_fails:
        backups = list(repo.rglob('.kcode-*/before'))
        assert len(backups) == 1 and backups[0].read_bytes() == before
        assert str(backups[0]) in str(exc.value)
        assert 'partial rollback, not restored: calc.py' in str(exc.value)
        assert not calc.exists()
    else:
        assert not list(repo.rglob('.kcode-*'))
        assert 'rolled back' in str(exc.value)
        assert calc.read_bytes() == before and calc.stat().st_mode & 0o777 == 0o751


def test_commit_refuses_a_competing_edit_before_touching_any_target(ctx, repo, monkeypatch):
    from kiste_code import tools

    b_file = repo / 'b.txt'
    b_file.write_text('before\n')
    calc = repo / 'calc.py'
    original = calc.read_bytes()
    stage = tools._stage

    def stage_and_edit(path, state):
        written = stage(path, state)
        if path.name == 'before' and state.data == b'before\n':
            b_file.write_text('human\n')
        return written

    monkeypatch.setattr(tools, '_stage', stage_and_edit)
    with pytest.raises(ToolError, match='original state.*changed'):
        run(ctx, 'apply_patch', patch=DELETE_CALC + CHANGE_B)
    assert b_file.read_text() == 'human\n' and calc.read_bytes() == original
    assert not list(repo.rglob('.kcode-*'))


def test_patch_rename_after_edit_has_one_state_per_path_and_keeps_crlf_and_mode(ctx, repo):
    src = repo / 'b.txt'
    src.write_bytes(b'before\r\n')
    src.chmod(0o751)
    rename = '--- a/b.txt\n+++ b/new.txt\n@@ -1 +1 @@\n-after\n+final\n'
    run(ctx, 'apply_patch', patch=CHANGE_B + rename)
    target = repo / 'new.txt'
    assert not src.exists()
    assert target.read_bytes() == b'final\r\n' and target.stat().st_mode & 0o777 == 0o751
    assert [m['path'] for m in ctx.mutations] == ['b.txt', 'new.txt']


def test_patch_add_delete_and_delete_add_use_the_planned_state(ctx, repo):
    add = '--- /dev/null\n+++ b/a.txt\n@@ -0,0 +1 @@\n+new\n'
    delete = '--- a/a.txt\n+++ /dev/null\n@@ -1 +0,0 @@\n-new\n'
    assert '0 file(s)' in run(ctx, 'apply_patch', patch=add + delete)
    assert not (repo / 'a.txt').exists() and ctx.mutations == []
    path = repo / 'a.txt'
    path.write_text('old\n')
    path.chmod(0o750)
    assert '1 file(s)' in run(ctx, 'apply_patch', patch=delete.replace('-new', '-old') + add)
    assert path.read_text() == 'new\n' and path.stat().st_mode & 0o777 == 0o750
    assert [m['kind'] for m in ctx.mutations] == ['existing']


def test_delete_requires_matching_hunks(ctx, repo):
    path = repo / 'calc.py'
    before = path.read_bytes()
    with pytest.raises(ToolError, match='hunk.*does not match'):
        run(ctx, 'apply_patch', patch=DELETE_CALC.replace('return a - b', 'unexpected'))
    assert path.read_bytes() == before


def test_pure_git_rename_preserves_bytes_and_mode(ctx, repo):
    src = repo / 'script.sh'
    src.write_bytes(b'#!/bin/sh\r\n')
    src.chmod(0o755)
    patch = ('diff --git a/script.sh b/new.sh\nsimilarity index 100%\n'
             'rename from script.sh\nrename to new.sh\n')
    run(ctx, 'apply_patch', patch=patch)
    assert not src.exists()
    assert (repo / 'new.sh').read_bytes() == b'#!/bin/sh\r\n'
    assert (repo / 'new.sh').stat().st_mode & 0o777 == 0o755


def test_bench_counts_only_tests_at_the_shared_recording_point(repo, cfg):
    from bench.runner.run_bench import parse_kch

    plan = [step(call('shell', command='echo pytest'), call('run_tests')),
            step(call('shell', command=cfg.test_command)),
            step(call('finish', summary='x', result='keine_aenderung_noetig'))]
    agent = Agent(cfg, ScriptedModel(plan), repo)
    agent.run('Test')
    session = json.loads((agent.run_dir / 'session.json').read_text())
    assert [t['source'] for t in session['facts']['tests']] == ['run_tests', 'shell']
    assert parse_kch('', agent.run_dir)['recorded_tests'] == 2


def test_interrupt_rolls_back_and_propagates(ctx, repo, monkeypatch):
    (repo / 'b.txt').write_text('before\n')
    original = (repo / 'calc.py').read_bytes()
    real = os.replace
    def interrupt(src, dst):
        if dst.name == 'b.txt':
            raise KeyboardInterrupt()
        return real(src, dst)
    monkeypatch.setattr(os, 'replace', interrupt)
    with pytest.raises(KeyboardInterrupt):
        run(ctx, 'apply_patch', patch=DELETE_CALC + CHANGE_B)
    assert (repo / 'calc.py').read_bytes() == original
    assert not list(repo.rglob('.kcode-*'))


def test_cleanup_warning_records_success(ctx, repo, monkeypatch):
    from kiste_code import tools
    def fail(_):
        raise OSError('cleanup failed')
    monkeypatch.setattr(tools.shutil, 'rmtree', fail)
    text = run(ctx, 'write_file', path='new.txt', content='hello')
    assert 'Warning: cleanup failed' in text and text.endswith('.')
    assert ctx.facts.known['new.txt'] == tools.file_hash(repo / 'new.txt')
    assert ctx.mutations[-1]['path'] == 'new.txt'


def test_patch_delete_requires_hunks_and_binary_rename(ctx, repo):
    src = repo / 'binary.dat'
    src.write_bytes(b'\xff\x00')
    src.chmod(0o751)
    with pytest.raises(ToolError, match='deletion hunks'):
        run(ctx, 'apply_patch', patch='--- a/binary.dat\n+++ /dev/null\n')
    run(ctx, 'apply_patch', patch='--- a/binary.dat\n+++ b/moved.dat\n')
    assert not src.exists() and (repo / 'moved.dat').read_bytes() == b'\xff\x00'
    assert (repo / 'moved.dat').stat().st_mode & 0o777 == 0o751
    src.write_bytes(b'')
    run(ctx, 'apply_patch', patch='--- a/binary.dat\n+++ /dev/null\n')
    assert not src.exists()


def test_interrupt_preserves_backup_if_rollback_fails(ctx, repo, monkeypatch):
    (repo / 'b.txt').write_text('before\n')
    original = (repo / 'calc.py').read_bytes()
    real = os.replace
    def fail(src, dst):
        if dst.name == 'b.txt':
            raise KeyboardInterrupt()
        if src.name == 'before':
            raise OSError('rollback failed')
        return real(src, dst)
    monkeypatch.setattr(os, 'replace', fail)
    with pytest.raises(KeyboardInterrupt) as exc:
        run(ctx, 'apply_patch', patch=DELETE_CALC + CHANGE_B)
    backup, = repo.rglob('.kcode-*/before')
    assert backup.read_bytes() == original
    assert str(backup) in ' '.join(exc.value.__notes__)


def test_shell_trace_contains_command(repo, cfg):
    plan = [step(call('shell', command='echo hello')), step(call('finish', summary='x', result='done'))]
    agent = Agent(cfg, ScriptedModel(plan + [plan[-1]]), repo)
    agent.run('Output')
    assert any(e.get('command') == 'echo hello' for e in _trace(agent) if e['kind'] == 'tool')
