"""Package 1: any folder works – without its own Git, diff, final check, report and undo run over kcode's
shadow copy (the same shadow Git as the checkpoints); a folder with Git works exactly as before."""
import subprocess

import pytest

from kiste_code.agent import Agent
from kiste_code.cli import main
from kiste_code.model import ScriptedModel

from conftest import CALC, PYTEST, TEST_CALC, call, step

FIX = dict(path='calc.py', old_string='    return a - b', new_string='    return a + b')


@pytest.fixture
def folder(tmp_path):
    root = tmp_path / 'folder'
    (root / 'tests').mkdir(parents=True)
    (root / 'calc.py').write_text(CALC)
    (root / 'tests' / 'test_calc.py').write_text(TEST_CALC)
    (root / 'conftest.py').write_text('import sys, os\nsys.path.insert(0, os.path.dirname(__file__))\n')
    return root


def fixing_script(messages, tools, i):
    texts = [str(m.get('content')) for m in messages if m['role'] == 'tool']
    if not any(t.startswith('calc.py changed') for t in texts):
        return step(call('edit_file', **FIX))
    if not any('exit 0' in t for t in texts[-3:]):
        return step(call('run_tests'), call('git_diff'))
    return step(call('finish', summary='add fixed', result='geaendert', changed_files=['calc.py']))


def test_folder_without_git_runs_checks_reports_and_undoes(folder, cfg):
    model = ScriptedModel(fixing_script)
    agent = Agent(cfg, model, folder)
    result = agent.ask('Fix add')
    assert result.status == 'abgeschlossen', result.report
    assert 'calc.py' in result.report and 'shadow copy' in result.report
    # the model saw its diff through git_diff although the folder has no Git
    diff = next(m['content'] for r in model.requests for m in r['messages']
                if m['role'] == 'tool' and '+    return a + b' in str(m['content']))
    assert '-    return a - b' in diff
    system = model.requests[0]['messages'][0]['content']
    assert 'without Git' in system
    assert not (folder / '.git').exists()  # kcode never creates a repository in the human's folder
    label, done = agent.undo()
    assert 'return a - b' in (folder / 'calc.py').read_text() and done
    agent.close()


def test_second_task_counts_only_its_own_changes(folder, cfg):
    script = iter([step(call('edit_file', **FIX)), step(call('run_tests'), call('git_diff')),
                   step(call('finish', summary='ok', result='geaendert', changed_files=['calc.py'])),
                   step(call('git_status')),
                   step(call('finish', summary='nothing to do', result='keine_aenderung_noetig'))])
    model = ScriptedModel(lambda m, t, i: next(script))
    agent = Agent(cfg, model, folder)
    assert agent.ask('Fix add').status == 'abgeschlossen'
    second = agent.ask('Just check')
    assert second.status == 'abgeschlossen', second.report  # calc.py of task 1 is no change of task 2
    agent.close()


def test_cli_run_in_folder_without_git(folder, cfg, monkeypatch, capsys):
    calls = iter([step(call('edit_file', **FIX)), step(call('run_tests'), call('git_diff')),
                  step(call('finish', summary='ok', result='geaendert', changed_files=['calc.py']))])
    monkeypatch.setattr('kiste_code.cli.OpenAIChatModel', lambda cfg, **kw: ScriptedModel(lambda m, t, i: next(calls)))
    code = main(['run', 'Fix add', '--repo', str(folder), '--sandbox', 'none',
                 '--state-dir', cfg.state_dir, '--test-command', PYTEST + ' -q'])
    out = capsys.readouterr()
    assert code == 0, out.err
    assert 'completed' in out.out
    # kcode undo also works for the folder
    assert main(['undo', 'last', '--repo', str(folder), '--yes', '--state-dir', cfg.state_dir]) == 0
    assert 'return a - b' in (folder / 'calc.py').read_text()


def test_project_config_loads_without_git(folder, cfg):
    from kiste_code.config import load_config
    (folder / '.kcode.toml').write_text('max_steps = 77\n')
    assert load_config(None, {'state_dir': cfg.state_dir}, repo=folder).max_steps == 77


def test_home_and_root_are_refused(cfg, tmp_path, monkeypatch):
    monkeypatch.setenv('HOME', str(tmp_path))
    with pytest.raises(RuntimeError, match='subfolder'):
        Agent(cfg, ScriptedModel([]), tmp_path)


def test_git_repo_unchanged(repo, cfg):
    model = ScriptedModel(fixing_script)
    agent = Agent(cfg, model, repo)
    result = agent.ask('Fix add')
    assert result.status == 'abgeschlossen'
    assert 'Schattenkopie' not in model.requests[0]['messages'][0]['content']
    assert 'Git repository' in model.requests[0]['messages'][0]['content']
    assert subprocess.run(['git', 'status', '--porcelain'], cwd=repo, capture_output=True, text=True).stdout.strip() \
        == 'M calc.py'
    agent.close()


def test_git_status_names_the_shadow_copy(folder, cfg):
    from kiste_code.tools import t_git_status
    agent = Agent(cfg, ScriptedModel([]), folder)
    (folder / 'new.txt').write_text('x\n')
    text = t_git_status(agent.ctx, {})
    assert 'Folder without Git' in text and '?? new.txt' in text and 'master' not in text
    agent.close()
