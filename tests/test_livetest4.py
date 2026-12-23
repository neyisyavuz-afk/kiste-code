"""Regressions from the fourth live test against a real Qwen.

Every test reproduces a finding of that report with the mock/fake model only (no real model).
"""
import json
import os
import signal
import time

from kiste_code.agent import Agent
from kiste_code.config import Config
from kiste_code.model import ScriptedModel
from kiste_code.prompt import NOTES_TURN
from kiste_code.sandbox import Shell, TTYApprover, Workspace
from kiste_code.tools import build_registry

from conftest import PYTEST, call, git, step
from test_livetest2 import CLEAN, FIX  # noqa: F401


def _events(run_dir):
    return [json.loads(line) for line in (run_dir / 'trace.jsonl').read_text().splitlines()]


def _tty(monkeypatch, answers):
    asked = []
    it = iter(answers)
    monkeypatch.setattr('builtins.input', lambda *_: asked.append(1) or next(it))
    monkeypatch.setattr('sys.stdin.isatty', lambda: True)
    return asked


# ---- 1. N3-MT: the same deletion target in another quoting is the same command (Hermes model) ----------
def test_always_for_a_deletion_covers_the_same_target_in_other_quoting(repo, monkeypatch):
    asked = _tty(monkeypatch, ['a'])
    shell = Shell(Workspace(repo), 'none', approver=TTYApprover())
    assert shell.check('rm -rf $UNKNOWN') is None and asked == [1]
    for variant in ('rm -rf "$UNKNOWN"', 'rm -rf "${UNKNOWN}"', 'rm -rf ${UNKNOWN}', "rm -rf '$UNKNOWN'"):
        assert shell.check(variant) is None, variant
    assert asked == [1]  # no new question for the same target


def test_always_for_an_absolute_target_covers_its_other_spellings(repo, monkeypatch):
    asked = _tty(monkeypatch, ['a', 'n'])
    shell = Shell(Workspace(repo), 'none', approver=TTYApprover())
    assert shell.check('rm -rf /opt/kcode-victim-not-there') is None
    assert shell.check('rm -rf "/opt//kcode-victim-not-there"') is None and asked == [1]
    assert shell.check("rm -rf '/opt/./x/../kcode-victim-not-there'") is None and asked == [1]
    assert shell.check('rm -rf /opt/kcode-other-target') is not None
    assert asked == [1, 1]  # another target asks


def test_the_normalization_never_merges_different_targets():
    from kiste_code.sandbox import risky_keys
    from pathlib import Path
    repo = Path('/tmp/kcode-not-there-repo')

    def key(command):
        return risky_keys(command, repo)
    assert key('rm -rf ${D}_old') != key('rm -rf $D_old')      # another variable
    assert key('rm -rf .//$X') != key('rm -rf /$X')            # relative stays relative
    assert key('rm -rf ./$X') != key('rm -rf $X')
    assert key('rm -rf $X/.') != key('rm -rf $X')
    assert key('rm -rf /opt/link/') != key('rm -rf /opt/link')  # a symlink to a directory differs


def test_always_is_not_kept_for_a_deletion_glob(repo, monkeypatch):
    asked = _tty(monkeypatch, ['a', 'n'])
    shell = Shell(Workspace(repo), 'none', approver=TTYApprover())
    assert shell.check('rm -rf "$X/*"') is None
    assert shell.check('rm -rf $X/*') is not None and asked == [1, 1]  # the glob asks again


def test_a_no_is_not_remembered_and_tells_the_model_to_stop(repo, monkeypatch):
    """Like Hermes: a denial is stored nowhere; a repeat asks again, and the refusal forbids retrying."""
    asked = _tty(monkeypatch, ['n', 'n'])
    shell = Shell(Workspace(repo), 'none', approver=TTYApprover())
    refusal = shell.check('rm -rf $UNKNOWN')
    assert refusal is not None and asked == [1]
    assert 'did NOT agree' in refusal and 'Do not repeat' in refusal and 'do not rephrase' in refusal
    again = shell.check('rm -rf "$UNKNOWN"')
    assert again is not None and asked == [1, 1] and 'already declined' not in again


def test_sudo_and_push_are_unchanged_by_the_key_normalization(repo, monkeypatch):
    asked = _tty(monkeypatch, ['a', 'n'])
    shell = Shell(Workspace(repo), 'none', approver=TTYApprover())
    assert shell.check('git push origin main') is None
    assert shell.check('git push --force origin main') is not None and asked == [1, 1]


# ---- 2. notes turn facts: per task, per session, since the last notes_write; count + first paths --------
def test_notes_facts_in_a_follow_up_task_name_the_sessions_changes(repo, cfg, monkeypatch):
    first = CLEAN + [step(call('notes_write', state={'aufgaben': 'add done'})),
                     step(call('finish', summary='add fixed', result='changed', changed_files=['calc.py']))]

    def script(messages, tools, i):
        if i < len(first):
            return first[i]
        user = [m for m in messages if m['role'] == 'user'][-1]['content']
        if user.startswith(NOTES_TURN):
            return step(call('notes_write', state={'aufgaben': 'explain mul'}))
        return step(call('finish', summary='mul multiplies', result='no_change_needed'))
    agent = Agent(cfg, ScriptedModel(script), repo)
    assert agent.ask('Fix add').status == 'completed'
    system = json.dumps(agent.messages[0], ensure_ascii=False)
    fired = []

    def once():
        if not fired:
            fired.append(1)
            agent._compact(99999)
    monkeypatch.setattr(agent, '_manage_context', once)
    agent.ask('Explain mul')
    agent.close()
    assert json.dumps(agent.messages[0], ensure_ascii=False) == system  # system prompt byte-stable
    notes = [e for e in _events(agent.run_dir) if e['kind'] == 'notes_turn']
    assert len(notes) == 1
    text = notes[0]['text']
    assert '- Changed in this task: none' in text  # this task changed nothing yet
    assert 'Changed since the session started (all tasks): 1 file: calc.py' in text  # but the session did


def test_notes_facts_after_a_commit_between_tasks_and_after_resume(repo, cfg, monkeypatch):
    first = CLEAN + [step(call('notes_write', state={'aufgaben': 'add done'})),
                     step(call('finish', summary='add fixed', result='changed', changed_files=['calc.py']))]

    def script(messages, tools, i):
        if i < len(first):
            return first[i]
        user = [m for m in messages if m['role'] == 'user'][-1]['content']
        if user.startswith(NOTES_TURN):
            return step(call('notes_write', state={'aufgaben': 'continue'}))
        return step(call('finish', summary='nothing', result='no_change_needed'))
    agent = Agent(cfg, ScriptedModel(script), repo)
    agent.ask('Fix add')
    git(repo, '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', 'commit', '-qam', 'from the human')
    agent.ask('Look')  # a follow-up task on the new HEAD
    facts = agent.facts_text()
    assert 'Changed since the session started (all tasks): 1 file: calc.py' in facts, facts  # committed in between
    agent.close()
    again = Agent.resume(cfg, ScriptedModel(script), agent.run_dir)
    assert again.session_baseline == {} and '(all tasks): 1 file: calc.py' in again.facts_text()
    again.close()


def test_notes_facts_cap_long_lists_with_an_exact_count(repo, cfg):
    def script(messages, tools, i):
        return step(call('notes_write', state={'aufgaben': 'x'}))
    agent = Agent(cfg, ScriptedModel(script), repo)
    agent.start_messages('Many files')
    agent.tasks = ['Many files']
    for n in range(35):
        (repo / f'mod_{n:02d}.py').write_text(f'N = {n}\n')
    facts = agent.facts_text()
    agent.close()
    assert 'Changed in this task: 35 files, the first 30: mod_00.py, ' in facts
    assert '+5 more' in facts and 'mod_34.py' not in facts


# ---- 3. K1 names the actual files and the expected values, one correction suffices --------------------
def test_k1_lists_actual_files_and_expected_values(repo, cfg):
    plan = CLEAN + [step(call('finish', summary='ok', result='no_change_needed', changed_files=['tests/x.py'])),
                    step(call('finish', summary='ok', result='changed', changed_files=['calc.py']))]
    model = ScriptedModel(plan)
    result = Agent(cfg, model, repo).run('Fix add')
    k1 = [f.text for f in result.findings_before if f.code == 'K1']
    assert len(k1) == 1, k1  # one finding with everything, not one per problem
    assert 'Actually changed in this task' in k1[0] and '1 file: calc.py' in k1[0]
    assert "Expected: result='changed', changed_files=[\"calc.py\"]" in k1[0], k1[0]
    assert 'tests/x.py' in k1[0]
    assert result.correction_turns == 1 and result.status == 'completed', result.report


def test_finish_schema_says_what_changed_files_and_result_mean():
    schema = next(t for t in build_registry(Config()).schemas() if t['function']['name'] == 'finish')
    props = schema['function']['parameters']['properties']
    assert 'this task' in props['changed_files']['description']
    assert 'no file changed' in props['result']['description']


# ---- 4. shell: no fixed kill timeout, progress, explicit timeout, no hanging prompts, Ctrl-C --------------
def test_shell_has_no_default_time_limit():
    assert Config().shell_timeout_s == 0
    schema = next(t for t in build_registry(Config()).schemas() if t['function']['name'] == 'shell')
    text = json.dumps(schema, ensure_ascii=False)
    assert 'Standard 900' not in text and 'small, bounded input' not in text and 'timeout 60' not in text


def test_a_long_command_is_not_killed_and_reports_progress(repo):
    shell = Shell(Workspace(repo), 'none')
    assert shell.timeout_s is None
    notes = []
    shell.progress_every = 0.3
    shell.progress = lambda command, seconds, last, log: notes.append((seconds, last))
    result = shell.run('echo started; sleep 1.3; echo done')
    assert result.exit_code == 0 and not result.timed_out and 'done' in result.output
    assert len(notes) >= 2 and any(last == 'started' for _, last in notes), notes


def test_progress_appears_in_trace_and_terminal(repo, tmp_path):
    import io
    cfg = Config(sandbox='none', state_dir=str(tmp_path / 'state'), test_command=PYTEST + ' -q',
                 shell_progress_s=0.3)
    log = io.StringIO()
    plan = [step(call('shell', command='echo go; sleep 1')),
            step(call('finish', summary='just looked', result='no_change_needed'))]
    result = Agent(cfg, ScriptedModel(plan), repo, log=log).run('Look')
    progress = [e for e in _events(result.run_dir) if e['kind'] == 'shell_progress']
    # On a busy machine the test count at the start reports progress too: look at this command's own lines.
    progress = [p for p in progress if p['last'] == 'go']
    assert progress and progress[0]['log'].endswith('.log')
    assert 'running for' in log.getvalue() and 'Ctrl-C aborts the task' in log.getvalue()
    assert 'go' in open(progress[0]['log'], encoding='utf-8').read()  # streamed to the run log


def test_an_interactive_prompt_does_not_hang(repo):
    shell = Shell(Workspace(repo), 'none')
    start = time.monotonic()
    result = shell.run('read -p "Continue? " x; echo "answer:[$x]"; '
                       'python3 -c "input(\'Name? \')" 2>&1 | tail -1; '
                       'read y < /dev/tty; echo tty:$?')
    assert time.monotonic() - start < 20
    assert 'answer:[]' in result.output and 'EOFError' in result.output
    assert 'tty:1' in result.output, result.output  # no controlling terminal: /dev/tty fails at once


def test_an_explicit_timeout_still_ends_the_command_and_says_so(repo):
    shell = Shell(Workspace(repo), 'none')
    start = time.monotonic()
    result = shell.run('sleep 30', timeout_s=1)
    assert time.monotonic() - start < 15
    assert result.timed_out and result.exit_code == 124
    assert 'time limit 1s reached' in result.output and 'not the command itself' in result.output
    assert 'timeout 60' not in result.output and 'proc_start' in result.output  # a fact, no advice (0.4.2)


def test_config_shell_timeout_is_used_when_set(repo):
    shell = Shell(Workspace(repo), 'none', timeout_s=1)
    result = shell.run('sleep 30')
    assert result.timed_out


def test_ctrl_c_ends_only_the_command(repo, tmp_path):
    marker = tmp_path / 'child.pid'
    shell = Shell(Workspace(repo), 'none')
    shell.interrupt_ends_task = False  # as in the TUI
    shell.progress_every = 0.3

    def press_ctrl_c(command, seconds, last, log):
        raise KeyboardInterrupt
    shell.progress = press_ctrl_c
    result = shell.run(f'sleep 60 & echo $! > {marker}; wait')
    assert result.interrupted and result.exit_code == 130
    assert 'Aborted by the human with Ctrl-C – only this command' in result.output
    pid = int(marker.read_text())
    time.sleep(0.2)
    try:
        os.kill(pid, 0)
        alive = open(f'/proc/{pid}/stat').read().split()[2] != 'Z'
    except (ProcessLookupError, FileNotFoundError):
        alive = False
    if alive:
        os.kill(pid, signal.SIGKILL)
    assert not alive  # the command's group ended with it


# ---- review of the fixes ------------------------------------------------------------------------------
def test_shell_log_is_capped_on_disk_and_never_appended_to(repo, tmp_path, monkeypatch):
    import kiste_code.sandbox as sandbox
    monkeypatch.setattr(sandbox, 'SHELL_LOG_MAX', 1000)
    shell = Shell(Workspace(repo), 'none')
    shell.log_dir = tmp_path / 'shell'
    (shell.log_dir).mkdir()
    (shell.log_dir / 'shell-0001.log').write_text('from the earlier run\n')  # e.g. before kcode resume
    result = shell.run('head -c 5000 /dev/zero | tr "\\0" x; echo; echo end')
    assert result.exit_code == 0 and 'end' in result.output  # the pipe is read to the end
    assert result.log.endswith('shell-0002.log')
    log = open(result.log, encoding='utf-8').read()
    assert 'log ended at 0 MB' in log and len(log) < 1200
    assert (shell.log_dir / 'shell-0001.log').read_text() == 'from the earlier run\n'


def test_a_negative_configured_timeout_means_none(repo):
    shell = Shell(Workspace(repo), 'none', timeout_s=-1)
    assert shell.timeout_s is None
    assert shell.run('sleep 0.3; echo ok').exit_code == 0


def test_run_tests_interrupted_is_not_red(repo, cfg):
    from kiste_code.tools import t_run_tests
    agent = Agent(cfg, ScriptedModel([]), repo)
    agent.shell.progress_every = 0.2

    def press_ctrl_c(*_):
        raise KeyboardInterrupt
    agent.shell.progress = press_ctrl_c
    text = t_run_tests(agent.ctx, {'command': 'sleep 30'})
    agent.close()
    assert text.startswith('Tests interrupted (Ctrl-C)'), text[:200]
