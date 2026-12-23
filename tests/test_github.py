"""Package 3: GitHub bridge – the ``github`` tool over a fake ``gh`` on PATH (no network), its permission
rules (publishing asks except in "allow everything"), gh write commands in the shell, kcode mcp add-github."""
import json
import subprocess
import sys

import pytest

from kiste_code import cli
from kiste_code.agent import Agent
from kiste_code.config import load_config
from kiste_code.model import ScriptedModel
from kiste_code.sandbox import Shell, TTYApprover, Workspace, deny_all
from kiste_code import permissions as pm

from conftest import call, step

FAKE_GH = r'''#!PYTHON
import json, sys, os
args = sys.argv[1:]
with open(os.environ['FAKE_GH_LOG'], 'a') as log:
    log.write(json.dumps({'args': args, 'stdin': '' if sys.stdin.isatty() else sys.stdin.read()}) + '\n')
def out(x): print(json.dumps(x)); sys.exit(0)
if args[:2] == ['pr', 'view']:
    if os.environ.get('FAKE_GH_NOPR'):
        sys.stderr.write('no pull requests found for branch "main"\n'); sys.exit(1)
    out({'number': 7, 'title': 'calc fix', 'state': 'OPEN', 'url': 'https://github.com/o/r/pull/7', 'isDraft': False,
         'reviewDecision': 'CHANGES_REQUESTED', 'mergeable': 'MERGEABLE', 'baseRefName': 'main', 'headRefName': 'fix',
         'author': {'login': 'human'}, 'body': 'Fixed add', 'files': [{'path': 'calc.py', 'additions': 1, 'deletions': 1}],
         'reviews': [{'author': {'login': 'rev'}, 'state': 'CHANGES_REQUESTED', 'body': 'Please add a test'}],
         'comments': [], 'statusCheckRollup': [{'name': 'tests', 'conclusion': 'FAILURE', 'detailsUrl': 'https://ci/1'},
                                               {'name': 'lint', 'conclusion': 'SUCCESS'}]})
if args[:2] == ['repo', 'view']:
    out({'nameWithOwner': 'o/r'})
if args[:1] == ['api']:
    out([{'path': 'calc.py', 'line': 2, 'user': {'login': 'rev'}, 'body': 'a + b, not a - b'}])
if args[:2] == ['run', 'list']:
    out([{'databaseId': 99, 'conclusion': 'failure', 'status': 'completed', 'workflowName': 'tests',
          'displayTitle': 'calc fix', 'url': 'https://ci/99'}])
if args[:2] == ['run', 'view']:
    print('tests\tpytest\tFAILED tests/test_calc.py::test_add - assert -1 == 5\ntests\tpytest\t1 failed, 1 passed'); sys.exit(0)
if args[:2] == ['issue', 'view']:
    out({'number': 3, 'title': 'add computes wrong', 'state': 'OPEN', 'url': 'u', 'body': 'add(2,3) returns -1',
         'labels': [{'name': 'bug'}], 'comments': [{'author': {'login': 'x'}, 'body': 'confirmed'}]})
if args[:2] in (['pr', 'list'], ['issue', 'list']):
    out([{'number': 3, 'title': 'add computes wrong', 'state': 'OPEN', 'author': {'login': 'x'}, 'updatedAt': '2026-11-27T10:00:00Z'}])
if args[:2] == ['pr', 'create']:
    print('https://github.com/o/r/pull/8'); sys.exit(0)
if args[1:2] == ['comment']:
    print('https://github.com/o/r/pull/7#issuecomment-1'); sys.exit(0)
sys.stderr.write('unknown: %s\n' % args); sys.exit(1)
'''


@pytest.fixture
def gh(tmp_path, monkeypatch, repo):
    bin_dir = tmp_path / 'bin'
    bin_dir.mkdir()
    (bin_dir / 'gh').write_text(FAKE_GH.replace('#!PYTHON', f'#!{sys.executable}'))
    (bin_dir / 'gh').chmod(0o755)
    monkeypatch.setenv('PATH', f'{bin_dir}:' + __import__('os').environ['PATH'])
    log = tmp_path / 'gh.log'
    monkeypatch.setenv('FAKE_GH_LOG', str(log))
    subprocess.run(['git', 'remote', 'add', 'origin', 'https://github.com/o/r.git'], cwd=repo, check=True)
    return log


class Answer(TTYApprover):
    def __init__(self, answer):
        super().__init__()
        self.answer, self.asked = answer, []

    def ask(self, command, reason, detail=''):
        self.asked.append((command, reason))
        return self.answer


def run_actions(cfg, repo, actions, approver=deny_all):
    script = [step(call('github', **a)) for a in actions] + [step(call('finish', summary='-', result='no_change_needed'))]
    model = ScriptedModel(script)
    agent = Agent(cfg, model, repo, approver=approver)
    agent.run('Check GitHub')
    return [m['content'] for m in model.requests[-1]['messages'] if m['role'] == 'tool'][:len(actions)], agent


def test_tool_is_listed_only_with_gh_and_a_github_remote(repo, cfg, gh, tmp_path):
    agent = Agent(cfg, ScriptedModel([]), repo)
    assert 'github' in [t['function']['name'] for t in agent.schemas]
    agent.close()
    subprocess.run(['git', 'remote', 'remove', 'origin'], cwd=repo, check=True)
    agent = Agent(cfg, ScriptedModel([]), repo)
    assert 'github' not in [t['function']['name'] for t in agent.schemas] and 'remote' in agent.github_note
    agent.close()


def test_read_actions_give_facts(repo, cfg, gh):
    texts, _ = run_actions(cfg, repo, [{'action': 'status'}, {'action': 'pr_view'}, {'action': 'ci_log'},
                                       {'action': 'issue_view', 'number': 3}, {'action': 'issue_list', 'state': 'open'}])
    status, view, log, issue, listing = texts
    assert 'PR #7' in status and '1 failed' in status and 'tests: failure' in status
    assert 'calc.py:2 rev: a + b, not a - b' in view and 'CHANGES_REQUESTED' in view
    assert 'Run 99' in log and 'FAILED tests/test_calc.py::test_add' in log and '\t' not in log
    assert 'Issue #3' in issue and 'confirmed' in issue and 'bug' in issue
    assert '#3 [OPEN]' in listing


def test_publishing_asks_and_is_free_only_in_all_mode(repo, cfg, gh):
    texts, _ = run_actions(cfg, repo, [{'action': 'comment', 'number': 7, 'body': 'done'}])
    assert 'approval' in texts[0] and not gh.exists()
    human = Answer('j')
    texts, _ = run_actions(cfg, repo, [{'action': 'comment', 'number': 7, 'body': 'done'}], human)
    assert 'Comment posted' in texts[0] and human.asked and 'GitHub' in human.asked[0][1]
    logged = [json.loads(line) for line in gh.read_text().splitlines()]
    assert logged[-1]['args'][:3] == ['pr', 'comment', '7'] and logged[-1]['stdin'] == 'done'
    cfg.mode = 'all'
    texts, _ = run_actions(cfg, repo, [{'action': 'comment', 'number': 7, 'body': 'another one'}])
    assert 'Comment posted' in texts[0]
    cfg.mode = 'plan'
    texts, _ = run_actions(cfg, repo, [{'action': 'comment', 'number': 7, 'body': 'x'}, {'action': 'status'}])
    assert 'plan mode' in texts[0] and 'PR #7' in texts[1]  # reading stays possible in plan mode


def test_pr_create_needs_a_pushed_branch(repo, cfg, gh):
    cfg.mode = 'all'
    texts, _ = run_actions(cfg, repo, [{'action': 'pr_create', 'title': 'Fix', 'body': 'b'}])
    assert 'not pushed yet' in texts[0] and 'git push -u origin' in texts[0]


def test_gh_write_commands_in_the_shell_ask(repo):
    sh = Shell(Workspace(repo), 'none', approver=deny_all)
    for command in ('gh pr create --fill', 'gh pr merge 7 --squash', 'gh issue comment 3 -b x',
                    'gh api -X POST repos/o/r/issues', 'gh api repos/o/r/issues -f title=x', 'gh release create v1'):
        assert 'GitHub' in sh.check(command), command
    for command in ('gh pr view 7', 'gh run list', 'gh api repos/o/r/pulls/7/comments', 'gh pr checks'):
        assert sh.check(command) is None, command
    granted = Shell(Workspace(repo), 'none', approver=deny_all, grants=['github'])
    assert granted.check('gh pr create --fill') is None
    assert Shell(Workspace(repo), 'none', permissions=pm.Permissions('all')).check('gh pr merge 7') is None


def test_github_grant_is_detected_in_the_human_text():
    from kiste_code.sandbox import detect_grants
    assert 'github' in detect_grants('Du darfst den Pull Request selbst anlegen.')


def test_mcp_add_github_writes_a_read_only_entry(tmp_path, capsys):
    config = tmp_path / 'config.toml'
    config.write_text('[kcode]\nsandbox = "none"\n')
    assert cli.main(['mcp', 'add-github', '--via', 'http', '--config', str(config)]) == 0
    cfg = load_config(str(config))
    entry = cfg.mcp_servers['github']
    assert entry['url'].startswith('https://api.githubcopilot.com/')
    assert entry['headers']['X-MCP-Readonly'] == 'true' and entry['headers']['Authorization'] == 'Bearer ${GITHUB_PERSONAL_ACCESS_TOKEN}'
    assert 'get_issue' in entry['tools']['include']
    assert 'never into the file' in capsys.readouterr().out
    assert cli.main(['mcp', 'add-github', '--via', 'binary', '--name', 'gh2', '--config', str(config)]) == 0
    assert load_config(str(config)).mcp_servers['gh2']['args'] == ['stdio', '--read-only']
    assert cli.main(['mcp', 'add-github', '--via', 'http', '--config', str(config)]) == 2  # exists already
