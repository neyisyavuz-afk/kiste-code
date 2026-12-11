"""0.4.3 (P4): the levers of 0.4/0.4.2 are the standard path, no switches. A ``levers`` setting that only names
levers as on (what 0.4.2 ran) is accepted unchanged; a lever switched off is refused visibly with the way to the
pinned release, so no supported configuration silently runs differently."""
import json

import pytest

from kiste_code.agent import Agent
from kiste_code.config import RETIRED_LEVERS, Config, load_config
from kiste_code.model import ScriptedModel
from kiste_code.tools import build_registry

from conftest import call, step


def test_config_has_no_lever_switches_any_more():
    assert not hasattr(Config(), 'levers') and not hasattr(Config(), 'lever')


def test_levers_all_on_is_accepted_off_is_refused_with_the_way_back(tmp_path, repo):
    conf = tmp_path / 'c.toml'
    conf.write_text('[kcode.levers]\ntest_facts = true\nno_echo = true\n')
    load_config(str(conf), repo=repo)  # the 0.4.2 standard: no change, no error
    conf.write_text('[kcode.levers]\nno_echo = false\n')
    with pytest.raises(ValueError, match='v0.4.2'):
        load_config(str(conf), repo=repo)
    (repo / '.kcode.toml').write_text('[kcode.levers]\nturbo = true\n')
    with pytest.raises(ValueError, match='levers'):
        load_config(repo=repo)


def test_levers_in_a_profile_and_in_the_environment(tmp_path, monkeypatch):
    conf = tmp_path / 'c.toml'
    conf.write_text('[kcode]\ndefault_model = "p"\n[models.p]\nbase_url = "http://x/v1"\nmodel = "m"\n'
                    'levers = { edit_facts = false }\n')
    with pytest.raises(ValueError, match='0.4.3'):
        load_config(str(conf))
    monkeypatch.setenv('KCODE_LEVERS', json.dumps({name: True for name in RETIRED_LEVERS}))
    load_config()
    monkeypatch.setenv('KCODE_LEVERS', '{"boundary_facts": false}')
    with pytest.raises(ValueError, match='KCODE_LEVERS'):
        load_config()


def test_no_historic_rule_texts_in_prompt_or_registry(repo, tmp_path):
    model = ScriptedModel([step(call('finish', summary='x', result='keine_aenderung_noetig'))])
    Agent(Config(sandbox='none', state_dir=str(tmp_path / 's')), model, repo).run('Look')
    system = model.requests[0]['messages'][0]['content']
    tools = json.dumps(build_registry(Config()).schemas(), ensure_ascii=False)
    for old in ('git_diff ansehen', 'geänderte Dateien gelesen', 'timeout 60', 'Kein eigenes pytest-Modul'):
        assert old not in system and old not in tools, old
