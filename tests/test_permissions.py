"""Package 2: permission modes (Ask / Auto-edit / Allow all / Plan), rules allow/ask/deny on
global, project and repo level, start flags, the mode switch during a session, Shift-Tab in the TUI."""
import json

import pytest

from kiste_code import permissions as pm
from kiste_code.agent import Agent
from kiste_code.cli import _overrides, _parser
from kiste_code.config import load_config
from kiste_code.model import ScriptedModel
from kiste_code.sandbox import Shell, TTYApprover, Workspace, approve_all, deny_all

from conftest import call, last_user, step

FIX = dict(path='calc.py', old_string='    return a - b', new_string='    return a + b')


class Answer(TTYApprover):
    """A human who answers every question the same way (j / a / p / n) and counts the questions."""

    def __init__(self, answer):
        super().__init__()
        self.answer, self.asked = answer, []

    def ask(self, command, reason, detail=''):
        self.asked.append((command, reason))
        return self.answer


def shell(repo, mode='auto', approver=deny_all, **rules):
    return Shell(Workspace(repo), 'none', approver=approver, permissions=pm.Permissions(mode, **rules))


@pytest.mark.parametrize('command,ok', [
    ('ls -la src', True), ('cat a.py | grep x', True), ('git log --oneline -5', True), ('git diff HEAD~1', True),
    ('rg -n foo && wc -l a.py', True), ('gh pr view 3', True), ('git branch --show-current', True), ('git check-ignore -v a', True),
    ('echo x > a.py', False), ('sed -i s/a/b/ a.py', False), ('find . -delete', False), ('rm a.py', False),
    ('git commit -m x', False), ('git branch new', False), ('python3 x.py', False), ('pytest -q', False),
    ('gh pr create --fill', False), ('cat $(rm -rf x)', False), ('env rm x', False)])
def test_readonly_commands(command, ok):
    assert pm.is_readonly(command) is ok


def test_auto_mode_is_the_old_behaviour(repo):
    sh = shell(repo)
    assert sh.check('pytest -q') is None and sh.check('rm -rf build') is None
    assert 'human approval' in sh.check('git push origin main')


def test_all_mode_frees_risky_but_not_escalation_or_the_hard_list(repo):
    sh = shell(repo, 'all')
    assert sh.check('git push --force origin main') is None and sh.check('git reset --hard') is None
    assert 'human approval' in sh.check('sudo apt install x')       # sudo needs the human in every mode
    assert 'hard blocklist' in shell(repo, 'all', approve_all).check('rm -rf /')
    assert 'hard blocklist' in shell(repo, 'all', approve_all).check(':(){ :|:& };:')
    sh = shell(repo, 'all', deny=['shell:npm publish*'])
    assert 'deny' in sh.check('npm publish --access public')


def test_ask_mode_asks_for_everything_not_readonly(repo):
    human = Answer('j')
    sh = shell(repo, 'ask', human)
    assert sh.check('ls') is None and sh.check('git status') is None and not human.asked
    assert sh.check('pytest -q') is None and len(human.asked) == 1
    assert 'Ask' in human.asked[0][1]
    assert 'human approval' in shell(repo, 'ask').check('pytest -q')  # nobody to ask: refused with the reason


def test_plan_mode_without_sandbox_runs_only_readonly(repo):
    sh = shell(repo, 'plan', approve_all)
    assert sh.check('git diff') is None
    assert 'plan mode' in sh.check('echo x > new.txt')


def test_rules_precedence_deny_over_ask_over_allow(repo):
    human = Answer('n')
    sh = shell(repo, 'all', human, allow=['shell:make *'], ask=['shell:make deploy*'], deny=['shell:make nuke'])
    assert sh.check('make test') is None
    assert 'did NOT agree' in sh.check('make deploy prod') and 'rule' in human.asked[0][1]
    assert 'deny' in sh.check('make nuke')
    with pytest.raises(ValueError, match='allowed'):
        pm.Permissions(allow=['bash(make)'])


def test_ask_mode_gates_file_edits_and_project_answer_is_stored(repo, cfg):
    cfg.mode = 'ask'
    script = [step(call('edit_file', **FIX)), step(call('finish', summary='-', result='no_change_needed'))]
    model = ScriptedModel(script)
    agent = Agent(cfg, model, repo, approver=deny_all)
    agent.run('Fix add')
    tool = next(m['content'] for m in model.requests[1]['messages'] if m['role'] == 'tool')
    assert 'Ask' in tool and 'return a - b' in (repo / 'calc.py').read_text()
    # "p" = always in this project: stored outside the repository, the next session does not ask
    human = Answer('p')
    script = [step(call('edit_file', **FIX)), step(call('finish', summary='-', result='no_change_needed'))]
    agent = Agent(cfg, ScriptedModel(script), repo, approver=human)
    agent.run('Fix add')
    assert 'return a + b' in (repo / 'calc.py').read_text() and len(human.asked) == 1
    assert 'calc.py' in human.asked[0][0]
    store = pm.project_rules_path(cfg.runs_dir().parent, repo)
    assert json.loads(store.read_text())['allow'] == ['edit:calc.py'] and not (repo / '.kcode').exists()
    (repo / 'calc.py').write_text((repo / 'calc.py').read_text().replace('a + b', 'a - b'))
    again = Answer('n')
    script = [step(call('edit_file', **FIX)), step(call('finish', summary='-', result='no_change_needed'))]
    Agent(cfg, ScriptedModel(script), repo, approver=again).run('Fix add')
    assert not again.asked and 'return a + b' in (repo / 'calc.py').read_text()


def test_plan_mode_refuses_edits_and_tells_the_model(repo, cfg):
    cfg.mode = 'plan'
    model = ScriptedModel([step(call('notes_write', state={'plan': '1. fix calc.add'}), call('edit_file', **FIX)),
                           step(call('finish', summary='Plan: fix calc.add', result='no_change_needed'))])
    result = Agent(cfg, model, repo, approver=approve_all).run('Fix add')
    assert result.status == 'completed', result.report
    assert 'Plan mode' in model.requests[0]['messages'][1]['content']
    tools = [m['content'] for m in model.requests[1]['messages'] if m['role'] == 'tool']
    assert tools[0].startswith('Notepad') or 'notes' in tools[0].lower() or 'plan' in tools[0].lower()
    assert 'plan mode' in tools[1] and 'return a - b' in (repo / 'calc.py').read_text()


def test_mode_switch_during_a_task_reaches_the_model(repo, cfg):
    cfg.mode = 'plan'
    holder = {}

    def script(messages, tools, i):
        if i == 0:
            holder['agent'].permissions.set_mode('auto')  # the human presses Shift-Tab while the model works
            return step(call('read_file', path='calc.py'))
        if i == 1:
            assert 'Auto-edit' in last_user(messages)
            return step(call('edit_file', **FIX))
        return step(call('run_tests'), call('finish', summary='ok', result='changed', changed_files=['calc.py']))
    agent = Agent(cfg, ScriptedModel(script), repo)
    holder['agent'] = agent
    agent.run('Fix add')
    assert 'return a + b' in (repo / 'calc.py').read_text()


def test_config_and_flags(repo, tmp_path, monkeypatch):
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'xdg'))
    (tmp_path / 'xdg' / 'kcode').mkdir(parents=True)
    (tmp_path / 'xdg' / 'kcode' / 'config.toml').write_text(
        'mode = "ask"\n[permissions]\nallow = ["shell:make *"]\ndeny = ["edit:.env"]\n')
    (repo / '.kcode.toml').write_text('mode = "all"\n[permissions]\ndeny = ["shell:make nuke"]\nask = ["tool:mcp__*"]\n')
    cfg = load_config(repo=repo)
    assert cfg.mode == 'ask'  # a repository cannot make kcode ask less
    assert cfg.permissions == {'allow': ['shell:make *'], 'deny': ['edit:.env', 'shell:make nuke'], 'ask': ['tool:mcp__*']}
    (repo / '.kcode.toml').write_text('[permissions]\nallow = ["shell:*"]\n')
    with pytest.raises(ValueError, match='not allowed'):
        load_config(repo=repo)
    (repo / '.kcode.toml').write_text('mode = "plan"\n')
    assert load_config(repo=repo).mode == 'plan'
    (repo / '.kcode.toml').unlink()
    for argv, mode in ((['--plan'], 'plan'), (['--mode', 'all'], 'all'), (['--yes'], 'all'), ([], 'ask')):
        args = _parser().parse_args(['run', 'x', *argv])
        assert load_config(overrides=_overrides(args), repo=repo).mode == mode, argv


def test_legacy_allow_deny_commands_are_rules(repo, cfg):
    cfg.allow_commands, cfg.deny_commands = [r'^git commit -m'], [r'\bdocker\b']
    agent = Agent(cfg, ScriptedModel([]), repo)
    assert agent.shell.check('git commit -m "x"') is None
    assert 'deny' in agent.shell.check('docker ps')
    agent.close()


def test_bwrap_plan_mode_mounts_the_repo_readonly(repo, cfg):
    sh = Shell(Workspace(repo), 'auto', permissions=pm.Permissions('plan'))
    if not sh.use_bwrap:
        pytest.skip('bwrap not usable')
    assert sh.check('echo x > new.txt') is None  # the sandbox gives the fact, not a pattern
    result = sh.run('echo x > new.txt')
    assert result.exit_code != 0 and not (repo / 'new.txt').exists()
    assert sh.run('cat calc.py').exit_code == 0


def test_tui_shift_tab_cycles_the_mode(repo, tmp_path, monkeypatch):
    pytest.importorskip('prompt_toolkit')
    import asyncio
    from test_tui import drive, screen, scripted, setup as _setup  # noqa: F401
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path / 'xdg'))
    path = tmp_path / 'kcode.toml'
    path.write_text('[kcode]\nsandbox = "none"\nbase_url = "http://127.0.0.1:18020/v1"\n')
    args = _parser().parse_args(['tui', '--repo', str(repo), '--config', str(path), '--state-dir', str(tmp_path / 's')])

    async def scenario(p):
        await p.until(lambda: p.tui.agent is not None, what='session')
        await p.idle()
        assert p.tui.agent.permissions.mode == 'auto'
        await p.keys('\x1b[Z', pause=0.2)  # Shift-Tab
        assert p.tui.agent.permissions.mode == 'plan' and 'Plan' in screen(p.tui)
        await p.keys('\x1b[Z', pause=0.2)
        assert p.tui.agent.permissions.mode == 'ask'  # "all" is only chosen by name
        await p.keys('\x1b[Z', pause=0.2)
        assert p.tui.agent.permissions.mode == 'auto'
        await p.type('/mode all')
        await asyncio.sleep(0.2)
        assert p.tui.agent.permissions.mode == 'all' and 'Allow all' in screen(p.tui)
        await p.keys('\x1b[Z', pause=0.2)
        assert p.tui.agent.permissions.mode == 'auto'
    drive(args, scenario, scripted([]))


def test_a_broad_allow_rule_never_frees_sudo(repo):
    sh = shell(repo, 'all', allow=['shell:*'])
    assert 'human approval' in sh.check('sudo systemctl restart nginx')
    assert sh.check('make test') is None
    exact = shell(repo, 'auto', allow=['shell=sudo -v'])  # an exact rule is the human's own answer ("p")
    assert exact.check('sudo -v') is None
