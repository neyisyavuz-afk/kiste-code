"""Agent-loop robustness against Qwen-style replies, end to end through the HTTP client.

The model is the fake vLLM server in ``fake_qwen.py`` (raw Qwen text -> vLLM reasoning and
qwen3_coder tool-call parsing, vLLM's request validation and length limits). No real model.
"""
import json

from kch.agent import Agent
from kch.config import Config
from kch.model import OpenAIChatModel, ScriptedModel

from conftest import PYTEST, call, step, TEST_MODEL
from fake_qwen import FakeQwen, Raw, xml_call

FINISH = xml_call('finish', summary='erledigt', result='keine_aenderung_noetig')


def make_cfg(tmp_path, url, **kw):
    base = dict(sandbox='none', state_dir=str(tmp_path / 'state'), base_url=url, model=TEST_MODEL,
                test_command=PYTEST + ' -q -p no:cacheprovider')
    base.update(kw)
    return Config(**base)


def run_fake(tmp_path, repo, script, task='Aufgabe', window=150000, cpt=3.5, **kw):
    server = FakeQwen(script, window=window, chars_per_token=cpt)
    try:
        cfg = make_cfg(tmp_path, server.url, **kw)
        agent = Agent(cfg, OpenAIChatModel(cfg, retries=0), repo)
        result = agent.run(task)
    finally:
        server.close()
    return server, agent, result


def tool_texts(body):
    return [m['content'] for m in body['messages'] if m['role'] == 'tool']


def users(body):
    return [m['content'] for m in body['messages'] if m['role'] == 'user']


def test_call_cut_by_length_is_not_executed(repo, tmp_path):
    """vLLM's qwen3_coder parser turns a reply cut mid tool call into a call with a truncated last
    parameter; executing it would write half a file."""
    def script(body, i):
        if i == 0:
            return '<think>Ich schreibe die Datei.</think>\n\n' + xml_call('write_file', path='big.py',
                                                                            content='x = 1\n' * 400)
        return FINISH
    server, agent, result = run_fake(tmp_path, repo, script, max_reply_tokens=300)
    assert not (repo / 'big.py').exists()
    answer = tool_texts(server.requests[1])[-1]
    assert 'abgeschnitten' in answer.lower() and 'nicht ausgeführt' in answer
    assert result.status != 'abgebrochen' and not server.errors


def test_broken_json_tool_call_gets_error_and_replay_stays_valid(repo, tmp_path):
    """A text tool call with broken JSON must be answered with an error – and the stored assistant
    turn must not carry the broken JSON (vLLM json.loads it on replay -> HTTP 400 forever)."""
    def script(body, i):
        if i == 0:
            return Raw('<tool_call>\n{"name": "read_file", "arguments": {"path": "calc.py"}\n</tool_call>',
                       tool_parser=False)
        return FINISH
    server, agent, result = run_fake(tmp_path, repo, script)
    assert not server.errors, server.errors
    assert 'kein gültiges JSON' in tool_texts(server.requests[1])[-1]
    assert result.status != 'abgebrochen'


def test_raw_newlines_inside_json_strings_are_accepted(repo, tmp_path):
    """Models write code with literal newlines inside JSON strings; strict JSON rejects that."""
    text = '<tool_call>\n{"name": "write_file", "arguments": {"path": "n.py", "content": "a = 1\nb = 2\n"}}\n</tool_call>'

    def script(body, i):
        return Raw(text, tool_parser=False) if i == 0 else FINISH
    server, agent, result = run_fake(tmp_path, repo, script)
    assert (repo / 'n.py').read_text() == 'a = 1\nb = 2\n'
    assert not server.errors, server.errors
    sent = next(m for m in server.requests[1]['messages'] if m.get('tool_calls'))
    assert json.loads(sent['tool_calls'][0]['function']['arguments'])['path'] == 'n.py'


def test_reasoning_only_and_empty_replies_get_a_nudge(repo, tmp_path):
    def script(body, i):
        if i == 0:
            return '<think>Ich sollte zuerst calc.py lesen.</think>'
        if i == 1:
            return ''
        return xml_call('finish', summary='Analyse fertig', result='keine_aenderung_noetig')
    server, agent, result = run_fake(tmp_path, repo, script)
    assert len(server.requests) == 3
    assert any('weder einen Werkzeugaufruf' in u for u in users(server.requests[1]))
    assert 'Analyse fertig' in result.report and result.status == 'abgeschlossen'


def test_broken_tool_markup_in_plain_text_is_not_a_finish(repo, tmp_path):
    def script(body, i):
        if i == 0:  # no parser match: an unclosed parameter without <tool_call>
            return Raw('Ich lese die Datei.\n<function=read_file>\n<parameter=path>\ncalc.py', tool_parser=False)
        return FINISH
    server, agent, result = run_fake(tmp_path, repo, script)
    assert len(server.requests) == 2
    assert any('Werkzeugaufruf' in u and 'Format' in u for u in users(server.requests[1]))


def test_bare_function_block_without_tool_call_wrapper_runs(repo, tmp_path):
    def script(body, i):
        if i == 0:
            return Raw('<function=read_file>\n<parameter=path>\ncalc.py\n</parameter>\n</function>', tool_parser=False)
        return FINISH
    server, agent, result = run_fake(tmp_path, repo, script)
    assert 'def add' in tool_texts(server.requests[1])[-1]


def test_endless_truncated_reasoning_stops_visibly(repo, tmp_path):
    """A reasoning repetition loop hits the reply limit again and again: stop after three, with a reason."""
    server, agent, result = run_fake(tmp_path, repo, lambda body, i: '<think>' + 'hmm ' * 5000,
                                     max_reply_tokens=200, max_steps=20)
    assert len(server.requests) == 3
    assert result.status == 'abgebrochen' and 'Antwortlimit' in result.report


def test_served_window_smaller_than_configured_recovers(repo, tmp_path):
    """context_window=150000 but the server runs a short context: the first request is refused
    (prompt + max_tokens too large). kch takes the served window from the error and goes on."""
    server, agent, result = run_fake(tmp_path, repo, lambda body, i: FINISH, window=24000)
    assert result.status == 'abgeschlossen', result.report
    assert server.requests[-1]['max_tokens'] <= 24000 // 7
    assert '24000' in result.report


def test_reply_budget_shrinks_near_the_window(repo, cfg):
    model = ScriptedModel([step(call('finish', summary='x', result='keine_aenderung_noetig'))])
    agent = Agent(cfg, model, repo)
    agent.start_messages('x')
    agent.messages.append({'role': 'user', 'content': 'y' * 3 * 135000})  # ~135k tokens estimated
    agent._call()
    assert model.requests[0]['max_tokens'] < cfg.reply_tokens


def test_hallucinated_parameter_names_and_tool_names(repo, tmp_path):
    def script(body, i):
        if i == 0:
            return xml_call('read_file', file_path='calc.py') + xml_call('read_flie', path='calc.py')
        return FINISH
    server, agent, result = run_fake(tmp_path, repo, script)
    first, second = tool_texts(server.requests[1])[-2:]
    assert 'def add' in first
    assert 'read_file' in second and 'Meintest du' in second


def test_identical_successful_calls_get_a_hint(repo, cfg):
    calls = [step(call('search', pattern='def add')) for _ in range(3)]  # read_file: 2nd read is a pointer
    model = ScriptedModel(calls + [step(call('finish', summary='x', result='keine_aenderung_noetig'))])
    Agent(cfg, model, repo).run('Lies')
    last_result = [m for m in model.requests[3]['messages'] if m['role'] == 'tool'][-1]['content']
    assert 'gleiches Ergebnis' in last_result


def test_internal_error_still_writes_a_report(repo, cfg):
    class Broken:
        def complete(self, *a, **k):
            raise ValueError('kaputt')
    result = Agent(cfg, Broken(), repo).run('x')
    assert result.status == 'abgebrochen' and 'Interner Fehler: ValueError: kaputt' in result.report
    assert result.report_path.is_file()


def test_realistic_qwen_session_end_to_end(repo, tmp_path):
    """Reasoning + several calls per turn + a huge shell output + edit + tests + diff + finish,
    every request validated like vLLM does."""
    plan = [
        '<think>Erst lesen.</think>\n\n' + xml_call('read_file', path='calc.py') + '\n'
        + xml_call('shell', command='python3 -c "print(\'x\' * 200000)"'),
        '<think>Fehler in add.</think>\n' + xml_call('edit_file', path='calc.py', old_string='    return a - b',
                                                    new_string='    return a + b'),
        xml_call('run_tests') + xml_call('git_diff'),
        xml_call('finish', summary='add repariert, Tests grün', result='geaendert', changed_files=['calc.py']),
    ]
    server, agent, result = run_fake(tmp_path, repo, lambda body, i: plan[min(i, len(plan) - 1)], task='Repariere add')
    assert not server.errors
    assert result.status == 'abgeschlossen', result.report
    shell_result = tool_texts(server.requests[1])[-1]
    assert 'read_output' in shell_result and len(shell_result) < 13000
    assert server.requests[1]['messages'][2]['reasoning_content'] == 'Erst lesen.'


def test_notes_turn_cut_at_reply_limit_does_not_overwrite_notepad(repo, tmp_path):
    from kch.model import Reply
    from kch.prompt import NOTES_TURN
    from conftest import estimate, last_user
    cfg = Config(model=TEST_MODEL, sandbox='none', state_dir=str(tmp_path / 'state'), context_window=12000, inline_result_chars=4000,
                 keep_recent_tool_results=2)

    def script(messages, tools, i):
        if last_user(messages).startswith(NOTES_TURN):
            from kch.model import ToolCall
            return Reply(tool_calls=[ToolCall('cut1', 'notes_write', '{"state": {"ziel": "HALB"}}')], finish_reason='length')
        if i == 0:
            return step(call('notes_write', state={'ziel': 'Vollständiges Ziel'}))
        if i > 12:
            return step(call('finish', summary='ok', result='keine_aenderung_noetig'))
        return step(call('shell', command="python3 -c \"print('z ' * 3000)\""), prompt_tokens=estimate(messages),
                    reasoning=f'Gedanke {i} ' * 250)
    agent = Agent(cfg, ScriptedModel(script), repo)
    result = agent.run('Viel Ausgabe')
    assert result.compactions >= 1
    assert 'Vollständiges Ziel' in agent.notepad.text and 'HALB' not in agent.notepad.text
