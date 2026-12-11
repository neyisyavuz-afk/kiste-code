"""Reasoning effort as the human's setting: per model profile (default xhigh), --effort, /effort in
the TUI and in chat. kcode sends it on every request of a task and never changes it itself – a change by the
human takes effect with the next task (never between two steps: the prefix cache stays)."""
import json

import pytest

from kiste_code.agent import Agent
from kiste_code.cli import main
from kiste_code.config import Config, load_config
from kiste_code.model import OpenAIChatModel, ScriptedModel, effort_fields

from conftest import PYTEST, call, step, TEST_MODEL
from test_model import FakeServer, payload


def test_default_is_xhigh_via_chat_template_kwargs_merged_with_extra_body():
    cfg = Config(model=TEST_MODEL)
    assert cfg.reasoning_effort == 'xhigh'
    assert effort_fields(cfg, None) == {'chat_template_kwargs': {'reasoning_effort': 'xhigh'}}
    cfg = Config(model=TEST_MODEL, extra_body={'chat_template_kwargs': {'enable_thinking': True}, 'seed': 7})
    assert effort_fields(cfg, 'medium') == {'chat_template_kwargs': {'enable_thinking': True, 'reasoning_effort': 'medium'}}
    # off is the template's switch (0.4.2 M1; before, nothing was sent and the template thought at xhigh)
    assert effort_fields(Config(model=TEST_MODEL, reasoning_effort='off'), None) == {'chat_template_kwargs': {'enable_thinking': False}}


def test_profile_mapping_for_other_providers():
    cfg = Config(model=TEST_MODEL, reasoning_effort_via='reasoning_effort', reasoning_effort_map={'xhigh': 'high'})
    assert effort_fields(cfg, 'xhigh') == {'reasoning_effort': 'high'}
    assert effort_fields(cfg, 'low') == {'reasoning_effort': 'low'}
    cfg = Config(model=TEST_MODEL, reasoning_effort_via='reasoning')
    assert effort_fields(cfg, 'medium') == {'reasoning': {'effort': 'medium'}}
    assert effort_fields(Config(model=TEST_MODEL, reasoning_effort_via='none'), 'high') == {}


def test_profile_sets_effort_and_unknown_values_are_refused(tmp_path):
    conf = tmp_path / 'c.toml'
    conf.write_text('[kcode]\ndefault_model = "p"\n[models.p]\nbase_url = "http://x/v1"\nmodel = "m"\n'
                    'reasoning_effort = "medium"\nreasoning_effort_via = "reasoning_effort"\n'
                    'reasoning_effort_map = { xhigh = "high" }\n')
    cfg = load_config(str(conf))
    assert (cfg.reasoning_effort, cfg.reasoning_effort_via, cfg.reasoning_effort_map) == ('medium', 'reasoning_effort', {'xhigh': 'high'})
    assert load_config(str(conf), {'reasoning_effort': 'xhigh'}).reasoning_effort == 'xhigh'  # --effort wins
    with pytest.raises(ValueError, match='reasoning_effort'):
        load_config(str(conf), {'reasoning_effort': 'turbo'})


def test_request_body_carries_the_effort(tmp_path):
    server = FakeServer(lambda body, i: (200, payload({'content': 'ok'})))
    try:
        cfg = Config(model=TEST_MODEL, base_url=server.url, extra_body={'chat_template_kwargs': {'enable_thinking': True}})
        OpenAIChatModel(cfg, retries=0).complete([{'role': 'user', 'content': 'x'}], [])
        OpenAIChatModel(cfg, retries=0).complete([{'role': 'user', 'content': 'x'}], [], effort='low')
    finally:
        server.close()
    assert server.requests[0]['chat_template_kwargs'] == {'enable_thinking': True, 'reasoning_effort': 'xhigh'}
    assert server.requests[1]['chat_template_kwargs']['reasoning_effort'] == 'low'


def _finish():
    return step(call('finish', summary='nothing to do', result='keine_aenderung_noetig'))


def test_agent_keeps_the_effort_for_the_whole_task_and_a_change_waits_for_the_next(repo, cfg):
    agent = None

    def script(messages, tools, index):
        if index == 0:
            agent.set_effort('medium')  # the human switches while the task runs
            return step(call('git_status'))
        return _finish()

    model = ScriptedModel(script)
    agent = Agent(cfg, model, repo)
    agent.ask('First task')
    assert [r['effort'] for r in model.requests] == ['xhigh', 'xhigh']   # never between two steps
    agent.ask('Second task')
    assert model.requests[-1]['effort'] == 'medium'
    assert agent.effort == 'medium'
    events = [json.loads(l) for l in (agent.run_dir / 'trace.jsonl').read_text().splitlines()]
    assert [e['effort'] for e in events if e['kind'] == 'effort'] == ['medium']
    agent.close()
    resumed = Agent.resume(cfg, ScriptedModel([]), agent.run_dir)
    assert resumed.effort == 'medium'   # the human's choice survives resume
    resumed.close()
    assert 'effort medium' in (agent.run_dir / 'report.md').read_text()
    with pytest.raises(ValueError):
        agent.set_effort('turbo')


def test_cli_effort_flag(repo, tmp_path, capsys):
    server = FakeServer(lambda body, i: (200, payload({'content': '', 'tool_calls': [
        {'id': 'f', 'type': 'function', 'function': {'name': 'finish', 'arguments': json.dumps(
            {'summary': 'nothing', 'result': 'keine_aenderung_noetig'})}}]}, finish='tool_calls')))
    try:
        code = main(['run', 'Just check', '--repo', str(repo), '--base-url', server.url, '--sandbox', 'none',
                     '--test-command', PYTEST, '--state-dir', str(tmp_path / 'state'), '--non-interactive', '--quiet',
                     '--effort', 'medium'])
    finally:
        server.close()
    assert code == 0, capsys.readouterr().out
    assert server.requests[0]['chat_template_kwargs'] == {'reasoning_effort': 'medium'}


def test_chat_effort_command(repo, cfg, monkeypatch):
    from kiste_code import cli
    lines = iter(['/effort', '/effort low', '/effort turbo', None])
    out = []

    class Out:
        def write(self, text):
            out.append(text)

        def flush(self):
            pass
    agent = Agent(cfg, ScriptedModel([]), repo)
    cli.chat_loop(agent, None, reader=lambda: next(lines), out=Out())
    text = ''.join(out)
    assert 'reasoning effort: xhigh' in text and 'reasoning effort from the next task on: low' in text and 'turbo' in text
    assert agent.next_effort == 'low'
