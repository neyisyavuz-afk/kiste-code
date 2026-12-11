"""Chat mode, /undo, resume, project instructions, .kch.toml, approvals, loop hints, images."""
import io
import json
import sys

import pytest

from kch.agent import Agent
from kch.checkpoints import Checkpoints
from kch.cli import chat_loop, main
from kch.config import Config, load_config
from kch.context import msg_chars, offload_old_results
from kch.model import ScriptedModel, wire_messages
from kch.sandbox import Shell, Workspace, approver_for

from conftest import PYTEST, call, last_user, step

FIX = dict(path='calc.py', old_string='    return a - b', new_string='    return a + b')


def finishing(edit=None, extra_first=()):
    """Edit (optional), test, diff, finish – for every instruction of a session."""
    def script(messages, tools, i):
        user = last_user(messages)
        recent = messages[-8:]
        done = lambda prefix: any(m['role'] == 'tool' and str(m['content']).startswith(prefix) for m in recent
                                  if messages.index(m) > max(j for j, x in enumerate(messages) if x['role'] == 'user'))
        if edit and 'Follow-up task' not in user and not done('calc.py changed') and 'a - b' in open(edit).read():
            return step(*extra_first, call('edit_file', **FIX))
        if not done('Tests'):
            return step(call('run_tests'), call('git_diff'))
        start = max(j for j, x in enumerate(messages) if x['role'] == 'user' and not x['content'].startswith('[Endkontrolle]'))
        edited = any(m['role'] == 'tool' and str(m['content']).startswith('calc.py changed') for m in messages[start:])
        return step(call('finish', summary='erledigt', result='geaendert' if edited else 'keine_aenderung_noetig'))
    return script


def test_chat_followup_undo_diff_notes(repo, cfg):
    model = ScriptedModel(finishing(edit=str(repo / 'calc.py'),
                                    extra_first=[call('notes_write', state={'ziel': 'add reparieren'})]))
    agent = Agent(cfg, model, repo)
    inputs = iter(['/help', 'Jetzt noch die Doku prüfen', '/diff', '/notes', '/undo', '/undo', '/status', '/exit'])
    out = io.StringIO()
    last = chat_loop(agent, 'Repariere add', out=out, reader=lambda: next(inputs))
    text = out.getvalue()
    assert last is not None and last.status == 'abgeschlossen'
    assert '/undo' in text and 'calc.py' in text and 'add reparieren' in text
    followups = [m for r in model.requests for m in r['messages'] if m['role'] == 'user'
                 and m['content'].startswith('Follow-up task')]
    assert followups and 'Jetzt noch die Doku prüfen' in followups[0]['content']
    # Two undos: the second instruction changed nothing, the first undo of instruction 1 restores calc.py.
    assert 'return a - b' in (repo / 'calc.py').read_text()
    assert 'wiederhergestellt calc.py' in text
    assert agent.closed
    assert (cfg.runs_dir() / agent.run_dir.name / 'report-2.md').is_file()


def test_checkpoints_restore_created_and_changed_files(repo, tmp_path):
    cp = Checkpoints(repo, tmp_path / 'cp')
    cp.snapshot('vorher')
    (repo / 'calc.py').write_text('kaputt\n')
    (repo / 'neu').mkdir()
    (repo / 'neu' / 'x.py').write_text('x\n')
    label, done = cp.undo()
    assert label == 'vorher' and 'entfernt neu/x.py' in done and 'wiederhergestellt calc.py' in done
    assert 'def add' in (repo / 'calc.py').read_text() and not (repo / 'neu').exists()
    import subprocess
    assert subprocess.run(['git', 'stash', 'list'], cwd=repo, capture_output=True, text=True).stdout == ''
    assert subprocess.run(['git', 'status', '--porcelain'], cwd=repo, capture_output=True, text=True).stdout == ''


def test_resume_continues_session(repo, cfg):
    model = ScriptedModel(finishing(edit=str(repo / 'calc.py')))
    first = Agent(cfg, model, repo)
    result = first.run('Repariere add')
    assert result.status == 'abgeschlossen'
    model2 = ScriptedModel(finishing())
    again = Agent.resume(cfg, model2, result.run_dir)
    assert again.tasks == ['Repariere add'] and again.facts.tests
    res2 = again.run('Noch einmal prüfen')
    sent = model2.requests[0]['messages']
    assert sent[1]['content'].startswith('Task:\nRepariere add')  # the old conversation is there
    assert sent[-1]['content'].startswith('Follow-up task')
    assert res2.status == 'abgeschlossen'


def test_cli_resume_last(repo, tmp_path, monkeypatch):
    cfg = Config(sandbox='none', state_dir=str(tmp_path / 'state'), test_command=PYTEST + ' -q')
    Agent(cfg, ScriptedModel(finishing(edit=str(repo / 'calc.py'))), repo).run('Repariere add')
    import kch.cli as cli
    monkeypatch.setattr(cli, 'OpenAIChatModel', lambda c: ScriptedModel(finishing()))
    code = main(['resume', 'last', 'Prüfe nochmal', '--state-dir', str(tmp_path / 'state'), '--sandbox', 'none',
                 '--test-command', PYTEST + ' -q', '--quiet'])
    assert code == 0


def test_project_instructions_and_directory_hints(repo, cfg, tmp_path, monkeypatch):
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'xdg'))
    (tmp_path / 'xdg' / 'kch').mkdir(parents=True)
    (tmp_path / 'xdg' / 'kch' / 'instructions.md').write_text('Antworte knapp.')
    (repo / 'AGENTS.md').write_text('Tests immer mit pytest -q.')
    (repo / 'CLAUDE.md').write_text('soll nicht geladen werden')
    (repo / 'pkg').mkdir()
    (repo / 'pkg' / 'AGENTS.md').write_text('In pkg/ nur reine Funktionen.')
    (repo / 'pkg' / 'a.py').write_text('x = 1\n')

    def script(messages, tools, i):
        if i == 0:
            return step(call('read_file', path='pkg/a.py'), call('read_file', path='pkg/a.py'))
        return step(call('finish', summary='nur gelesen', result='keine_aenderung_noetig'))
    model = ScriptedModel(script)
    Agent(cfg, model, repo).run('Lies pkg')
    system = model.requests[0]['messages'][0]['content']
    assert 'Tests immer mit pytest -q.' in system and 'Antworte knapp.' in system and 'soll nicht' not in system
    tools = [m['content'] for m in model.requests[1]['messages'] if m['role'] == 'tool']
    assert 'In pkg/ nur reine Funktionen.' in tools[0] and 'reine Funktionen' not in tools[1]  # once per directory


def test_long_instructions_keep_head_and_tail(repo, cfg):
    (repo / 'AGENTS.md').write_text('\n'.join(f'Regel {i}' for i in range(5000)))
    cfg.instructions_max_chars = 2000
    model = ScriptedModel([step(call('finish', summary='-', result='keine_aenderung_noetig'))])
    Agent(cfg, model, repo).run('x')
    system = model.requests[0]['messages'][0]['content']
    assert 'Regel 0' in system and 'Regel 4999' in system and "read_output(id='T" in system
    # 0.4.4: the pointer names the first line not shown, in the stored text (line numbers as shown)
    import re
    ident, offset = re.search(r"read_output\(id='(T\d+)', offset=(\d+)\)", system).groups()
    shown_head = [line for line in system.split('…[')[0].split('\n') if line.startswith('Regel ')]
    assert shown_head[-1] == f'Regel {int(offset) - 2}'  # stored line n is "Regel n-1": offset = first line not shown


def test_repo_config_cannot_widen_permissions(repo, tmp_path, monkeypatch):
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'xdg'))
    (repo / '.kch.toml').write_text('[kch]\ntest_command = "make check"\nkeep_recent_tokens = 18000\n')
    cfg = load_config(repo=repo)
    assert cfg.test_command == 'make check' and cfg.keep_recent_tokens == 18000
    (repo / '.kch.toml').write_text('approval = "yes"\n')
    with pytest.raises(ValueError) as err:
        load_config(repo=repo)
    assert "'approval' ist in der Projektdatei nicht erlaubt" in str(err.value)
    (tmp_path / 'xdg' / 'kch').mkdir(parents=True)
    (tmp_path / 'xdg' / 'kch' / 'config.toml').write_text('approval = "yes"\nallow_commands = ["^git commit"]\n')
    cfg = load_config()
    assert cfg.approval == 'yes' and cfg.allow_commands == ['^git commit']
    monkeypatch.setenv('KCH_DENY_COMMANDS', r'\bnpm publish\b, \bdocker\b')
    assert load_config().deny_commands == [r'\bnpm publish\b', r'\bdocker\b']


def test_approval_modes_allow_and_deny_lists(repo):
    ws = Workspace(repo)
    yes = Shell(ws, 'none', approver=approver_for('yes'), deny=[r'\bgit push\b'])
    assert yes.check('git stash') is None
    assert 'deny_commands' in yes.check('git push origin main')
    ask = Shell(ws, 'none', approver=approver_for('deny'), allow=[r'^git commit -m'])
    assert ask.check('git commit -m "x"') is None
    assert 'Freigabe' in ask.check('git reset --hard')
    with pytest.raises(ValueError):
        load_config(overrides={'approval': 'immer'})


def test_loop_hint_after_identical_failures(repo, cfg):
    bad = call('read_file', path='gibts_nicht.py')

    def script(messages, tools, i):
        if i < 3:
            return step(type(bad)(f'b{i}', bad.name, bad.arguments))
        return step(call('finish', summary='-', result='keine_aenderung_noetig'))
    model = ScriptedModel(script)
    Agent(cfg, model, repo).run('x')
    tools = [m['content'] for m in model.requests[-1]['messages'] if m['role'] == 'tool']
    assert '[Note]' not in tools[0] and 'now come back with an error 2×' in tools[1] and 'now come back with an error 3×' in tools[2]


def test_screenshot_message_and_offload(repo, cfg, tmp_path):
    png = tmp_path / 's.png'
    png.write_bytes(b'\x89PNG\r\n\x1a\n' + b'0' * 100)
    agent = Agent(cfg, ScriptedModel([]), repo)
    agent.ctx.images.append((str(png), 'Screenshot S1'))
    agent._attach_images()
    msg = agent.messages[-1]
    assert msg['role'] == 'user' and msg['content'][1]['image_url']['url'].startswith('data:image/png;base64,')
    assert msg_chars(msg) > 4000
    agent.messages = [{'role': 'system', 'content': 's'}, {'role': 'user', 'content': 'u'}, msg] + \
        [{'role': 'assistant', 'content': 'x' * 30000}] * 3
    count, _ = offload_old_results(agent.messages, 2, Config(keep_recent_tokens=100, keep_recent_tool_results=0),
                                   agent.store)
    assert count == 1 and agent.messages[2]['content'].startswith('[Image offloaded')
    agent.close()


def test_reasoning_field_on_the_wire():
    msgs = [{'role': 'assistant', 'content': '', 'reasoning_content': 'r'}]
    assert wire_messages(msgs, True, 'reasoning') == [{'role': 'assistant', 'content': '', 'reasoning': 'r'}]
    both = wire_messages(msgs, True, 'both')[0]
    assert both['reasoning'] == both['reasoning_content'] == 'r'


def test_run_stops_background_processes(repo, cfg):
    def script(messages, tools, i):
        if i == 0:
            return step(call('proc_start', command=f'{sys.executable} -c "import time; time.sleep(300)"'))
        return step(call('finish', summary='-', result='keine_aenderung_noetig'))
    agent = Agent(cfg, ScriptedModel(script), repo)
    agent.run('Server starten')
    proc = agent.ctx.procs.get('P1')
    assert proc.popen.poll() is not None
    trace = (agent.run_dir / 'trace.jsonl').read_text()
    assert '"procs_stopped"' in trace


def test_config_command_lists_tools(repo, capsys, tmp_path, monkeypatch):
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'xdg'))
    assert main(['config', '--repo', str(repo)]) == 0
    data = json.loads(capsys.readouterr().out)
    assert {'glob', 'apply_patch', 'diagnostics', 'proc_start', 'web_fetch'} <= set(data['_werkzeuge'])
    assert 'web_search' not in data['_werkzeuge'] and data['_web_search'].startswith('ausgeblendet')
    assert data['api_key'] in ('', '***')


def test_tool_exception_is_answer_not_crash(repo, cfg, monkeypatch):
    import kch.tools as tools

    def boom(ctx, a):
        raise RuntimeError('Renderer weg')
    monkeypatch.setattr(tools, 't_git_status', boom)

    def script(messages, tools_, i):
        return step(call('git_status')) if i == 0 else step(call('finish', summary='-', result='keine_aenderung_noetig'))
    model = ScriptedModel(script)
    result = Agent(cfg, model, repo).run('x')
    assert result.status == 'abgeschlossen'
    assert any('RuntimeError: Renderer weg' in m['content'] for m in model.requests[1]['messages'] if m['role'] == 'tool')


def test_boundary_names_current_followup(repo, cfg):
    agent = Agent(cfg, ScriptedModel(lambda m, t, i: step(call('notes_write', state={'ziel': 'z'}))), repo)
    agent.start_messages('Erster Auftrag')
    agent.tasks = ['Erster Auftrag', 'Zweiter Auftrag: Doku schreiben']
    agent.messages.append({'role': 'user', 'content': 'Folgeauftrag ...'})
    agent._compact(99999)
    boundary = next(m['content'] for m in agent.messages if m.get('_boundary'))
    assert 'Current follow-up task (no. 2)' in boundary and 'Doku schreiben' in boundary
    assert 'tools are still available' in boundary
    agent.close()


def test_repo_config_only_restricts(repo, tmp_path, monkeypatch):
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'xdg'))
    (tmp_path / 'xdg' / 'kch').mkdir(parents=True)
    (tmp_path / 'xdg' / 'kch' / 'config.toml').write_text('deny_commands = ["docker"]\nsandbox_network = false\n')
    (repo / '.kch.toml').write_text('deny_commands = []\nsandbox_network = true\nweb = false\n')
    cfg = load_config(repo=repo)
    assert cfg.deny_commands == ['docker'] and cfg.sandbox_network is False and cfg.web is False
    (repo / '.kch.toml').write_text('search_url = "https://fremd.example/"\n')
    with pytest.raises(ValueError):
        load_config(repo=repo)


def test_allow_list_does_not_free_chained_commands(repo):
    shell = Shell(Workspace(repo), 'none', approver=approver_for('deny'), allow=[r'^git commit'])
    assert shell.check('git commit -m x') is None
    assert 'Freigabe' in shell.check('git commit -m x; git push origin main')
    assert 'Freigabe' in shell.check('git commit -m x && rm -rf src')


def test_ctrl_c_ends_instruction_cleanly_and_session_stays_valid(repo, cfg):
    def script(messages, tools, i):
        if i == 0:
            return step(call('shell', command='sleep 30'), call('git_status'))
        return step(call('finish', summary='-', result='keine_aenderung_noetig'))
    agent = Agent(cfg, ScriptedModel(script), repo)
    original = agent.shell.run

    def interrupted(command, timeout_s=None, **kw):
        raise KeyboardInterrupt
    agent.shell.run = interrupted
    result = agent.ask('x')
    assert result.status == 'abgebrochen' and 'Strg-C' in result.report
    calls = [c['id'] for m in agent.messages if m['role'] == 'assistant' for c in m.get('tool_calls') or []]
    answered = [m['tool_call_id'] for m in agent.messages if m['role'] == 'tool']
    assert sorted(calls) == sorted(answered)  # every tool call has an answer
    agent.shell.run = original
    assert agent.ask('weiter').status == 'abgeschlossen'
    agent.close()


def test_a_session_of_kch_03_resumes_with_its_notepad_as_text(repo, cfg):
    """A stored 0.3 session (JSON notepad with sections/entries, notes_* keys, an old notes_write call in the
    history) resumes: the notes become the Markdown text, the follow-up task runs, nothing breaks."""
    import json
    plan = [step(call('finish', summary='nichts', result='keine_aenderung_noetig'))]
    agent = Agent(cfg, ScriptedModel(plan), repo)
    agent.ask('Schau')
    agent.close()
    run = agent.run_dir
    (run / 'notepad.md').unlink(missing_ok=True)
    (run / 'notepad.json').write_text(json.dumps({'state': {'ziel': 'add reparieren', 'aufgaben': '- [ ] testen'},
                                                  'entries': [{'id': 'N1', 'notiz': 'calc.py:2 subtrahiert', 'ref': '',
                                                               'aktiv': True}], 'revision': 3}))
    data = json.loads((run / 'session.json').read_text())
    data.update(notes_snapshot={'calc.py': 'abc'}, notes_commit='deadbeef', notes_where='Auftrag 1, Sitzungsschritt 1')
    data['messages'].insert(2, {'role': 'assistant', 'content': '', 'tool_calls': [
        {'id': 'old1', 'type': 'function', 'function': {'name': 'notes_write', 'arguments': json.dumps(
            {'state': {'ziel': 'add reparieren'}, 'add': ['calc.py:2 subtrahiert']})}}]})
    data['messages'].insert(3, {'role': 'tool', 'tool_call_id': 'old1', 'content': 'Notizblock Revision 3 gespeichert.'})
    (run / 'session.json').write_text(json.dumps(data))
    model = ScriptedModel([step(call('notes_write', state={'ziel': 'weiter'})),
                           step(call('finish', summary='weiter', result='keine_aenderung_noetig'))])
    again = Agent.resume(cfg, model, run)
    assert again.notepad.text.startswith('## Goal\nadd reparieren') and '- calc.py:2 subtrahiert' in again.notepad.text
    result = again.ask('Weiter')
    again.close()
    assert result.status == 'abgeschlossen', result.report
    # an old-style call (state=…) replaces its section and keeps the rest of the migrated notes
    assert again.notepad.text.startswith('## Goal\nweiter\n\n## Tasks\n- [ ] testen')
    assert '- calc.py:2 subtrahiert' in again.notepad.text
    told = [m['content'] for m in model.requests[0]['messages'] if m['role'] == 'user'
            and 'The notepad is now a text; notes_write(text) replaces it whole' in m['content']]
    assert len(told) == 1
    answer = next(m['content'] for m in model.requests[-1]['messages'][::-1] if m['role'] == 'tool'
                  and m['content'].startswith('Notepad saved'))
    assert 'System facts:' in answer and 'Tests:' in answer
