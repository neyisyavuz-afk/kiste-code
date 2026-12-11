"""0.4.4: fixes of the independent review of 2026-12-07.

Blockers 1–6 (permission path of diagnostics, patch paths of the gate, a complete undo journal, run_tests green only with
a readable green summary, no headless success after unusable answers or a bare claim, one version source), the points
"before the next release", the rules with avoidable friction and the dead code. Each test was red on 3d9ca4e.
"""
import json
import re
import os
import shutil
import stat
import subprocess
import threading
import tomllib
from pathlib import Path

import pytest

import kch
from kch.agent import Agent
from kch.config import Config, effort_note, load_config
from kch.finalcheck import run_checks
from kch.model import Reply, ScriptedModel, StreamCutError, _stream_payload, request_params
from kch.notepad import Notepad
from kch.permissions import Permissions
from kch.sandbox import Shell, Workspace
from kch.storage import OutputStore
from kch.tools import RunFacts, ToolContext, ToolError, build_registry, detect_test_command, take_snapshot

from conftest import PYTEST, call, git, step, TEST_MODEL

FIX = dict(path='calc.py', old_string='    return a - b', new_string='    return a + b')
ROOT = Path(__file__).resolve().parent.parent


def _ctx(repo, tmp_path, permissions=None, cfg=None):
    ws = Workspace(repo)
    shell = Shell(ws, 'none', permissions=permissions)
    return ToolContext(ws, shell, OutputStore(tmp_path / 'run'), Notepad(tmp_path / 'n.md'), RunFacts(),
                       inline_chars=12000, cfg=cfg)


def run(ctx, name, **args):
    tool, clean = build_registry().parse(name, json.dumps(args))
    return tool.handler(ctx, clean)


def _done(**extra):
    return step(call('finish', summary='fertig', result='geaendert', changed_files=['calc.py'], **extra))


# ---- Blocker 1: diagnostics goes through the shell's permission decision ---------------------------------------
def test_diagnostics_checkers_obey_a_shell_deny_rule(repo, tmp_path, monkeypatch):
    bin_dir = tmp_path / 'bin'
    bin_dir.mkdir()
    ruff = bin_dir / 'ruff'
    ruff.write_text(f'#!/bin/sh\ntouch {tmp_path}/RUFF_RAN\n')
    ruff.chmod(0o755)
    monkeypatch.setenv('PATH', f'{bin_dir}:{os.environ["PATH"]}')
    ctx = _ctx(repo, tmp_path, Permissions(deny=['shell:*ruff*']))
    out = run(ctx, 'diagnostics', paths=['calc.py'], checkers=['ruff'])
    assert 'ruff: übersprungen' in out and 'deny' in out and not (tmp_path / 'RUFF_RAN').exists()
    assert ctx.facts.refused and 'diagnostics (ruff)' in ctx.facts.refused[0]
    assert '## Syntax (eingebaut): ohne Befund' in out  # the built-in check is an internal read: it still runs


def test_diagnostics_in_plan_mode_without_sandbox_runs_no_external_checker(repo, tmp_path, monkeypatch):
    bin_dir = tmp_path / 'bin'
    bin_dir.mkdir()
    (bin_dir / 'ruff').write_text(f'#!/bin/sh\ntouch {tmp_path}/RUFF_RAN\n')
    (bin_dir / 'ruff').chmod(0o755)
    monkeypatch.setenv('PATH', f'{bin_dir}:{os.environ["PATH"]}')
    ctx = _ctx(repo, tmp_path, Permissions(mode='plan'))
    out = run(ctx, 'diagnostics', paths=['calc.py'], checkers=['ruff'])
    assert 'übersprungen' in out and 'Plan-Modus' in out and not (tmp_path / 'RUFF_RAN').exists()


# ---- Blocker 2: the gate sees the patch's real paths; tool and path rules decide together ----------------------
def _agent_with(repo, tmp_path, **perms):
    cfg = Config(model=TEST_MODEL, sandbox='none', state_dir=str(tmp_path / 'state'), test_command=PYTEST + ' -q',
                 permissions={k: v for k, v in perms.items()})
    return Agent(cfg, ScriptedModel([]), repo)


def test_gate_takes_patch_paths_from_the_patch_parser(repo, tmp_path):
    agent = _agent_with(repo, tmp_path, deny=['edit:geheim/**'])
    (repo / 'geheim').mkdir()
    (repo / 'a.py').write_text('x = 1\n')
    tool = agent.registry.tools['apply_patch']
    rename = 'diff --git a/a.py b/geheim/b.py\nsimilarity index 100%\nrename from a.py\nrename to geheim/b.py\n'
    assert 'deny' in (agent._gate(tool, {'patch': rename}) or '')
    spaced = '--- /dev/null\n+++ b/geheim/mit leer.py\n@@ -0,0 +1 @@\n+x = 1\n'
    assert 'geheim/mit leer.py' in (agent._gate(tool, {'patch': spaced}) or '')
    with pytest.raises(ToolError):  # a patch that does not parse ends the call before any mutation
        agent._gate(tool, {'patch': '@@ -1 +1 @@\n-x\n+y\n'})
    agent.close()


def test_a_tool_ask_rule_for_an_editor_is_not_replaced_by_path_rules(repo, tmp_path):
    agent = _agent_with(repo, tmp_path, ask=['tool:edit_file'], allow=['edit:**'])
    asked = []
    agent.shell.approver = lambda text, reason: asked.append(reason) or False
    refusal = agent._gate(agent.registry.tools['edit_file'], dict(FIX))
    assert asked and 'tool:edit_file' in asked[0] and refusal
    agent.close()


def test_output_ids_are_internal_names_never_paths(repo, tmp_path):
    ctx = _ctx(repo, tmp_path)
    (tmp_path / 'run' / 'geheim.txt').write_text('nicht lesen')
    for bad in ('../geheim', 'T1/../../geheim', '/etc/passwd', 'T0'):
        with pytest.raises(ToolError, match='ungültig'):
            run(ctx, 'read_output', id=bad)
    ident = ctx.store.put('a\nb', 'x')
    assert run(ctx, 'read_output', id=f' {ident.lower()} ').startswith(f'{ident} (x) Zeilen 1–2')


# ---- Blocker 3: the undo journal is complete (mode, new and deleted files) and honest ---------------------------
def _undo_agent(repo, tmp_path, plan):
    cfg = Config(model=TEST_MODEL, sandbox='none', state_dir=str(tmp_path / 'state'), test_command=PYTEST + ' -q')
    return Agent(cfg, ScriptedModel(plan + [step(call('finish', summary='x', result='geaendert'))] * 2), repo)


def test_undo_restores_a_deleted_executable_with_its_mode(repo, tmp_path):
    script = repo / 'run.sh'
    script.write_text('#!/bin/sh\necho hi\n')
    script.chmod(0o755)
    git(repo, 'add', 'run.sh')
    git(repo, '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', 'commit', '-qm', 'script')
    agent = _undo_agent(repo, tmp_path, [step(call('shell', command='rm run.sh'))])
    agent.ask('Lösche run.sh')
    assert not script.exists()
    _label, done = agent.undo()
    assert script.read_text() == '#!/bin/sh\necho hi\n' and stat.S_IMODE(script.stat().st_mode) == 0o755, done
    agent.close()


def test_undo_takes_back_a_mode_only_change_and_a_new_executable(repo, tmp_path):
    (repo / 'tool.sh').write_text('echo 1\n')
    git(repo, 'add', 'tool.sh')
    git(repo, '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', 'commit', '-qm', 'tool')
    agent = _undo_agent(repo, tmp_path, [step(call('shell', command='chmod +x tool.sh')),
                                         step(call('write_file', path='neu.sh', content='echo neu\n')),
                                         step(call('shell', command='chmod +x neu.sh'))])
    agent.ask('Mach ausführbar')
    assert os.access(repo / 'tool.sh', os.X_OK)
    _label, done = agent.undo()
    assert not os.access(repo / 'tool.sh', os.X_OK), done
    assert not (repo / 'neu.sh').exists() and not agent.undo_stack
    agent.close()


def test_a_failed_checkpoint_still_gives_the_task_its_own_journal(repo, tmp_path, monkeypatch):
    agent = _undo_agent(repo, tmp_path, [step(call('edit_file', **FIX))])
    agent.ask('Erster Auftrag ohne Änderung')  # the scripted edit runs here already
    first = agent.undo_stack[-1]
    monkeypatch.setattr(agent.checkpoints, 'snapshot', lambda label: (_ for _ in ()).throw(RuntimeError('voll')))
    agent.model = ScriptedModel([step(call('write_file', path='b.py', content='b = 1\n')),
                                 step(call('finish', summary='x', result='geaendert'))])
    agent.ask('Zweiter Auftrag')
    second = agent.undo_stack[-1]
    assert second is not first and second[0] is None and [e[0] for e in second[2]] == ['b.py']
    assert all(e[0] != 'b.py' for e in first[2])  # never written into the entry of an earlier task
    monkeypatch.undo()
    _label, done = agent.undo()
    assert not (repo / 'b.py').exists(), done
    agent.close()


def test_undo_keeps_its_entry_when_a_file_cannot_be_written_and_names_unjournaled_changes(repo, tmp_path, monkeypatch):
    agent = _undo_agent(repo, tmp_path, [step(call('edit_file', **FIX))])
    agent.ask('Repariere add')
    (repo / 'fremd.txt').write_text('vom Watcher\n')  # changed outside any tool call of the task
    from kch import checkpoints
    real = checkpoints.Checkpoints._write
    monkeypatch.setattr(checkpoints.Checkpoints, '_write',
                        lambda self, path, content, mode=None: (_ for _ in ()).throw(OSError(30, 'Read-only')))
    _label, lines = agent.undo()
    assert agent.undo_stack and any(line.startswith('FEHLER') for line in lines)
    assert any('nicht vom Journal erfasst' in line and 'fremd.txt' in line for line in lines)
    monkeypatch.setattr(checkpoints.Checkpoints, '_write', real)
    _label, lines = agent.undo()
    assert not agent.undo_stack and 'a - b' in (repo / 'calc.py').read_text()
    agent.close()


def test_a_journal_that_cannot_store_is_named_at_undo(repo, tmp_path, monkeypatch):
    agent = _undo_agent(repo, tmp_path, [])
    agent.model = ScriptedModel([step(call('edit_file', **FIX)), _done(), _done()])
    monkeypatch.setattr(agent.checkpoints, 'put_blob', lambda content: (_ for _ in ()).throw(OSError(28, 'voll')))
    agent.ask('Repariere add')
    monkeypatch.undo()
    _label, lines = agent.undo()
    assert any('Journal unvollständig' in line and 'calc.py' in line for line in lines)
    agent.close()


# ---- Blocker 4: green only with a readable green summary; the proved state is the one before a change -----------
def test_exit_zero_without_summary_is_not_green(repo, tmp_path):
    ctx = _ctx(repo, tmp_path)
    (repo / 'calc.py').write_text((repo / 'calc.py').read_text().replace('a - b', 'a + b'))
    out = run(ctx, 'run_tests', command='true')
    assert 'Ergebnis unbelegt' in out and ctx.facts.tests[-1].state == 'unbekannt'
    found = [f for f in run_checks(ctx.ws, ctx.facts, None, 'true', {}) if f.code == 'K5']
    assert found and not found[0].blocking and 'ohne belastbares Ergebnis' in found[0].text


def test_a_red_summary_with_exit_zero_is_red_in_run_tests(repo, tmp_path):
    ctx = _ctx(repo, tmp_path)
    out = run(ctx, 'run_tests', command='echo "1 failed, 2 passed in 0.1s"')
    assert out.startswith('Tests rot') and ctx.facts.tests[-1].state == 'rot'


def test_a_file_changed_by_the_test_command_makes_the_run_stale(repo, tmp_path):
    ctx = _ctx(repo, tmp_path)
    ctx.baseline = {}
    out = run(ctx, 'run_tests', command=f'{PYTEST} -q -p no:cacheprovider; echo "# neu" >> calc.py')
    assert 'während des Laufs geändert' in out and 'calc.py' in out
    found = [f for f in run_checks(ctx.ws, ctx.facts, None, PYTEST, {}) if f.code == 'K5']
    assert found and 'Seit dem letzten Testlauf geändert' in found[0].text


def test_artifacts_created_by_a_test_run_do_not_make_it_stale(repo, tmp_path):
    ctx = _ctx(repo, tmp_path)
    (repo / 'calc.py').write_text((repo / 'calc.py').read_text().replace('a - b', 'a + b'))
    run(ctx, 'run_tests', command=f'{PYTEST} -q -p no:cacheprovider && touch report.xml')
    assert not [f for f in run_checks(ctx.ws, ctx.facts, None, PYTEST, {}) if f.code == 'K5']


def test_an_own_full_command_of_another_runner_is_no_selection(repo, tmp_path):
    from kch.tools import is_selection
    assert not is_selection({'command': 'go test ./...'}, f'{PYTEST} -q')
    assert is_selection({'command': 'go test -run TestX ./...'}, f'{PYTEST} -q')
    assert is_selection({'command': f'{PYTEST} -q tests/test_calc.py'}, f'{PYTEST} -q')


def test_a_tests_folder_does_not_hide_the_projects_own_runner(tmp_path):
    (tmp_path / 'tests').mkdir()
    (tmp_path / 'tests' / 'app.test.js').write_text('')
    (tmp_path / 'package.json').write_text('{"scripts": {"test": "jest"}}')
    assert detect_test_command(tmp_path) == 'npm test --silent'
    (tmp_path / 'tests' / 'test_x.py').write_text('')
    assert 'pytest' in detect_test_command(tmp_path)


def test_a_green_run_of_an_earlier_task_proves_nothing_for_the_next(repo, tmp_path):
    ctx = _ctx(repo, tmp_path)
    (repo / 'calc.py').write_text((repo / 'calc.py').read_text().replace('a - b', 'a + b'))
    run(ctx, 'run_tests')
    assert not [f for f in run_checks(ctx.ws, ctx.facts, None, PYTEST, {}) if f.code == 'K5']
    ctx.facts.epoch += 1  # the next task (Agent.ask): same file hashes, but the run belongs to the earlier task
    found = [f for f in run_checks(ctx.ws, ctx.facts, None, PYTEST, {}) if f.code == 'K5']
    assert found and 'keine Tests' in found[0].text


# ---- Blocker 5: headless – no success after unusable answers or a bare claim -----------------------------------
def test_headless_unusable_replies_stop_without_success(repo, cfg):
    result = Agent(cfg, ScriptedModel([step(content='')] * 5), repo).run('Repariere add')
    assert result.status == 'abgebrochen' and 'keine brauchbare Antwort' in result.report


def test_headless_claim_without_any_change_stays_open(repo, cfg):
    model = ScriptedModel([step(content='Ich habe add repariert.'), step(content='Ja, erledigt.')])
    result = Agent(cfg, model, repo).run('Repariere add')
    assert result.status == 'abgeschlossen_mit_offenen_punkten' and result.correction_turns == 1
    assert '[K0]' in result.report and len(model.requests) == 2


def test_interactive_plain_answer_stays_a_legitimate_end(repo, cfg):
    agent = Agent(cfg, ScriptedModel([step(content='Welche Datei meinst du?')]), repo)
    result = agent.ask('Ändere die Datei')
    assert result.status == 'abgeschlossen' and result.correction_turns == 0
    agent.close()


# ---- Blocker 6: one version source ------------------------------------------------------------------------------
def test_one_version_source_for_package_cli_and_trace():
    data = tomllib.loads((ROOT / 'pyproject.toml').read_text())
    assert 'version' not in data['project'] and 'version' in data['project']['dynamic']
    assert data['tool']['setuptools']['dynamic']['version'] == {'attr': 'kch.__version__'}
    assert re.fullmatch(r'\d+\.\d+\.\d+(\.dev\d+)?', kch.__version__)
    ci = (ROOT / '.github' / 'workflows' / 'ci.yml').read_text()
    assert 'kch $meta' in ci and 'GITHUB_REF_NAME' in ci


# ---- before the release: one atomic finish, the first draft kept --------------------------------------------------
def test_a_finish_whose_check_fails_is_never_accepted_unchecked(repo, cfg, monkeypatch):
    import kch.agent as agent_module
    calls = []

    def broken(*args, **kwargs):
        calls.append(1)
        raise RuntimeError('git kaputt')
    monkeypatch.setattr(agent_module, 'run_checks', broken)
    result = Agent(cfg, ScriptedModel([step(call('edit_file', **FIX)), _done(), _done()]), repo).run('Repariere add')
    assert result.status == 'abgeschlossen_mit_offenen_punkten' and 'Endkontrolle nicht ausführbar' in result.report
    assert len(calls) == 2


def test_the_first_report_stays_after_the_correction(repo, cfg):
    plan = [step(call('edit_file', **FIX)), step(call('finish', summary='Erster Entwurf', result='geaendert')),
            step(call('run_tests')), step(call('finish', summary='Korrigiert und getestet', result='geaendert'))]
    result = Agent(cfg, ScriptedModel(plan), repo).run('Repariere add')
    assert 'Korrigiert und getestet' in result.report and '### Erster Bericht' in result.report
    assert 'Erster Entwurf' in result.report and result.status == 'abgeschlossen'


# ---- before the release: the write path survives an interrupt right after a replace ------------------------------
def test_interrupt_after_a_replace_rolls_that_path_back(repo, tmp_path, monkeypatch):
    ctx = _ctx(repo, tmp_path)
    (repo / 'b.py').write_text('b = 1\n')
    patch = ('--- a/calc.py\n+++ b/calc.py\n@@ -1,2 +1,2 @@\n def add(a, b):\n-    return a - b\n+    return a + b\n'
             '--- a/b.py\n+++ b/b.py\n@@ -1 +1 @@\n-b = 1\n+b = 2\n')
    before = (repo / 'calc.py').read_text()
    real = os.replace

    def replace_then_interrupt(src, dst):
        real(src, dst)
        raise KeyboardInterrupt  # after the replace, before it is recorded
    monkeypatch.setattr(os, 'replace', replace_then_interrupt)
    with pytest.raises(KeyboardInterrupt):
        run(ctx, 'apply_patch', patch=patch)
    monkeypatch.undo()
    assert (repo / 'calc.py').read_text() == before and (repo / 'b.py').read_text() == 'b = 1\n'


# ---- friction: no fixed step counts, no-op edits, no silent number conversion -------------------------------------
def test_no_fixed_step_limit_but_a_visible_stall_stop(repo, tmp_path):
    cfg = Config(model=TEST_MODEL, sandbox='none', state_dir=str(tmp_path / 'state'), test_command=PYTEST + ' -q', stall_steps=4)
    assert Config(model=TEST_MODEL).max_steps == 0 and Config(model=TEST_MODEL).correction_steps == 0
    model = ScriptedModel([step(call('read_file', path='gibt-es-nicht.py'))] * 20)
    result = Agent(cfg, model, repo).run('Lies')
    assert result.status == 'abgebrochen' and 'Stillstand' in result.report and len(model.requests) == 5


def test_progress_resets_the_stall_count(repo, tmp_path):
    cfg = Config(model=TEST_MODEL, sandbox='none', state_dir=str(tmp_path / 'state'), test_command=PYTEST + ' -q', stall_steps=3)
    for n in range(8):
        (repo / f'f{n}.txt').write_text(f'{n}\n')
    plan = [step(call('read_file', path=f'f{n}.txt')) for n in range(8)]
    plan += [step(call('finish', summary='gelesen', result='keine_aenderung_noetig'))]
    result = Agent(cfg, ScriptedModel(plan), repo).run('Lies alles')
    assert result.status == 'abgeschlossen', result.report


def test_a_no_op_edit_is_a_success_without_a_write(repo, tmp_path):
    ctx = _ctx(repo, tmp_path)
    out = run(ctx, 'edit_file', path='calc.py', old_string='return a - b', new_string='return a - b')
    assert out.startswith('calc.py unverändert') and not ctx.mutations
    with pytest.raises(ToolError, match='nicht gefunden'):
        run(ctx, 'edit_file', path='calc.py', old_string='gibt es nicht', new_string='gibt es nicht')


def test_numbers_are_never_rounded_silently_and_nested_booleans_parse_like_top_level(repo, tmp_path):
    ctx = _ctx(repo, tmp_path)
    with pytest.raises(ToolError, match='ohne Nachkommastellen'):
        run(ctx, 'read_file', path='calc.py', limit=2.5)
    assert 'Zeilen 1–2' in run(ctx, 'read_file', path='calc.py', limit=2.0)
    (repo / 'd.py').write_text('x = 1\nx = 1\n')
    with pytest.raises(ToolError, match='2×'):  # "false" as text is false, not True
        run(ctx, 'multi_edit', path='d.py', edits=[{'old_string': 'x = 1', 'new_string': 'x = 2', 'replace_all': 'false'}])
    assert (repo / 'd.py').read_text() == 'x = 1\nx = 1\n'


def test_documentation_only_changes_need_no_test_run(repo, tmp_path):
    ctx = _ctx(repo, tmp_path)
    (repo / 'README.md').write_text('# Doku\n')
    assert not [f for f in run_checks(ctx.ws, ctx.facts, None, PYTEST, {}) if f.code == 'K5']


def test_a_targeted_green_proof_is_enough_when_the_suite_was_red_before(repo, tmp_path):
    ctx = _ctx(repo, tmp_path)
    ctx.facts.red_before = ['tests/test_other.py::test_alt']
    run(ctx, 'run_tests', select='tests/test_calc.py::test_mul')
    (repo / 'calc.py').write_text((repo / 'calc.py').read_text() + '\n')
    run(ctx, 'run_tests', select='tests/test_calc.py::test_mul')
    assert not [f for f in run_checks(ctx.ws, ctx.facts, None, PYTEST, {}) if f.code == 'K5']


def test_prompt_has_no_rituals_and_names_tool_advice_as_advice(repo):
    from kch.prompt import system_prompt
    text = system_prompt(str(repo))
    assert 'Jede Antwort ruft' not in text and 'Halte zu Beginn' not in text and 'bis grün' not in text
    assert 'Bei längerer Arbeit' in text and 'passende Prüfung' in text
    edit = build_registry().tools['edit_file'].description
    assert 'toleriert' in edit and 'muss exakt' not in edit


# ---- before the release: the effective request is the human's choice -------------------------------------------
def test_reply_budget_never_promises_more_than_the_window(repo, tmp_path):
    cfg = Config(model=TEST_MODEL, sandbox='none', state_dir=str(tmp_path / 'state'), context_window=20000)
    agent = Agent(cfg, ScriptedModel([]), repo)
    assert agent._reply_budget(19500) == 20000 - 19500 - 256 and agent._reply_budget(19900) == 1
    agent.close()


def test_a_prompt_too_large_for_any_reply_is_a_visible_resource_stop(repo, tmp_path):
    cfg = Config(model=TEST_MODEL, sandbox='none', state_dir=str(tmp_path / 'state'), context_window=20000, instructions_max_chars=60000)
    (repo / 'AGENTS.md').write_text('Regel ' * 9000)
    model = ScriptedModel([step(call('finish', summary='x', result='keine_aenderung_noetig'))])
    result = Agent(cfg, model, repo).run('x')
    assert result.status == 'abgebrochen' and 'Kein Platz für eine Antwort' in result.report and not model.requests


def test_extra_body_caps_but_never_replaces_the_dynamic_budget():
    cfg = Config(model=TEST_MODEL, extra_body={'max_tokens': 4096})
    assert request_params(cfg, max_tokens=900)['max_tokens'] == 900
    assert request_params(cfg, max_tokens=9000)['max_tokens'] == 4096


def test_the_chosen_level_wins_over_inherited_switches():
    inherited = Config(model=TEST_MODEL, extra_body={'chat_template_kwargs': {'enable_thinking': False, 'x': 1}})
    sent = request_params(inherited, 'xhigh')['chat_template_kwargs']
    assert sent == {'x': 1, 'reasoning_effort': 'xhigh'}
    other = Config(model='gpt-x', reasoning_effort_via='reasoning_effort', extra_body={'reasoning_effort': 'high'})
    assert 'reasoning_effort' not in request_params(other, 'off')
    assert 'does not know "off"' in effort_note(other, 'off')
    template = Config(model='llama-4', reasoning_effort_via='chat_template_kwargs')  # not the Qwen template
    assert request_params(template, 'high')['chat_template_kwargs']['reasoning_effort'] == 'high'
    # 0.5: no model-name rule either – a Qwen model gets the human's level unchanged
    assert request_params(Config(model=TEST_MODEL), 'high')['chat_template_kwargs']['reasoning_effort'] == 'high'


def test_a_repository_file_cannot_set_the_denkstufe(repo):
    (repo / '.kch.toml').write_text('reasoning_effort = "off"\n')
    with pytest.raises(ValueError, match='reasoning_effort'):
        load_config(repo=repo)


# ---- before the release: paging never skips data or changes the query ---------------------------------------------
def test_a_line_longer_than_a_page_goes_on_with_col(repo, tmp_path):
    ctx = _ctx(repo, tmp_path)
    ctx.inline_chars = 1300
    ident = ctx.store.put('A' * 2500 + '\nzweite', 'lang')
    first = run(ctx, 'read_output', id=ident)
    assert f"read_output(id='{ident}', offset=1, col=1001)" in first
    second = run(ctx, 'read_output', id=ident, offset=1, col=1001)
    assert 'Zeichen 1001–2000 von 2500' in second and 'col=2001' in second
    third = run(ctx, 'read_output', id=ident, offset=1, col=2001)
    assert 'Zeichen 2001–2500' in third and f"read_output(id='{ident}', offset=2)" in third


def test_read_output_fits_the_rest_of_the_step_budget(repo, tmp_path):
    ctx = _ctx(repo, tmp_path)
    ident = ctx.store.put('\n'.join('x' * 50 for _ in range(400)), 'gross')
    ctx.turn_room = 2000
    out = run(ctx, 'read_output', id=ident)
    assert len(out) < 2100 and 'weitere' in out


def test_continuations_keep_every_option(repo, tmp_path):
    ctx = _ctx(repo, tmp_path)
    (repo / 'many.py').write_text(''.join(f'x_{i} = {i}\n' for i in range(120)))
    out = run(ctx, 'search', pattern='x_', glob='many.py', ignore_case=True, limit=50)
    assert "search(pattern='x_', glob='many.py', ignore_case=True, limit=50, offset=51)" in out
    for n in range(5):
        (repo / f'g{n}.py').write_text('')
    out = run(ctx, 'glob', pattern='g*.py', sort='name', limit=2)
    assert "glob(pattern='g*.py', sort='name', limit=2, offset=3)" in out
    (repo / 'calc.py').write_text(''.join(f'z{i} = {i}\n' for i in range(900)))
    git(repo, 'add', 'calc.py')
    out = run(ctx, 'git_diff', staged=True, offset=1, limit=100)
    assert 'staged=True' in out and 'offset=101' in out


def test_a_stored_head_cut_inside_a_line_goes_on_in_that_line(repo, tmp_path):
    from kch.tools import stored_head
    ctx = _ctx(repo, tmp_path)
    ctx.inline_chars = 1500
    out = stored_head(ctx, 'Kopf', 'B' * 5000, 'lang')
    assert 'offset=1, col=' in out


# ---- before the release: a stream without its end is a transport error -------------------------------------------
def test_a_stream_cut_without_its_end_is_not_a_reply():
    chunk = {'choices': [{'delta': {'tool_calls': [{'index': 0, 'id': 'a', 'function': {'name': 'write_file',
                                                                                       'arguments': '{"path": "x'}}]}}]}
    with pytest.raises(StreamCutError):
        _stream_payload([f'data: {json.dumps(chunk)}\n'.encode()], None)
    done = {'choices': [{'delta': {'content': 'ok'}, 'finish_reason': 'stop'}]}
    assert _stream_payload([f'data: {json.dumps(done)}\n'.encode()], None)['choices'][0]['message']['content'] == 'ok'


# ---- before the release: K1 and K10 against the real start state, K11 only when asked -----------------------------
def test_a_path_changed_at_the_start_and_taken_back_counts_as_a_change(repo, tmp_path):
    (repo / 'calc.py').write_text((repo / 'calc.py').read_text() + '\n# vom Menschen\n')
    ws = Workspace(repo)
    ws.base_commit = subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=repo, capture_output=True, text=True).stdout.strip()
    baseline = take_snapshot(ws)
    git(repo, 'checkout', '--', 'calc.py')
    found = [f for f in run_checks(ws, RunFacts(), {'result': 'keine_aenderung_noetig'}, '', baseline) if f.code == 'K1']
    assert found and 'calc.py' in found[0].text


def test_k10_compares_with_the_state_at_the_task_start(repo, cfg):
    (repo / 'calc.py').write_text((repo / 'calc.py').read_text().replace('def add(a, b):', 'def add(a, b, c=0):'))
    plan = [step(call('edit_file', path='calc.py', old_string='return a - b', new_string='return a + b + c')),
            step(call('run_tests')), _done(), _done()]
    result = Agent(cfg, ScriptedModel(plan), repo).run('Repariere add')
    assert not any(f.code == 'K10' for f in result.findings_before), result.report  # c existed at the start


# ---- before the release: background processes and an explicit sandbox ------------------------------------------
def test_a_port_taken_before_the_start_is_no_proof(repo, tmp_path):
    import socket
    from kch.procs import ProcessManager
    ctx = _ctx(repo, tmp_path)
    ctx.procs = ProcessManager(ctx.shell, tmp_path / 'run')
    with socket.socket() as server:
        server.bind(('127.0.0.1', 0))
        server.listen()
        port = server.getsockname()[1]
        out = run(ctx, 'proc_start', command='sleep 5', wait_for=f'port:{port}', timeout_s=2)
    ctx.procs.stop_all()
    assert 'schon vor dem Start belegt' in out


def test_proc_start_binds_cwd_apart_from_the_checked_command(repo, tmp_path):
    from kch.procs import ProcessManager
    ctx = _ctx(repo, tmp_path)
    ctx.procs = ProcessManager(ctx.shell, tmp_path / 'run')
    out = run(ctx, 'proc_start', command='pwd', cwd='tests', wait_for='tests', timeout_s=5)
    ctx.procs.stop_all()
    assert 'Log enthält' in out and (repo / 'tests').as_posix() in ctx.procs.read_log(ctx.procs.get('P1'))


def test_an_explicit_bwrap_that_does_not_run_stops_visibly(repo, monkeypatch):
    monkeypatch.setattr(shutil, 'which', lambda name: '/usr/bin/' + name)
    monkeypatch.setattr(Shell, '_bwrap_works', lambda self: False)
    with pytest.raises(RuntimeError, match='sandbox=bwrap verlangt'):
        Shell(Workspace(repo), 'bwrap')


def test_network_off_without_any_namespace_stops_visibly(repo, monkeypatch):
    from kch import sandbox
    monkeypatch.setattr(sandbox.LocalNet, 'create', classmethod(lambda cls: None))
    with pytest.raises(RuntimeError, match='sandbox_network=false'):
        Shell(Workspace(repo), 'none', network=False)


# ---- before the release: compaction names every stored output; notes status precise ------------------------------
def test_boundary_names_outputs_stored_while_shrinking_the_tail(repo, tmp_path):
    cfg = Config(model=TEST_MODEL, sandbox='none', state_dir=str(tmp_path / 'state'), context_window=40000, keep_recent_tokens=60000,
                 inline_result_chars=40000)
    (repo / 'gross.txt').write_text('\n'.join('y' * 70 for _ in range(260)))
    agent = Agent(cfg, ScriptedModel([step(call('notes_write', text='Stand'))] * 3), repo)
    agent.start_messages('x')
    for n in range(3):
        agent.messages.append(Reply(tool_calls=[call('read_file', path='gross.txt', offset=1 + n)]).message())
        agent._run_tools(Reply(tool_calls=[call('read_file', path='gross.txt', offset=1 + n)]))
    agent._compact(agent.meter.tokens(agent.messages))
    boundary = next(m for m in agent.messages if m.get('_boundary'))['content']
    stored = agent.store.ids()
    assert stored and stored[-1] in boundary, (stored, boundary[:300])
    done = [json.loads(line) for line in (agent.run_dir / 'trace.jsonl').read_text().splitlines()
            if '"notes_turn_done"' in line]
    assert done and done[-1]['ok'] and done[-1]['saved']
    agent.close()


# ---- backlog: dead code gone, a misleading alias replaced by the fact, cleanup never skipped -----------------------
def test_dead_helpers_are_gone_and_notes_read_gets_the_fact():
    from kch import notepad, sandbox
    assert not hasattr(sandbox, 'risky_reason') and not hasattr(notepad.Notepad, 'is_empty')
    with pytest.raises(ToolError) as err:
        build_registry().parse('notes_read', '{}')
    assert 'kein Lesewerkzeug' in str(err.value) and 'Meintest du notes_write' not in str(err.value)


def test_close_goes_on_after_a_failing_resource(repo, cfg, monkeypatch):
    agent = Agent(cfg, ScriptedModel([]), repo)
    closed = []
    monkeypatch.setattr(agent.ctx.procs, 'stop_all', lambda: (_ for _ in ()).throw(RuntimeError('hängt')))
    monkeypatch.setattr(agent.mcp, 'close', lambda: closed.append('mcp'))
    agent.close()
    assert closed == ['mcp'] and agent.closed and agent.trace.closed


# ---- before the release: the browser lives on one thread across tasks --------------------------------------------
def test_browser_tools_of_two_task_threads_and_shutdown_from_a_third(repo, tmp_path):
    from kch.browser import BrowserSession, browser_available
    cfg = Config(model=TEST_MODEL, sandbox='none', state_dir=str(tmp_path / 'state'))
    ok, why = browser_available(cfg)
    if not ok:
        pytest.skip(f'kein Browser: {why}')
    (repo / 'seite.html').write_text('<h1>Hallo</h1>')
    ctx = _ctx(repo, tmp_path, cfg=cfg)
    ctx.browser = BrowserSession(cfg, tmp_path / 'run', repo)
    tools = build_registry(cfg, browser=True).tools
    results, errors = [], []

    def task():
        try:
            results.append(tools['browser_open'].handler(ctx, {'url': (repo / 'seite.html').as_uri()}))
        except Exception as err:  # noqa: BLE001
            errors.append(err)
    for _ in range(2):  # the TUI starts a new worker thread per task
        worker = threading.Thread(target=task)
        worker.start()
        worker.join(60)
    closer = threading.Thread(target=ctx.browser.close)
    closer.start()
    closer.join(60)
    assert not errors and len(results) == 2 and all('Hallo' in r for r in results) and not ctx.browser.running


# ---- review of the fix round (2026-12-07): verified regressions ----------------------------------------------
def test_a_plain_answer_after_a_finish_with_blockers_keeps_the_blockers(repo, cfg):
    plan = [step(call('edit_file', **FIX)),
            step(call('finish', summary='x', result='geaendert', blockers=['API-Schlüssel fehlt'])),
            step(call('run_tests')), step(content='Tests grün.')]
    result = Agent(cfg, ScriptedModel(plan), repo).run('Repariere add')
    assert result.status == 'abgeschlossen_mit_offenen_punkten' and 'API-Schlüssel fehlt' in result.report
    agent = Agent(cfg, ScriptedModel(list(plan)), repo)
    (repo / 'calc.py').write_text((repo / 'calc.py').read_text().replace('a + b', 'a - b'))
    result = agent.ask('Repariere add')
    assert result.status == 'abgeschlossen_mit_offenen_punkten' and 'API-Schlüssel fehlt' in result.report
    agent.close()


def test_repeated_identical_test_runs_are_no_progress_despite_timings(repo, tmp_path):
    cfg = Config(model=TEST_MODEL, sandbox='none', state_dir=str(tmp_path / 'state'), test_command=PYTEST + ' -q', stall_steps=3)
    agent = Agent(cfg, ScriptedModel([]), repo)
    first, second = (call('run_tests'), call('run_tests'))
    second.arguments = first.arguments
    agent.seen_results.clear()
    agent.step_progress = False
    agent._note_progress(first, 'Tests grün (exit 0, 1.2s): x\n2 passed in 0.31s')
    agent.step_progress = False
    agent._note_progress(second, 'Tests grün (exit 0, 1.4s): x\n2 passed in 0.29s')
    assert not agent.step_progress
    agent.close()


def test_undo_of_a_shell_change_keeps_the_file_mode(repo, tmp_path):
    (repo / 'calc.py').chmod(0o664)
    agent = _undo_agent(repo, tmp_path, [step(call('shell', command="sed -i 's/a - b/a + b/' calc.py"))])
    agent.ask('Repariere add')
    agent.undo()
    assert stat.S_IMODE((repo / 'calc.py').stat().st_mode) == 0o664 and 'a - b' in (repo / 'calc.py').read_text()
    agent.close()


def test_a_port_busy_only_outside_the_local_network_is_no_obstacle(repo, tmp_path, monkeypatch):
    import kch.procs as procs
    ctx = _ctx(repo, tmp_path)
    ctx.procs = procs.ProcessManager(ctx.shell, tmp_path / 'run')

    class Net:
        def port_open(self, port, host='127.0.0.1'):
            return False

        def prefix(self):
            return []
    monkeypatch.setattr(ctx.shell, 'localnet', Net(), raising=False)
    monkeypatch.setattr(procs, '_port_open', lambda port, host='127.0.0.1': True)  # taken on the host only
    out = run(ctx, 'proc_start', command='sleep 3', wait_for='port:8765', timeout_s=1)
    ctx.procs.stop_all()
    assert 'schon vor dem Start belegt' not in out
