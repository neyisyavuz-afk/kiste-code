"""F: rule texts are said once per context segment and again after a compaction."""
import json
from kiste_code.agent import Agent
from kiste_code.config import Config
from kiste_code.model import ScriptedModel, ToolCall
from kiste_code.notepad import Notepad
from kiste_code.sandbox import Shell, Workspace
from kiste_code.storage import OutputStore
from kiste_code.tools import RunFacts, ToolContext, build_registry, rewrite_hint
from conftest import call, step
def _run_tool(ctx, name, **args):
    tool, clean = build_registry(ctx.cfg).parse(name, json.dumps(args))
    return tool.handler(ctx, clean)
def test_loop_hint_once_per_segment_and_again_after_compaction(repo, cfg):
    agent = Agent(cfg, ScriptedModel([]), repo)
    agent.tasks = ['x']
    agent.start_messages('x')
    bad = lambda: ToolCall('cb', 'read_file', json.dumps({'path': 'does_not_exist.py'}))
    for _ in range(4):
        agent._run_tools(step(bad()))
    tools = [m['content'] for m in agent.messages if m['role'] == 'tool']
    assert 'now come back with an error' not in tools[0]
    assert 'error 2×' in tools[1]
    assert 'now come back with an error' not in tools[2]
    assert 'now come back with an error' not in tools[3]
    agent._notes_turn = lambda: ''
    agent._compact(99999)
    agent._run_tools(step(bad()))
    again = [m['content'] for m in agent.messages if m['role'] == 'tool'][-1]
    assert 'now come back with an error' in again
    agent.close()
def test_repeat_hint_once_per_segment_and_again_after_compaction(repo, cfg):
    agent = Agent(cfg, ScriptedModel([]), repo)
    agent.tasks = ['x']
    agent.start_messages('x')
    for _ in range(4):
        agent._run_tools(step(call('search', pattern='def add')))
    tools = [m['content'] for m in agent.messages if m['role'] == 'tool']
    assert 'same result' not in tools[0] and 'same result' not in tools[1]
    assert 'same result' in tools[2] and 'same result' not in tools[3]
    agent._notes_turn = lambda: ''
    agent._compact(99999)
    agent._run_tools(step(call('search', pattern='def add')))
    again = [m['content'] for m in agent.messages if m['role'] == 'tool'][-1]
    assert 'same result' in again
    agent.close()
def test_rewrite_advice_once_per_segment_not_every_write(repo, tmp_path):
    before = ''.join(f'line {i} = {i}\n' for i in range(60))
    (repo / 'long.py').write_text(before)
    ws = Workspace(repo)
    ctx = ToolContext(ws, Shell(ws, 'none'), OutputStore(tmp_path / 'run'), Notepad(tmp_path / 'n.md'),
                      RunFacts(), cfg=Config(sandbox='none'))
    first = _run_tool(ctx, 'write_file', path='long.py', content=before.replace('line 0 = 0', 'line 0 = 9'))
    assert 'write_file rewrote' in first and 'edit_file' in first
    second = _run_tool(ctx, 'write_file', path='long.py', content=before.replace('line 1 = 1', 'line 1 = 8'))
    assert 'write_file rewrote' in second and 'edit_file' not in second
    ctx.rewrite_hint_shown = False  # after a compaction the rule may be said again
    third = _run_tool(ctx, 'write_file', path='long.py', content=before.replace('line 2 = 2', 'line 2 = 7'))
    assert 'edit_file' in third
    assert 'edit_file' in rewrite_hint('long.py', before, 1)
