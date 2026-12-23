"""E: accept unambiguous tool-call variants with a note, refuse ambiguous ones naming both readings."""
import json
import pytest
from kiste_code.agent import Agent
from kiste_code.model import ScriptedModel
from kiste_code.tools import Registry, Tool, ToolError, build_registry
from conftest import call, step
def test_unambiguous_key_typo_and_alias_are_accepted_and_reported(repo, cfg):
    model = ScriptedModel([
        step(call('read_file', path='calc.py', limt=2)),
        step(call('read_file', file_path='calc.py', limit=1)),
        step(call('finish', summary='read', result='no_change_needed'))])
    Agent(cfg, model, repo).run('Read')
    texts = [m['content'] for m in model.requests[-1]['messages'] if m['role'] == 'tool']
    assert 'lines 1–2 of 6' in texts[0] and "'limt'" in texts[0] and "'limit'" in texts[0]
    assert 'lines 1–1 of 6' in texts[1] and "'file_path'" in texts[1] and "'path'" in texts[1]
def test_registry_reports_what_it_read():
    reg = build_registry()
    _, args = reg.parse('read_file', json.dumps({'path': 'calc.py', 'limt': 3}))
    assert args == {'path': 'calc.py', 'limit': 3}
    assert any("'limt'" in n and "'limit'" in n for n in reg.last_notes)
    _, args = reg.parse('search', json.dumps({'query': 'x'}))
    assert args == {'pattern': 'x'} and any("'query'" in n and "'pattern'" in n for n in reg.last_notes)
def test_ambiguous_typo_names_the_spot_and_both_readings():
    schema = {'type': 'object', 'properties': {'limit': {'type': 'integer'}, 'light': {'type': 'integer'}},
              'required': [], 'additionalProperties': False}
    reg = Registry([Tool('demo', '', schema, lambda ctx, a: '')])
    with pytest.raises(ToolError) as err:
        reg.parse('demo', json.dumps({'ligit': 2}))
    text = str(err.value)
    assert "'ligit'" in text and "'limit'" in text and "'light'" in text and 'got 2' in text
def test_only_real_typos_are_accepted_and_side_effects_take_none():
    reg = build_registry()
    cases = [
        ('edit_file', {'path': 'a.py', 'old_string': 'x', 'new_string': 'y', 'replace_first': True}, 'replace_all'),
        ('proc_start', {'comment': 'touch RAN'}, 'command'),
        ('proc_start', {'comand': 'touch RAN'}, 'command'),
        ('shell', {'command': 'ls', 'timeout_ms': 60000}, 'timeout_s'),
        ('shell', {'command': 'ls', 'timeout': 5}, 'timeout_s'),
        ('shell', {'command': 'ls', 'timout_s': 5}, 'timeout_s'),
        ('read_file', {'path': 'a.py', 'limti': 2}, 'limit'),
        ('read_file', {'path': 'a.py', 'not_path': 'b.py'}, 'path'),
        ('finish', {'summary': 's', 'result': 'changed', 'evidence': 'green'}, None)]
    for name, args, hint in cases:
        with pytest.raises(ToolError) as err:
            reg.parse(name, json.dumps(args))
        if hint:
            assert hint in str(err.value) and 'Did you mean' in str(err.value), (name, str(err.value))
    _, args = reg.parse('read_file', json.dumps({'path': 'a.py', 'limt': 2}))
    assert args == {'path': 'a.py', 'limit': 2}
    _, args = reg.parse('finish', json.dumps({'summary': 's', 'result': 'changed', 'blokcers': ['b']}))
    assert args['blockers'] == ['b']
def test_finish_hints_and_blockers_accept_plain_text_line_by_line():
    reg = build_registry()
    for key in ('hints', 'blockers'):
        value = '- The favicon is missing, not related\n2. second line'
        _, args = reg.parse('finish', json.dumps({'summary': 's', 'result': 'changed', key: value}))
        assert args[key] == ['The favicon is missing, not related', 'second line']
def test_path_lists_refuse_garbage_and_ambiguity():
    reg = build_registry()
    for value in ("['a.py']", '["a.py","b.py"', '{"a":1}'):
        with pytest.raises(ToolError) as err:
            reg.parse('finish', json.dumps({'summary': 's', 'result': 'changed', 'changed_files': value}))
        assert 'changed_files' in str(err.value)
    for value in ('src/a,b.py', 'null'):
        with pytest.raises(ToolError) as err:
            reg.parse('diagnostics', json.dumps({'paths': value}))
        assert 'paths' in str(err.value)
    _, args = reg.parse('finish', json.dumps({'summary': 's', 'result': 'changed', 'changed_files': ''}))
    assert args['changed_files'] == []
    _, args = reg.parse('finish', json.dumps({
        'summary': 's', 'result': 'changed', 'changed_files': '["a.py", "b.py"]'}))
    assert args['changed_files'] == ['a.py', 'b.py']
def test_same_alias_value_is_kept_once_and_null_next_to_a_value_is_ignored():
    reg = build_registry()
    _, args = reg.parse('finish', json.dumps({
        'summary': 's', 'result': 'changed', 'open_points': ['x'], 'blockers': ['x']}))
    assert args['blockers'] == ['x']
    assert any('kept once' in n or 'read together' in n for n in reg.last_notes)
    _, args = reg.parse('edit_file', json.dumps({
        'path': None, 'file_path': 'a.py', 'old_str': None, 'old_string': 'x', 'new_string': 'y'}))
    assert args['path'] == 'a.py' and args['old_string'] == 'x'
def test_conflicting_alias_and_canonical_are_refused_with_both_values():
    reg = build_registry()
    with pytest.raises(ToolError) as err:
        reg.parse('read_file', json.dumps({'path': 'calc.py', 'file_path': 'other.py'}))
    text = str(err.value)
    assert "'file_path'" in text and "'path'" in text and 'calc.py' in text and 'other.py' in text
def test_json_list_text_and_single_item_text_are_parsed_and_reported():
    reg = build_registry()
    _, args = reg.parse('multi_edit', json.dumps({
        'path': 'calc.py', 'edits': json.dumps([{'old_string': 'a', 'new_string': 'b'}])}))
    assert args['edits'] == [{'old_string': 'a', 'new_string': 'b'}]
    assert any("'edits'" in n and 'JSON list' in n for n in reg.last_notes)
    _, args = reg.parse('finish', json.dumps({
        'summary': 's', 'result': 'no_change_needed', 'changed_files': 'calc.py'}))
    assert args['changed_files'] == ['calc.py']
    _, args = reg.parse('diagnostics', json.dumps({'paths': 'calc.py'}))
    assert args['paths'] == ['calc.py']
    assert any("'paths'" in n and 'one-item list' in n for n in reg.last_notes)
def test_comma_separated_list_text_is_ambiguous_and_refused():
    """Not in finish: what was changed kcode knows itself, a wrong split does no harm there."""
    reg = build_registry()
    with pytest.raises(ToolError) as err:
        reg.parse('diagnostics', json.dumps({'paths': 'a.py, b.py'}))
    text = str(err.value)
    assert 'a.py, b.py' in text and 'JSON list' in text and 'one item' in text
    _, args = reg.parse('finish', json.dumps({'summary': 's', 'result': 'changed', 'changed_files': 'a.py, b.py'}))
    assert args['changed_files'] == ['a.py', 'b.py']
def test_numbers_are_never_guessed_from_a_typo_formula():
    reg = build_registry()
    for value in ('3*4', 2.5, '1.5'):
        with pytest.raises(ToolError) as err:
            reg.parse('read_file', json.dumps({'path': 'calc.py', 'limit': value}))
        assert 'allowed: integer' in str(err.value) or 'no decimals' in str(err.value)
    _, args = reg.parse('read_file', json.dumps({'path': 'calc.py', 'limit': '2.0'}))
    assert args['limit'] == 2
# Tools whose parameter typos are read anyway: they change nothing, or (finish) no name lies near another meaning.
# A new tool must be added here deliberately; everything with an effect refuses the call instead.
TYPO_TOLERANT = {'read_file', 'search', 'glob', 'outline', 'proc_logs', 'read_output', 'web_fetch', 'web_search', 'finish'}
def test_no_tool_with_an_effect_reads_a_typo(cfg):
    from kiste_code.tools import _no_typo
    reg = build_registry(cfg, browser=True, search=True, github=True)
    assert {n for n, t in reg.tools.items() if not _no_typo(t)} == TYPO_TOLERANT
    for key in ('next', 'test', 'txt'):  # would replace the whole notepad
        with pytest.raises(ToolError, match=f'unknown parameters {key}'):
            reg.parse('notes_write', json.dumps({key: 'only the next step'}))
    assert reg.parse('notes_write', '{"notes": "x"}')[1] == {'text': 'x'}  # the known alias stays
def test_viewport_schema_accepts_exactly_what_the_browser_accepts(cfg):
    from kiste_code.browser import _viewport
    reg = build_registry(cfg, browser=True)
    for value in ('390x844', '390 x 844', ' 390×844 ', '390 × 844', '9x9', 'phone', '390x844px', '390'):
        def accepted(check):
            try:
                check()
                return True
            except ToolError:
                return False
        by_schema = accepted(lambda: reg.parse('browser_open', json.dumps({'url': 'http://x', 'viewport': value})))
        assert by_schema == accepted(lambda: _viewport(value)) == (value.strip()[-3:] == '844'), value
