"""C: notes hold results/values/decisions, can be written at any time, and are never silently deleted."""
from kiste_code.agent import Agent
from kiste_code.model import ScriptedModel
from kiste_code.prompt import NOTES_TURN, SYSTEM_PROMPT
from conftest import call, step
def test_prompt_asks_notes_for_results_not_read_status():
    for text in (SYSTEM_PROMPT, NOTES_TURN):
        assert 'not just "file read"' in text
        assert 'value' in text and 'file:line' in text and 'decision' in text
def test_notes_can_be_written_mid_task_and_empty_write_keeps_them(repo, cfg):
    note = '## Goal\nFix add; value 42 at calc.py:2; decision: keep the signature'
    script = [
        step(call('notes_write', text=note), call('read_file', path='calc.py')),
        step(call('notes_write', text='   ')),
        step(call('finish', summary='read', result='keine_aenderung_noetig')),
    ]
    model = ScriptedModel(script)
    agent = Agent(cfg, model, repo)
    result = agent.run('Read calc.py')
    assert agent.notepad.text == note
    assert '## Notepad' in result.report and 'value 42 at calc.py:2' in result.report
    tool_texts = [m['content'] for m in agent.messages if m['role'] == 'tool']
    assert 'Notepad saved' in tool_texts[0]
    assert 'def add' in tool_texts[1]  # the read in the same turn as the note still ran
    assert 'Nothing passed' in tool_texts[2]
    events = [line for line in (agent.run_dir / 'trace.jsonl').read_text().splitlines()]
    assert '"kind": "notes_turn"' not in '\n'.join(events)
    agent.close()
