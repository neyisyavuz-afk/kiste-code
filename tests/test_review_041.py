"""0.4.1: findings of the review of 0.4 – each a fact kch reads, never a rule for the model."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

from kch import prompt
from kch.agent import Agent
from kch.config import Config, effort_sent, load_config
from kch.model import ScriptedModel, effort_fields
from kch.tools import build_registry

from conftest import PYTEST, call, step, TEST_MODEL

FIX = dict(path='calc.py', old_string='    return a - b', new_string='    return a + b')
NOOP = dict(path='calc.py', old_string='    return a * b', new_string='    return b * a')


def _finish(**extra):
    return step(call('finish', **{'summary': 'x', 'result': 'keine_aenderung_noetig', **extra}))


# ---- H1: a red summary line is red, whatever the pipe's exit code says -----------------------------------
@pytest.mark.parametrize('suffix', [' | tail -5', '; echo $?', ' || true'])
def test_shell_test_run_through_a_pipe_with_red_summary_is_red(repo, cfg, suffix):
    plan = [step(call('edit_file', **NOOP)), step(call('shell', command=cfg.test_command + suffix)),
            step(call('finish', summary='fertig', result='geaendert', changed_files=['calc.py']))]
    model = ScriptedModel(plan)
    agent = Agent(cfg, model, repo)
    result = agent.run('Schau')
    run = agent.facts.tests[-1]
    assert run.counts.get('failed') == 1 and run.exit_code != 0, (run.exit_code, run.counts)
    answer = next(m['content'] for m in model.requests[-1]['messages'] if m['role'] == 'tool'
                  and 'als Testlauf erfasst' in m['content'])
    assert answer.startswith('exit 0') and 'Summenzeile rot, als rot erfasst' in answer
    assert any(f.code == 'K5' and 'rot' in f.text for f in result.findings_before)


# ---- M1: the start count follows the permission check, never asks ------------------------------------------
@pytest.mark.parametrize('mode', ['ask', 'plan'])
def test_start_count_not_run_in_ask_mode_or_plan_mode_without_sandbox(repo, cfg, mode):
    cfg.mode = mode
    asked = []
    model = ScriptedModel([_finish()])
    agent = Agent(cfg, model, repo, approver=lambda *a, **k: asked.append(a) or True)
    agent.run('Schau')
    task = model.requests[0]['messages'][1]['content']
    assert 'Testbestand nicht gezählt (Modus' in task and agent.facts.tests_at_start is None
    assert asked == []  # the human was not asked for kch's own count


def test_start_count_runs_in_auto_mode(repo, cfg):
    model = ScriptedModel([_finish()])
    agent = Agent(cfg, model, repo)
    agent.run('Schau')
    assert agent.facts.tests_at_start == 2


# ---- M2: on resume the human's current choice wins -----------------------------------------------------------
def _stored_session(repo, cfg, level):
    agent = Agent(cfg, ScriptedModel([_finish()]), repo)
    agent.set_effort(level)
    agent.ask('Erster')
    agent.close()
    return agent.run_dir


def test_resume_keeps_the_stored_level_without_a_new_choice(repo, cfg):
    run_dir = _stored_session(repo, cfg, 'low')
    resumed = Agent.resume(cfg, ScriptedModel([]), run_dir)
    assert resumed.effort == 'low'
    resumed.close()


def test_resume_effort_flag_wins(repo, cfg, tmp_path):
    run_dir = _stored_session(repo, cfg, 'low')
    explicit = load_config(None, {'reasoning_effort': 'xhigh', 'sandbox': 'none', 'state_dir': cfg.state_dir,
                                  'test_command': cfg.test_command})
    assert explicit.effort_explicit
    resumed = Agent.resume(explicit, ScriptedModel([]), run_dir)
    assert resumed.effort == 'xhigh' and resumed.next_effort == 'xhigh'
    resumed.close()


def test_resume_changed_profile_level_wins(repo, cfg):
    run_dir = _stored_session(repo, cfg, 'low')
    cfg.reasoning_effort = 'medium'  # the profile's level changed since the session was stored
    resumed = Agent.resume(cfg, ScriptedModel([]), run_dir)
    assert resumed.effort == 'medium'
    resumed.close()


def test_effort_explicit_is_no_file_key(tmp_path):
    conf = tmp_path / 'c.toml'
    conf.write_text('[kch]\neffort_explicit = true\n')
    with pytest.raises(ValueError, match='unbekannter Konfigurationsschlüssel'):
        load_config(str(conf))


# ---- M3: the level goes only where the endpoint takes it ------------------------------------------------------
def _profile_cfg(tmp_path, body):
    conf = tmp_path / 'c.toml'
    conf.write_text('[kch]\ndefault_model = "p"\n[models.p]\nbase_url = "http://x/v1"\n' + body)
    return load_config(str(conf))


def test_default_xhigh_is_sent_to_vllm_and_qwen_only(tmp_path):
    assert effort_fields(Config(model=TEST_MODEL), None) == {'chat_template_kwargs': {'reasoning_effort': 'xhigh'}}  # [kch] Qwen
    vllm = _profile_cfg(tmp_path, 'model = "llama"\nprovider = "vllm"\n')
    assert vllm.reasoning_effort == 'xhigh' and effort_fields(vllm, None)['chat_template_kwargs']['reasoning_effort'] == 'xhigh'
    other = _profile_cfg(tmp_path, 'model = "gpt-x"\nprovider = "openai"\n')
    assert other.reasoning_effort == 'xhigh' and effort_fields(other, None) == {} and not effort_sent(other, 'xhigh')
    unnamed = _profile_cfg(tmp_path, 'model = "local-moe-mini"\n')
    assert effort_fields(unnamed, None) == {}
    named = _profile_cfg(tmp_path, 'model = "gpt-x"\nprovider = "openai"\nreasoning_effort_via = "reasoning_effort"\n'
                                   'reasoning_effort_map = { xhigh = "high" }\n')
    assert effort_fields(named, None) == {'reasoning_effort': 'high'} and effort_sent(named, 'xhigh')


def test_status_line_and_report_say_when_the_level_is_not_sent(repo, tmp_path):
    cfg = Config(sandbox='none', state_dir=str(tmp_path / 'state'), test_command=PYTEST + ' -q',
                 model='gpt-x', provider='openai')
    agent = Agent(cfg, ScriptedModel([_finish()]), repo)
    result = agent.run('Schau')
    assert 'Denkstufe xhigh (nicht übertragen)' in result.report
    pytest.importorskip('prompt_toolkit')
    from kch.tui.app import KchTUI
    tui = KchTUI.__new__(KchTUI)
    tui.agent, tui.cfg, tui.effort_choice = agent, cfg, None
    assert '(nicht übertragen)' in tui._effort_fragments()[0][1]
    tui.agent, tui.cfg = None, Config(model=TEST_MODEL)
    assert '(nicht übertragen)' not in tui._effort_fragments()[0][1]


# ---- L1: notes_write of 0.3 ----------------------------------------------------------------------------------
def test_old_notes_write_with_add_and_retire_works():
    registry = build_registry(Config(model=TEST_MODEL))
    _tool, args = registry.parse('notes_write', json.dumps({'state': '## Ziel\nadd fixen', 'add': ['- [ ] Tests'],
                                                             'retire': ['alt']}))
    assert args == {'text': '## Ziel\nadd fixen\n- [ ] Tests'}
    _tool, args = registry.parse('notes_write', json.dumps({'add': ['a', 'b']}))
    assert args == {'text': 'a\nb'}


# ---- L2: the correction has its own budget ------------------------------------------------------------------
def test_correction_gets_its_own_steps_on_top_of_the_budget(repo, tmp_path):
    cfg = Config(model=TEST_MODEL, sandbox='none', state_dir=str(tmp_path / 'state'), test_command=PYTEST + ' -q',
                 max_steps=3, correction_steps=3)
    plan = [step(call('git_status')), step(call('edit_file', **FIX)),
            step(call('finish', summary='fertig', result='geaendert', changed_files=['calc.py'])),  # step 3: findings
            step(call('run_tests')),
            step(call('finish', summary='fertig', result='geaendert', changed_files=['calc.py']))]
    agent = Agent(cfg, ScriptedModel(plan), repo)
    result = agent.run('Repariere add')
    assert result.status == 'abgeschlossen' and result.correction_turns == 1, result.report


# ---- L3: cd before the runner is a part of the tests -----------------------------------------------------
def test_cd_before_the_runner_is_a_selection_unless_configured(repo, tmp_path):
    cfg = Config(model=TEST_MODEL, sandbox='none', state_dir=str(tmp_path / 'state'), test_command=PYTEST + ' -q')
    plan = [step(call('shell', command=f'cd tests && {PYTEST} -q')), _finish()]
    agent = Agent(cfg, ScriptedModel(plan), repo)
    agent.run('Schau')
    assert [t.partial for t in agent.facts.tests] == [True]
    own = f'cd tests && {PYTEST} -q'
    cfg2 = Config(model=TEST_MODEL, sandbox='none', state_dir=str(tmp_path / 'state2'), test_command=own)
    agent = Agent(cfg2, ScriptedModel([step(call('shell', command=own)), _finish()]), repo)
    agent.run('Schau')
    assert [t.partial for t in agent.facts.tests] == [False]


# ---- L4: an unreadable start count is tried once ------------------------------------------------------------
def test_unreadable_start_count_is_not_repeated_on_resume(repo, tmp_path):
    cfg = Config(model=TEST_MODEL, sandbox='none', state_dir=str(tmp_path / 'state'), test_command='pytest-gibt-es-nicht -q')
    agent = Agent(cfg, ScriptedModel([_finish()]), repo)
    first = agent.count_tests_at_start()
    assert 'nicht lesbar' in first and agent.facts.tests_count_tried
    agent.ask('Schau')
    agent.close()
    resumed = Agent.resume(cfg, ScriptedModel([]), agent.run_dir)
    calls = []
    original = resumed.shell.run
    resumed.shell.run = lambda *a, **k: calls.append(a) or original(*a, **k)
    assert resumed.count_tests_at_start() == '' and calls == []
    resumed.close()


# ---- L5: bench ----------------------------------------------------------------------------------------------
RUNNER = Path(__file__).resolve().parents[1] / 'bench' / 'runner' / 'run_bench.py'


def test_bench_reps_hold_in_counterbalance_and_levers_are_gone(tmp_path):
    out = subprocess.run([sys.executable, str(RUNNER), '--dry-run', '--tasks', 'T05-cli-csv,T01-bugfix-billing',
                          '--reps', '3', '--order', 'counterbalance', '--b-harness', 'kch', '--a-label', 'A',
                          '--b-label', 'B'], capture_output=True, text=True, cwd=tmp_path, check=True).stdout.splitlines()
    rows = [' '.join(line.split()[:3]) for line in out]
    assert rows == ['T05-cli-csv A 1', 'T05-cli-csv B 1', 'T05-cli-csv B 2', 'T05-cli-csv A 2', 'T05-cli-csv A 3',
                    'T05-cli-csv B 3', 'T01-bugfix-billing B 1', 'T01-bugfix-billing A 1', 'T01-bugfix-billing A 2',
                    'T01-bugfix-billing B 2', 'T01-bugfix-billing B 3', 'T01-bugfix-billing A 3']
    bad = subprocess.run([sys.executable, str(RUNNER), '--dry-run', '--tasks', 'T05-cli-csv', '--b-levers',
                          'no_echo=false'], capture_output=True, text=True, cwd=tmp_path)
    assert bad.returncode != 0 and '--b-levers' in bad.stderr  # 0.4.3: old variants via a pinned --b-kch


# ---- answer without finish: the final check's facts once ----------------------------------------------------
def test_plain_answer_with_findings_gets_one_factual_answer(repo, cfg):
    plan = [step(call('edit_file', **FIX)), step(content='Fertig, add ist repariert.'),
            step(content='Immer noch fertig.')]
    model = ScriptedModel(plan)
    agent = Agent(cfg, model, repo)
    agent.run('Repariere add')
    told = [m['content'] for m in model.requests[-1]['messages'] if m['role'] == 'user'
            and m['content'].startswith('[Antwort ohne finish]')]
    assert len(told) == 1 and '[K5]' in told[0] and '[K0, Hinweis]' in told[0]
    assert len(model.requests) == 3  # one answer, then the task ends as before


def test_plain_answer_with_findings_may_still_finish(repo, cfg):
    plan = [step(call('edit_file', **FIX)), step(content='Fertig.'), step(call('run_tests')),
            step(call('finish', summary='add repariert', result='geaendert', changed_files=['calc.py']))]
    agent = Agent(cfg, ScriptedModel(plan), repo)
    result = agent.run('Repariere add')
    assert result.status == 'abgeschlossen', result.report


def test_plain_answer_without_changes_is_asked_once_for_finish(repo, cfg):
    """0.4.4 (Blocker 5): kch run never takes a plain answer without any change as success unasked; one correction,
    then a finish with keine_aenderung_noetig ends an answer-only task cleanly."""
    model = ScriptedModel([step(content='Das Repository enthält calc.py.'),
                           step(call('finish', summary='calc.py und Tests', result='keine_aenderung_noetig'))])
    result = Agent(cfg, model, repo).run('Was ist hier?')
    assert len(model.requests) == 2 and result.status == 'abgeschlossen', result.report
    assert prompt.PLAIN_END_OPEN.split('{')[0] in json.dumps(model.requests[-1]['messages'], ensure_ascii=False)
    model = ScriptedModel([step(content='Erledigt.'), step(content='Wirklich erledigt.')])
    result = Agent(cfg, model, repo).run('Repariere add')
    assert result.status == 'abgeschlossen_mit_offenen_punkten' and '[K0]' in result.report


# ==== second review of 0.4 ====================================================================================
# 1. collect-only at the start: plain command, kch's own time limit, bound to the permissions
def test_start_count_only_for_a_plain_test_command(repo, tmp_path):
    cfg = Config(model=TEST_MODEL, sandbox='none', state_dir=str(tmp_path / 'state'), test_command=f'cd . && {PYTEST} -q')
    model = ScriptedModel([_finish()])
    agent = Agent(cfg, model, repo)
    agent.run('Schau')
    assert agent.facts.tests_at_start is None and 'Testbestand' not in model.requests[0]['messages'][1]['content']


def test_start_count_has_a_time_limit(repo, tmp_path, monkeypatch):
    import kch.agent as agent_module
    monkeypatch.setattr(agent_module, 'COLLECT_TIMEOUT_S', 1)
    slow = f'{sys.executable} -c "__import__(\'time\').sleep(30)" pytest'
    cfg = Config(model=TEST_MODEL, sandbox='none', state_dir=str(tmp_path / 'state'), test_command=slow)
    agent = Agent(cfg, ScriptedModel([]), repo)
    assert agent.count_tests_at_start() == 'Testbestand beim Start: nicht gezählt (Zeitgrenze)'
    assert agent.count_tests_at_start() == ''  # tried once
    agent.close()


@pytest.mark.parametrize('rules', [{'deny_commands': ['--collect-only']}, {'permissions': {'ask': ['shell~collect-only']}}])
def test_start_count_respects_deny_and_ask_rules(repo, tmp_path, rules):
    cfg = Config(sandbox='none', state_dir=str(tmp_path / 'state'), test_command=PYTEST + ' -q', **rules)
    asked = []
    agent = Agent(cfg, ScriptedModel([]), repo, approver=lambda *a, **k: asked.append(a) or True)
    assert agent.count_tests_at_start() == 'Testbestand nicht gezählt (Berechtigungsregel)' and asked == []
    agent.close()


# 2. tool descriptions follow the levers (the arms of an A/B never mix)
# 3. the runner only at the start of a part of the command; more selections
def test_runner_only_at_the_start_of_a_command_part(repo, cfg):
    from kch.facts import cargo_filter, is_test_command
    for command in ('pytest -q', 'cd sub && pytest', 'uv run pytest', 'python3 -m pytest', 'ls; pytest -x',
                    'timeout 60 pytest', 'FOO=1 .venv/bin/pytest', 'cargo test', 'go test ./...'):
        assert is_test_command(command), command
    for command in ('grep -rn pytest docs/', 'echo pytest', 'cat pytest.ini', 'pip install pytest',
                    'python script.py -m pytest'):
        assert not is_test_command(command), command
    assert cargo_filter('cargo test parse_') and cargo_filter('cargo test -p core -- name')
    assert not cargo_filter('cargo test -q') and not cargo_filter('cargo test -p core -- --nocapture')
    (repo / 'docs').mkdir()
    (repo / 'docs' / 'log.txt').write_text('pytest: 3 passed in 0.12s\n')
    plan = [step(call('shell', command='grep -rn pytest docs/')),
            step(call('shell', command=f'{PYTEST} -q --lf')), _finish()]
    agent = Agent(cfg, ScriptedModel(plan), repo)
    agent.run('Schau')
    assert [(t.command.endswith('--lf'), t.partial) for t in agent.facts.tests] == [(True, True)]


def test_run_tests_cargo_filter_and_last_failed_are_selections():
    from kch.tools import is_selection
    assert is_selection({'args': 'parse_'}, 'cargo test') and is_selection({'args': '--sw'}, 'pytest -q')
    assert not is_selection({'args': '-q'}, 'cargo test')


# 4. calls behind finish in the same reply
def test_finish_finish_does_not_skip_the_correction(repo, cfg):
    done = dict(summary='fertig', result='geaendert', changed_files=['calc.py'])
    plan = [step(call('edit_file', **FIX)), step(call('finish', **done), call('finish', **done)),
            step(call('run_tests')), step(call('finish', **done))]
    model = ScriptedModel(plan)
    result = Agent(cfg, model, repo).run('Repariere add')
    tools = [m['content'] for m in model.requests[2]['messages'] if m['role'] == 'tool']
    assert tools[-2].startswith('Noch nicht abgeschlossen') and tools[-1] == 'nicht ausgeführt: nach finish'
    assert result.correction_turns == 1 and result.status == 'abgeschlossen', result.report


def test_calls_after_an_accepted_finish_are_not_run(repo, cfg):
    model = ScriptedModel([step(call('finish', summary='x', result='keine_aenderung_noetig'),
                                call('write_file', path='neu.txt', content='x'))])
    agent = Agent(cfg, model, repo)
    agent.run('Schau')
    assert not (repo / 'neu.txt').exists()
    assert agent.messages[-1]['content'] == 'nicht ausgeführt: nach finish'


# 5. K2 was deleted in 0.4.2 (the test run covers it): an unread change is no finding
def test_k2_is_gone(repo, cfg):
    from kch.finalcheck import run_checks
    agent = Agent(cfg, ScriptedModel([]), repo)
    (repo / 'calc.py').write_text((repo / 'calc.py').read_text() + '\n# x\n')
    assert not [f for f in run_checks(agent.ws, agent.facts, None, cfg.test_command, agent.baseline) if f.code == 'K2']
    agent.close()


# 6. H4: the diff stat and the list of new files are bounded too
def test_boundary_stat_and_new_files_are_bounded(repo, cfg):
    from conftest import git
    from kch.agent import BOUNDARY_FACTS_CHARS
    pkg = repo / ('sehr_langer_paketname_' * 3)
    pkg.mkdir()
    for i in range(60):
        (pkg / f'modul_mit_langem_namen_{i:03}.py').write_text(f'def f{i}():\n    return {i}\n')
    git(repo, 'add', '-A')
    git(repo, '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', 'commit', '-q', '-m', 'viele')
    agent = Agent(cfg, ScriptedModel([]), repo)
    for i in range(60):
        (pkg / f'modul_mit_langem_namen_{i:03}.py').write_text(f'def f{i}():\n    return {i + 1}\n')
        (pkg / f'neu_mit_langem_namen_{i:03}.py').write_text('x = 1\n')
    text = agent.boundary_structure()
    assert 'weitere geänderte Datei(en): git_diff zeigt sie' in text
    assert 'weitere neue Datei(en): git_status zeigt sie' in text
    assert len(text) < BOUNDARY_FACTS_CHARS + 600, len(text)
    agent.close()


# 7. notepad of 0.3: an old state={…} keeps the rest of the notes
def test_old_state_call_replaces_only_its_section(repo, cfg):
    agent = Agent(cfg, ScriptedModel([]), repo)
    agent.notepad.write('## Ziel\nadd reparieren\n\n## Notizen\n- calc.py:2')
    tool, args = agent.registry.parse('notes_write', json.dumps({'state': {'ziel': 'weiter', 'plan': '1. testen'},
                                                                 'add': ['neu'], 'retire': ['N1']}))
    tool.handler(agent.ctx, args)
    assert agent.notepad.text == '## Ziel\nweiter\n\n## Notizen\n- calc.py:2\n- neu\n\n## Plan\n1. testen'
    agent.close()


# 8. low
def test_report_separates_human_refusals_from_kch_refusals(repo, cfg):
    from kch.sandbox import deny_all
    plan = [step(call('shell', command='sudo true')), step(call('shell', command='git push origin main')), _finish()]
    result = Agent(cfg, ScriptedModel(plan), repo, approver=deny_all).run('Schau')
    kch_part = result.report.split('## Abgelehnte Aktionen (von kch)', 1)[1].split('\n## ', 1)[0]
    human_part = result.report.split('## Vom Menschen abgelehnt', 1)[1].split('\n## ', 1)[0]
    assert 'NICHT zugestimmt' not in kch_part
    assert ('NICHT zugestimmt' in human_part) or human_part.strip() == 'keine'


def test_human_refusal_lands_in_its_own_section(repo, cfg):
    class No:
        denied = False

        def __call__(self, *a, **k):
            self.denied = True
            return False
    plan = [step(call('shell', command='git push origin main')), _finish()]
    result = Agent(cfg, ScriptedModel(plan), repo, approver=No()).run('Schau')
    kch_part = result.report.split('## Abgelehnte Aktionen (von kch)', 1)[1].split('\n## ', 1)[0]
    human_part = result.report.split('## Vom Menschen abgelehnt', 1)[1].split('\n## ', 1)[0]
    assert 'git push' in human_part and kch_part.strip() == 'keine', result.report


def test_git_diff_limit_without_offset_pages(repo, cfg):
    (repo / 'calc.py').write_text(''.join(f'x{i} = {i}\n' for i in range(2000)))
    agent = Agent(cfg, ScriptedModel([]), repo)
    tool, args = agent.registry.parse('git_diff', json.dumps({'limit': 5}))
    text = tool.handler(agent.ctx, args)
    assert text.startswith('Diff Zeilen 1–5 von'), text[:200]
    agent.close()


def test_finalcheck_names_the_real_module():
    from kch import finalcheck
    assert 'testfacts' not in finalcheck.__doc__ and 'kch/facts.py' in finalcheck.__doc__
