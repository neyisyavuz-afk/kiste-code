"""D: read register tracks ranges without gaps, invalidates on change and is shown after compaction."""
from kiste_code.agent import Agent
from kiste_code.model import ScriptedModel
from conftest import call, step
def test_register_keeps_ranges_without_bridging_gaps_and_resets_on_change(repo, tmp_path):
    cfg = __import__('kiste_code.config', fromlist=['Config']).Config(
        sandbox='none', state_dir=str(tmp_path / 'state'), base_url='http://127.0.0.1:1/v1', model='test-model')
    agent = Agent(cfg, ScriptedModel([]), repo)
    agent.tasks = ['x']
    agent.start_messages('x')
    (repo / 'many.py').write_text(''.join(f'v{i} = {i}\n' for i in range(1, 61)))
    agent._run_tools(step(call('read_file', path='many.py', offset=1, limit=10)))
    agent._run_tools(step(call('read_file', path='many.py', offset=20, limit=11)))
    text = agent.ctx.read_register.render(agent.ws)
    assert 'many.py' in text and '1–10' in text and '20–30' in text
    assert '1–30' not in text  # the gap 11–19 is not marked as read
    # a whole-file change invalidates the old ranges
    agent._run_tools(step(call('write_file', path='many.py', content='new = 1\n')))
    assert 'many.py' not in agent.ctx.read_register.render(agent.ws)
    # an external change is noticed when the register is shown/checked
    agent._run_tools(step(call('read_file', path='many.py', offset=1, limit=5)))
    assert 'many.py: lines 1' in agent.ctx.read_register.render(agent.ws)
    (repo / 'many.py').write_text('changed = 2\n')
    assert 'many.py' not in agent.ctx.read_register.render(agent.ws)
    # reading the changed file again records only the new range
    (repo / 'many.py').write_text(''.join(f'w{i} = {i}\n' for i in range(1, 50)))
    agent._run_tools(step(call('read_file', path='many.py', offset=40, limit=10)))
    text = agent.ctx.read_register.render(agent.ws)
    assert 'many.py: lines 40–49' in text and 'lines 1' not in text
    agent.close()
def test_register_records_only_lines_shown_after_sizing_and_bounds_its_render(repo, tmp_path):
    from kiste_code.config import Config
    cfg = Config(sandbox='none', state_dir=str(tmp_path / 'state'), base_url='http://127.0.0.1:1/v1',
                 model='test-model', context_window=12000)
    agent = Agent(cfg, ScriptedModel([]), repo)
    agent.tasks = ['Read']
    agent.start_messages('Read')
    for name in ('b0.py', 'b1.py', 'b2.py', 'b3.py'):
        (repo / name).write_text(''.join(f'line_{i} = "{"q" * 40}"\n' for i in range(400)))
    agent._run_tools(step(*[call('read_file', path=n) for n in ('b0.py', 'b1.py', 'b2.py', 'b3.py')]))
    reg = agent.ctx.read_register.render(agent.ws)
    pages = [m['content'] for m in agent.messages if m.get('role') == 'tool']
    for name, page in zip(('b0.py', 'b1.py', 'b2.py', 'b3.py'), pages):  # each has its share of the step
        assert f'- {name}: lines 1–{page.count("line_")}\n' in reg + '\n' and page.count('line_') < 100
    (repo / 'long.txt').write_text('z' * 50000 + '\nend\n')
    agent._run_tools(step(call('read_file', path='long.txt')))
    assert 'long.txt' not in agent.ctx.read_register.render(agent.ws)  # shortened line not claimed read
    (repo / 'm.py').write_text('a=1\n' * 100)
    from kiste_code.tools import file_hash
    from kiste_code.context import BOUNDARY_LISTS_CHARS
    digest = file_hash(repo / 'm.py')
    for i in range(1, 8000, 2):
        agent.ctx.read_register.record('m.py', digest, i, i)
    text = agent.ctx.read_register.render(agent.ws)
    assert len(text) <= BOUNDARY_LISTS_CHARS and 'more range(s): read_file(path=' in text
    agent.close()
def test_read_register_is_shown_after_compaction(repo, cfg):
    agent = Agent(cfg, ScriptedModel([]), repo)
    agent.tasks = ['Read a large file']
    agent.start_messages('Read a large file')
    (repo / 'big.py').write_text(''.join(f'L{i} = {i}\n' for i in range(1, 101)))
    agent._run_tools(step(call('read_file', path='big.py', offset=1, limit=25)))
    agent.messages.append({'role': 'assistant', 'content': 'noted', 'tool_calls': []})
    agent._notes_turn = lambda: ''
    agent._compact(agent.meter.tokens(agent.messages) + 50000)
    boundary = next(m['content'] for m in agent.messages if m.get('_boundary'))
    assert 'Files read so far' in boundary and 'big.py: lines 1–25' in boundary
    assert 'unchanged since the read' in boundary
    agent.close()
def test_register_shows_the_most_recently_read_files_first():
    from kiste_code.reads import ReadRegister
    reg = ReadRegister()
    for i in range(100):
        reg.record(f'src/f{i:03d}.py', 'd', 1, 40)
    reg.record('src/f000.py', 'd', 41, 80)
    lines = reg.render(max_chars=400).splitlines()
    assert lines[0] == '- src/f000.py: lines 1–80' and lines[1].startswith('- src/f099.py')
    assert lines[-1] == f"… {100 - len(lines) + 1} more file(s) read: read_file(path='src/f{100 - len(lines) + 1:03d}.py', offset=1)"
    again = ReadRegister()
    again.load(reg.save())
    assert again.render(max_chars=400).splitlines() == lines
    for i in range(1, 400, 2):  # one file with very many ranges does not hide the others
        reg.record('src/gaps.py', 'd', i, i)
    lines = reg.render(max_chars=400).splitlines()
    assert 'more range(s)' in lines[0] and '100 more file(s) read' in lines[-1] and len('\n'.join(lines)) <= 400
