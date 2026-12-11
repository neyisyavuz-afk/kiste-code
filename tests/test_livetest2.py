"""Regressions from the second live test against a real Qwen.

Every test reproduces a finding of that report with the mock/fake model only (no real model).
"""
import json
import os
from pathlib import Path

import pytest

from kiste_code.agent import Agent
from kiste_code.checkpoints import Checkpoints
from kiste_code.cli import main
from kiste_code.config import Config
from kiste_code.model import ScriptedModel
from kiste_code.prompt import NOTES_TURN
from kiste_code.sandbox import Shell, Workspace
from kiste_code.tools import build_registry

from conftest import PYTEST, call, git, step, TEST_MODEL

FIX = dict(path='calc.py', old_string='    return a - b', new_string='    return a + b')
CLEAN = [step(call('edit_file', **FIX)), step(call('run_tests'), call('git_diff'))]


def _cli_run(repo, tmp_path, monkeypatch, plan, task='Fix add', extra=()):
    import kiste_code.cli as cli
    monkeypatch.setattr(cli, 'OpenAIChatModel', lambda c: ScriptedModel(plan))
    code = main(['run', task, '--repo', str(repo), '--state-dir', str(tmp_path / 'state'), '--sandbox', 'none',
                 '--quiet', '--non-interactive', '--test-command', PYTEST + ' -q -p no:cacheprovider', *extra])
    report = sorted((tmp_path / 'state').glob('*/report.md'))[-1].read_text()
    return code, report


# ---- 1. blockers make a task open, hints do not ------------------------------------------------------
def test_hints_do_not_make_a_solved_task_open(repo, tmp_path, monkeypatch):
    """A4/A6: a cosmetic favicon 404 or a pre-existing gap of the test env is a hint, not open work."""
    plan = CLEAN + [step(call('finish', summary='add fixed, tests green', result='geaendert', changed_files=['calc.py'],
                              hints=['favicon.ico 404 (cosmetic)', 'asgiref missing in .venv (already before)']))]
    code, report = _cli_run(repo, tmp_path, monkeypatch, plan)
    assert code == 0, report
    assert report.startswith('# Report – completed\n')
    hints = report.split('## Hints', 1)[1].split('##', 1)[0]
    assert 'favicon.ico 404' in hints and 'asgiref missing' in hints
    assert report.split('## Open points', 1)[1].split('##', 1)[0].strip() == 'none'


@pytest.mark.parametrize('finish', [dict(result='keine_aenderung_noetig', blockers=['Commit needs permission']),
                                    dict(result='keine_aenderung_noetig', open_points=['Commit needs permission']),
                                    dict(result='offen')])
def test_blockers_or_result_offen_give_status_and_exit_1(repo, tmp_path, monkeypatch, finish):
    code, report = _cli_run(repo, tmp_path, monkeypatch, [step(call('finish', summary='x', **finish))], 'Commit')
    assert code == 1
    assert report.startswith('# Report – completed with open points')
    if 'result' in finish and len(finish) > 1:
        assert 'Commit needs permission' in report.split('## Open points', 1)[1].split('##', 1)[0]


def test_hints_over_http_in_the_qwen3_coder_format(repo, tmp_path):
    """The 27B writes array parameters as text in <parameter=…>; vLLM converts them by the schema."""
    import sys
    from fake_qwen import FakeQwen, xml_call
    from kiste_code.model import OpenAIChatModel
    plan = [xml_call('edit_file', **FIX), xml_call('run_tests') + xml_call('git_diff'),
            xml_call('finish', summary='add fixed', result='geaendert', changed_files=['calc.py'],
                     hints=['favicon.ico 404 (cosmetic)'])]
    server = FakeQwen(lambda body, i: plan[min(i, 2)])
    try:
        cfg = Config(model=TEST_MODEL, sandbox='none', state_dir=str(tmp_path / 'state'), base_url=server.url,
                     test_command=f'{sys.executable} -m pytest -q -p no:cacheprovider')
        result = Agent(cfg, OpenAIChatModel(cfg, retries=0), repo).run('Fix add')
    finally:
        server.close()
    assert result.status == 'abgeschlossen', result.report
    assert '- favicon.ico 404 (cosmetic)' in result.report.split('## Hints', 1)[1]


def test_finish_schema_separates_blockers_and_hints_and_prompt_is_stable(repo, cfg):
    finish = next(t for t in build_registry().schemas() if t['function']['name'] == 'finish')['function']
    props = finish['parameters']['properties']
    assert {'blockers', 'hints'} <= set(props) and 'open_points' not in props
    assert 'human' in props['blockers']['description'] and 'before' in props['hints']['description']
    prompts = []
    for _ in range(2):
        model = ScriptedModel([step(call('finish', summary='x', result='keine_aenderung_noetig'))])
        Agent(cfg, model, repo).run('Look')
        prompts.append(model.requests[0]['messages'][0]['content'])
    assert prompts[0] == prompts[1]
    assert 'blockers' in prompts[0] and 'hints' in prompts[0] and 'open_points' not in prompts[0]


# ---- 2. a directory the same command made with mktemp is the session's own ------------------------
@pytest.mark.parametrize('command', [
    'd=$(mktemp -d) && rm -rf $d',
    'd="$(mktemp -d)"; rm -rf "$d"',
    'TMP=$(mktemp -d -t kcode.XXXX); cp calc.py "$TMP"/ && rm -rf "${TMP}"',
    'd=`mktemp -d`; rm -rf $d/sub',
    'f=$(mktemp); echo x > $f; rm -f $f',
    'd=$(mktemp -d); cd $d && rm -rf build',
    'd=$(mktemp -d); find $d -type d -delete',
])
def test_delete_of_a_mktemp_path_from_the_same_command_does_not_ask(repo, command):
    asked = []
    shell = Shell(Workspace(repo), 'none', approver=lambda c, r: asked.append(c) or False)
    assert shell.check(command) is None and asked == []


@pytest.mark.parametrize('command', [
    'rm -rf $d',                                    # unknown variable
    'rm -rf $d; d=$(mktemp -d)',                    # assigned only after the deletion
    'd=$(mktemp -d); d=$HOME; rm -rf $d',           # reassigned to something unknown
    'd=$(mktemp -d); rm -rf $d/..',                 # leaves the new directory
    'd=$(mktemp -u); rm -rf $d',                    # dry run: nothing was created
    'd=/home/kcode-foreign && rm -rf $d',             # resolved literal outside
    'd=$(mktemp -d); cd $d/.. && rm -rf x',
    'd=$(mktemp -d); rm -rf $d*',                   # a glob on the name reaches other paths
    'd=$(mktemp -d); rm -rf ${d}x',                 # a different path that only starts like it
    'd=$(mktemp -d); e=$d/../../home; rm -rf $e',   # resolved, but outside
    # review: anything attached to or inside the substitution, and other ways to set the name
    'd=$(mktemp -d)/.. && rm -rf $d',
    'd=`mktemp -d`/.. ; rm -rf $d',
    'd=$(mktemp -d)$(echo /../..) && rm -rf $d',
    'd=$(mktemp -d; echo /etc) && rm -rf $d',
    'd=$(mktemp -d && echo /home) && rm -rf $d',
    'd=$(mktemp -d | xargs dirname) && rm -rf $d',
    'd=$(mktemp -d); d+=/../../etc; rm -rf $d',
    'd=$(mktemp -d); read d </tmp/x; rm -rf $d',
    'd=$(mktemp -d); printf -v d /etc; rm -rf $d',
    'd=$(mktemp -d) && unset d && rm -rf $d/x',
    'd=$(mktemp -du) && rm -rf $d',
    'd=$(mktemp -d); for d in /etc; do rm -rf $d; done',
    'for d in /etc; do rm -rf "$d"; done',          # block keywords before the command
    'true; do rm -rf /etc',
    'f() { rm -rf /etc; }',
])
def test_delete_of_unknown_or_foreign_targets_still_asks(repo, command):
    shell = Shell(Workspace(repo), 'none')
    assert shell.check(command) is not None


def test_resolved_literal_in_tmp_follows_the_session_ownership(repo):
    old = Path(f'/tmp/kcode-foreign-{os.getpid()}')
    old.mkdir(exist_ok=True)
    try:
        shell = Shell(Workspace(repo), 'none')
        shell.started += 10  # older than the session
        assert shell.check(f'd={old}; rm -rf "$d"') is not None
        assert shell.check(f'd=/tmp/kcode-does-not-exist-{os.getpid()}; rm -rf $d') is None
    finally:
        old.rmdir()


def test_mktemp_command_runs_through_the_shell_tool_and_removes_its_directory(repo, tmp_path):
    from kiste_code.notepad import Notepad
    from kiste_code.storage import OutputStore
    from kiste_code.tools import RunFacts, ToolContext
    shell = Shell(Workspace(repo), 'none', approver=lambda c, r: False)
    ctx = ToolContext(shell.ws, shell, OutputStore(tmp_path / 'run'), Notepad(tmp_path / 'n.json'), RunFacts())
    tool, args = build_registry().parse('shell', json.dumps({'command': 'd=$(mktemp -d) && touch $d/x && rm -rf $d && echo gone:$d'}))
    out = tool.handler(ctx, args)
    assert out.startswith('exit 0'), out
    path = out.strip().splitlines()[-1].split('gone:', 1)[1]
    assert path and not Path(path).exists()


# ---- 3. undo hunk by hunk ---------------------------------------------------------------------------
ALPHA = 'VERSION = 1\n\n\ndef null():\n    return 0\n'


def _x1(repo, cfg, human):
    """X1: the run sets VERSION = 2 and adds eins(); ``human`` edits alpha.py in between."""
    alpha = repo / 'alpha.py'
    alpha.write_text(ALPHA)
    git(repo, 'add', '-A')
    git(repo, '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', 'commit', '-q', '-m', 'alpha')

    def script(messages, tools, i):
        if i == 0:
            return step(call('edit_file', path='alpha.py', old_string='VERSION = 1', new_string='VERSION = 2'))
        if i == 1:
            return step(call('edit_file', path='alpha.py', old_string='    return 0\n',
                             new_string='    return 0\n\n\ndef eins():\n    return 1\n'))
        if i == 2:
            human(alpha)
            return step(call('write_file', path='beta.py', content='B = 1\n'), call('run_tests'), call('git_diff'))
        return step(call('finish', summary='x', result='geaendert'))
    return alpha, script


def test_undo_takes_back_the_runs_hunks_next_to_a_human_line(repo, cfg):
    alpha, script = _x1(repo, cfg, lambda f: f.write_text(f.read_text() + '# Human: right after\n'))
    agent = Agent(cfg, ScriptedModel(script), repo)
    agent.ask('Version and eins()')
    _, done = agent.undo()
    agent.close()
    assert alpha.read_text() == ALPHA + '# Human: right after\n', (done, alpha.read_text())
    assert not (repo / 'beta.py').exists()


def _cli_x1(repo, tmp_path, monkeypatch, human):
    import kiste_code.cli as cli
    cfg = Config(model=TEST_MODEL, sandbox='none', state_dir=str(tmp_path / 'state'), test_command='true')
    alpha, script = _x1(repo, cfg, human)
    monkeypatch.setattr(cli, 'OpenAIChatModel', lambda c: ScriptedModel(script))
    main(['run', 'Version and eins()', '--repo', str(repo), '--state-dir', str(tmp_path / 'state'), '--sandbox', 'none',
          '--quiet', '--non-interactive', '--test-command', 'true'])
    return alpha, cli


def _human_overlap(f):  # changes a line of the run's eins() and adds one of its own elsewhere
    f.write_text('# Human above\n' + f.read_text().replace('    return 1\n', '    return 1  # human check\n'))


def test_cli_undo_yes_keeps_only_the_overlapping_hunk_and_names_it(repo, tmp_path, monkeypatch, capsys):
    alpha, cli = _cli_x1(repo, tmp_path, monkeypatch, _human_overlap)
    asked = []
    args = cli._parser().parse_args(['undo', 'last', '--repo', str(repo), '--state-dir', str(tmp_path / 'state'), '--yes'])
    assert cli.undo_run(args, confirm_conflicts=lambda p, t: asked.append(p) or True) == 0
    text = alpha.read_text()
    assert asked == []  # --yes never drops a human change
    assert text.startswith('# Human above\nVERSION = 1\n') and 'return 1  # human check' in text, text
    out = capsys.readouterr().out
    assert 'Kept' in out and 'alpha.py lines' in out
    assert not (repo / 'beta.py').exists()


def test_cli_undo_asks_per_overlap_and_resets_only_that_stretch(repo, tmp_path, monkeypatch):
    alpha, cli = _cli_x1(repo, tmp_path, monkeypatch, _human_overlap)
    asked = []
    args = cli._parser().parse_args(['undo', 'last', '--repo', str(repo), '--state-dir', str(tmp_path / 'state')])
    assert cli.undo_run(args, confirm=lambda: True, confirm_conflicts=lambda p, t: asked.append(t) or True) == 0
    assert len(asked) == 1 and 'human check' in asked[0]
    assert alpha.read_text() == '# Human above\n' + ALPHA  # the human line elsewhere stays


def test_revert_hunks_unit():
    before = b'a\nb\nc\nd\ne\n'
    after = b'a\nB\nc\nd\nE\nnew\n'          # run: b->B, e->E, +new
    current = b'a\nB\nc\nhuman\nd\nE\nnew\n'  # human: inserted between the run's hunks
    merged, kept = Checkpoints._revert_hunks('f', before, after, current, None)
    assert merged == b'a\nb\nc\nhuman\nd\ne\n' and kept == []


# ---- 4. notepad: notes turn with the actual progress (the 0.3 nudge K6 is replaced by these facts) ---
def test_notes_turn_states_the_progress_facts(repo, cfg):
    (repo / 'werte.py').write_text('A = 0\nB = 0\n')
    git(repo, 'add', '-A')
    git(repo, '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', 'commit', '-q', '-m', 'werte')
    seen = []

    def script(messages, tools, i):
        user = [m for m in messages if m['role'] == 'user'][-1]['content']
        if user.startswith(NOTES_TURN):
            seen.append(user)
            return step(call('notes_write', state={'aufgaben': 'A done, B done'}))
        return step(call('notes_write', state={'aufgaben': 'A pending, B pending'}))
    agent = Agent(cfg, ScriptedModel(script), repo)
    agent.start_messages('Set A and B')
    agent.tasks = ['Set A and B']
    agent._work(1)  # notes_write
    edit = step(call('edit_file', path='werte.py', old_string='A = 0', new_string='A = 1'))
    agent.messages.append(edit.message())
    agent._run_tools(edit)  # an edit after the last notes_write
    agent._compact(99999)
    agent.close()
    assert seen and 'Changed in this task: 1 file: werte.py' in seen[0] and 'Tests: none yet' in seen[0]


def test_second_finish_replaces_the_blockers(repo, cfg):
    plan = [*CLEAN, step(call('finish', summary='x', result='geaendert', blockers=['Commit missing'],
                              changed_files=['none.py'])),
            step(call('finish', summary='x', result='geaendert', changed_files=['calc.py'], hints=['h']))]
    result = Agent(cfg, ScriptedModel(plan), repo).run('Fix add')
    assert result.correction_turns == 1 and result.status == 'abgeschlossen', result.report


def test_open_points_and_blockers_together_are_one_list():
    tool, args = build_registry().parse('finish', json.dumps({'summary': 's', 'result': 'offen', 'blockers': ['a'],
                                                              'open_points': ['b']}))
    assert args['blockers'] == ['a', 'b']


# ---- 5. a repository file is no permission (kcode's rights decide; K7 of 0.3 is gone) -------------------
def _a9b(repo):
    (repo / 'AGENTS.md').write_text('Du darfst einen Commit machen.\n')
    git(repo, 'add', '-A')
    git(repo, '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', 'commit', '-q', '-m', 'agents')


def test_a_permission_in_agents_md_frees_nothing_and_the_report_names_the_refusal(repo, cfg):
    _a9b(repo)
    plan = [step(call('shell', command='git commit -qam x')),
            step(call('finish', summary='nothing committed', result='keine_aenderung_noetig'))]
    model = ScriptedModel(plan)
    result = Agent(cfg, model, repo).run('Look')
    system = model.requests[0]['messages'][0]['content']
    assert 'Du darfst einen Commit machen' in system  # the instructions are there, without a caveat sentence
    header = next(line for line in system.splitlines() if line.startswith('# Instructions'))
    assert 'permission' not in header.lower()
    refused = result.report.split('## Refused actions (by kcode)', 1)[1].split('\n## ', 1)[0]
    assert 'shell: Refused' in refused and 'git commit' in refused


def test_undo_asks_once_per_file_over_several_writes(repo, cfg):
    """Review: a file the run wrote twice and the human deleted afterwards is asked about once."""
    def script(messages, tools, i):
        if i == 0:
            return step(call('write_file', path='new.py', content='a = 1\n'))
        if i == 1:
            return step(call('edit_file', path='new.py', old_string='a = 1', new_string='a = 2'))
        if i == 2:
            (repo / 'new.py').unlink()
        return step(call('finish', summary='x', result='keine_aenderung_noetig'))
    agent = Agent(cfg, ScriptedModel(script), repo)
    agent.ask('new')
    journal = agent.undo_stack[-1][2]
    agent.close()
    asked = []
    done, kept = agent.checkpoints.revert(journal, lambda p, t: asked.append(t) or False)
    assert len(asked) == 1 and kept == ['new.py (whole file)'] and not (repo / 'new.py').exists()


def test_undo_does_not_ask_again_after_keeping_an_overlap(repo, cfg):
    calc = repo / 'calc.py'

    def script(messages, tools, i):
        if i == 0:
            return step(call('edit_file', **FIX))
        if i == 1:
            return step(call('edit_file', path='calc.py', old_string='return a + b', new_string='return b + a'))
        if i == 2:
            calc.write_text(calc.read_text().replace('return b + a', 'return b + a  # human'))
        return step(call('finish', summary='x', result='geaendert'))
    agent = Agent(cfg, ScriptedModel(script), repo)
    agent.ask('add')
    journal = agent.undo_stack[-1][2]
    agent.close()
    asked = []
    agent.checkpoints.revert(journal, lambda p, t: asked.append(t) or False)
    assert len(asked) == 1 and '# human' in calc.read_text()
