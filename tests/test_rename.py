"""Kiste Code was called kch up to 0.5: the old names still work, the new ones win."""

from kiste_code.config import config_dir, env, load_config, project_file
from kiste_code.instructions import ROOT_KINDS


def test_env_reads_kcode_then_kch(monkeypatch):
    monkeypatch.setenv('KCH_PROFILE', 'old')
    assert env('PROFILE') == 'old'
    monkeypatch.setenv('KCODE_PROFILE', 'new')
    assert env('PROFILE') == 'new'


def test_old_config_dir_and_section_are_read(tmp_path, monkeypatch):
    base = tmp_path / 'cfg'
    monkeypatch.setenv('XDG_CONFIG_HOME', str(base))
    old = base / 'kch'
    old.mkdir(parents=True)
    (old / 'config.toml').write_text('[kch]\nbase_url = "http://127.0.0.1:1/v1"\nmodel = "old-model"\n')
    assert config_dir() == old
    assert load_config().model == 'old-model'
    new = base / 'kcode'
    new.mkdir()
    (new / 'config.toml').write_text('[kcode]\nbase_url = "http://127.0.0.1:1/v1"\nmodel = "new-model"\n')
    assert config_dir() == new and load_config().model == 'new-model'


def test_old_project_file_and_kch_env(tmp_path, monkeypatch):
    repo = tmp_path / 'repo'
    repo.mkdir()
    (repo / '.kch.toml').write_text('[kch]\nmax_steps = 7\n')
    assert project_file(repo) == repo / '.kch.toml' and load_config(repo=repo).max_steps == 7
    (repo / '.kcode.toml').write_text('[kcode]\nmax_steps = 9\n')
    assert project_file(repo) == repo / '.kcode.toml' and load_config(repo=repo).max_steps == 9
    monkeypatch.setenv('KCH_MAX_STEPS', '11')
    assert load_config(repo=repo).max_steps == 11


def test_instruction_files_new_and_old():
    assert ROOT_KINDS[0][:2] == ('.kcode.md', 'KCODE.md') and '.kch.md' in ROOT_KINDS[0]
