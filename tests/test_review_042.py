"""0.4.2: findings of the broad review – measurement, deletion list, bugs, new levers. Facts, never rules."""
import json
from pathlib import Path

from kiste_code.agent import Agent
from kiste_code.model import ScriptedModel, reply_from_payload

from conftest import call, step, TEST_MODEL

def _trace(agent):
    return [json.loads(line) for line in (agent.run_dir / 'trace.jsonl').read_text().splitlines()]


# ---- Package 1: measurement ---------------------------------------------------------------------------------
def test_tool_event_carries_error_and_bench_counts_it(repo, cfg):
    plan = [step(call('read_file', path='missing.py'), call('read_file', path='calc.py')),
            step(call('finish', summary='x', result='keine_aenderung_noetig'))]
    agent = Agent(cfg, ScriptedModel(plan), repo)
    agent.run('Look')
    tools = [e for e in _trace(agent) if e['kind'] == 'tool']
    assert tools[0]['name'] == 'read_file' and tools[0]['error'].startswith('Error')
    assert 'error' not in tools[1]
    from bench.runner.run_bench import parse_kch
    parsed = parse_kch('', agent.run_dir)
    assert parsed['tool_errors'] == 1


def test_cached_tokens_from_usage_details_reach_the_trace(repo, cfg):
    reply = reply_from_payload({'choices': [{'message': {'content': 'x'}, 'finish_reason': 'stop'}],
                                'usage': {'prompt_tokens': 100, 'completion_tokens': 5,
                                          'prompt_tokens_details': {'cached_tokens': 64}}})
    assert reply.cached_tokens == 64
    assert reply_from_payload({'choices': [{'message': {'content': 'x'}}], 'usage': {}}).cached_tokens is None
    done = step(call('finish', summary='x', result='keine_aenderung_noetig'))
    done.cached_tokens = 64
    agent = Agent(cfg, ScriptedModel([done]), repo)
    agent.run('Look')
    model = [e for e in _trace(agent) if e['kind'] == 'model']
    assert model[0]['cached_tokens'] == 64


# ---- Package 2: deletion list -------------------------------------------------------------------------------
def test_deleted_rule_texts_are_gone():
    from kiste_code import prompt
    from kiste_code.sandbox import Shell
    assert 'timeout 60' not in Shell._limit_note(30) and 'time limit 30s' in Shell._limit_note(30)
    for text in (prompt.TRUNCATED_CALL, prompt.LENGTH_CONTINUE):
        assert 'shorter' not in text and '{tokens} tokens' in text and 'split' in text


def test_non_utf8_edit_names_the_fact_and_the_alternatives(repo, cfg):
    (repo / 'latin.txt').write_bytes('Café\n'.encode('latin-1'))
    plan = [step(call('edit_file', path='latin.txt', old_string='Ca', new_string='Hello')),
            step(call('finish', summary='x', result='keine_aenderung_noetig'))]
    model = ScriptedModel(plan)
    Agent(cfg, model, repo).run('Change')
    answer = next(m['content'] for m in model.requests[1]['messages'] if m['role'] == 'tool')
    assert 'only UTF-8' in answer and 'write_file' in answer and 'shell' in answer and 'ask' not in answer


def test_commit_push_rule_is_said_once_in_the_shell_description(cfg):
    from kiste_code import prompt
    from kiste_code.tools import build_registry
    text = prompt.system_prompt('/r')
    assert 'commit or push' not in text and '5. Close with finish' in text
    shell = next(t for t in build_registry(cfg).schemas() if t['function']['name'] == 'shell')
    assert 'commit/push' in shell['function']['description']


def test_plain_answer_ends_the_turn_in_chat_but_gets_facts_headless(repo, cfg):
    from kiste_code import prompt
    fix = dict(path='calc.py', old_string='    return a - b', new_string='    return a + b')
    chat = ScriptedModel([step(call('edit_file', **fix)), step(content='Should I change mul too?')])
    agent = Agent(cfg, chat, repo)
    result = agent.ask('Fix add')  # chat / TUI
    agent.close()
    assert len(chat.requests) == 2 and 'Should I change mul' in result.report
    assert prompt.PLAIN_END_OPEN.split('{')[0] not in json.dumps(chat.requests[-1]['messages'], ensure_ascii=False)
    other = dict(path='calc.py', old_string='    return a * b', new_string='    return b * a')
    headless = ScriptedModel([step(call('edit_file', **other)), step(content='Done.'), step(content='Done.')])
    Agent(cfg, headless, repo).run('Fix add')  # kcode run
    assert len(headless.requests) == 3


# ---- Package 3: bugs ------------------------------------------------------------------------------------------
FIX = dict(path='calc.py', old_string='    return a - b', new_string='    return a + b')


def _done(files=('calc.py',), **extra):
    return step(call('finish', summary='s', result='geaendert', changed_files=list(files), **extra))


def test_m1_effort_for_the_qwen_template():
    from kiste_code.config import Config, effort_note, effort_sent
    from kiste_code.model import effort_fields
    qwen = Config(model=TEST_MODEL)  # chat_template_kwargs (Qwen without a named provider)
    assert effort_fields(qwen, 'off') == {'chat_template_kwargs': {'enable_thinking': False}}
    for level in ('xhigh', 'high', 'medium', 'low'):  # every level arrives as the human chose it (0.5: no high->xhigh)
        assert effort_fields(qwen, level) == {'chat_template_kwargs': {'reasoning_effort': level}}
        assert effort_note(qwen, level) == ''
    assert effort_sent(qwen, 'off') and effort_note(qwen, 'off') == ''
    extra = Config(model=TEST_MODEL, extra_body={'chat_template_kwargs': {'reasoning_effort': 'low', 'x': 1}})
    assert effort_fields(extra, 'off') == {'chat_template_kwargs': {'x': 1, 'enable_thinking': False}}
    mapped = Config(model=TEST_MODEL, reasoning_effort_map={'high': 'xhigh'})  # the profile's map: the human's own choice
    assert effort_fields(mapped, 'high') == {'chat_template_kwargs': {'reasoning_effort': 'xhigh'}}
    assert effort_note(mapped, 'high') == ' (sent as xhigh)'
    other = Config(model='gpt-x', reasoning_effort_via='reasoning_effort')  # other routes: high stays high
    assert effort_fields(other, 'high') == {'reasoning_effort': 'high'} and effort_fields(other, 'off') == {}


def test_m1_status_line_and_report_name_the_sent_level(repo, cfg):
    cfg.reasoning_effort = 'high'
    agent = Agent(cfg, ScriptedModel([step(call('finish', summary='x', result='keine_aenderung_noetig'))]), repo)
    result = agent.run('Look')
    assert 'effort high' in result.report and 'sent as' not in result.report  # sent unchanged
    assert agent.effort == 'high'  # the human's level stays; kcode never changes it


def test_m1_template_accepts_what_kch_sends():
    """The real Qwen 3.8 template (read only, if QWEN_CHAT_TEMPLATE points to it) renders every level kcode sends."""
    import os
    import pytest
    template = Path(os.environ.get('QWEN_CHAT_TEMPLATE', '/nonexistent/chat_template.jinja'))
    jinja2 = pytest.importorskip('jinja2')
    if not template.is_file():
        pytest.skip('Qwen template not present')
    from kiste_code.config import Config, EFFORTS
    from kiste_code.model import effort_fields
    env = jinja2.Environment()
    env.globals['raise_exception'] = lambda msg: (_ for _ in ()).throw(ValueError(msg))
    tpl = env.from_string(template.read_text())
    for level in EFFORTS:
        # the Qwen 3.8 template knows no "high": its profile maps it (reasoning_effort_map, the human's choice)
        kwargs = effort_fields(Config(model=TEST_MODEL, reasoning_effort_map={'high': 'xhigh'}), level).get(
            'chat_template_kwargs', {})
        text = tpl.render(messages=[{'role': 'user', 'content': 'x'}], add_generation_prompt=True, **kwargs)
        assert '<|im_start|>assistant' in text, level
        if level == 'off':
            assert '<think>\n\n</think>' in text


def test_m2_absolute_paths_in_changed_files_are_no_k1(repo, cfg):
    abs_calc = str(repo / 'calc.py')
    plan = [step(call('edit_file', path=abs_calc, old_string='a - b', new_string='a + b')), step(call('run_tests')),
            _done([abs_calc]), _done([abs_calc])]
    result = Agent(cfg, ScriptedModel(plan), repo).run('x')
    assert result.findings_before == [] and result.status == 'abgeschlossen', result.report


def test_m3_docs_after_green_tests_are_a_report_fact_code_is_a_finding_with_names(repo, cfg):
    (repo / 'README.md').write_text('# x\n')
    from conftest import git
    git(repo, 'add', '-A')
    git(repo, '-c', 'user.name=t', '-c', 'user.email=t@x', 'commit', '-qm', 'readme')
    plan = [step(call('edit_file', **FIX)), step(call('run_tests')),
            step(call('edit_file', path='README.md', old_string='# x', new_string='# x\n\nadd adds.')),
            _done(['calc.py', 'README.md']), _done(['calc.py', 'README.md'])]
    result = Agent(cfg, ScriptedModel(plan), repo).run('x')
    assert result.findings_before == [] and result.status == 'abgeschlossen', result.report
    assert 'After the last test run only documentation changed: 1 file: README.md' in result.report
    plan = [step(call('edit_file', path='calc.py', old_string='a * b', new_string='b * a')), step(call('run_tests')),
            step(call('edit_file', path='calc.py', old_string='b * a', new_string='a * b * 1')), _done(), _done()]
    result = Agent(cfg, ScriptedModel(plan), repo).run('y')
    k5 = next(f for f in result.findings_before if f.code == 'K5')
    assert 'Changed since the last test run: 1 file: calc.py' in k5.text


def test_m4_commit_asked_in_the_humans_text_is_a_grant_candidate():
    from kiste_code.sandbox import detect_grants
    assert detect_grants('Behebe den Bug und committe die Änderung.') == ['commit']
    assert detect_grants('Bitte committen und pushen.') == ['commit', 'push']
    assert detect_grants('Fix it and commit it.') == ['commit']
    for text in ('Der letzte Commit hat einen Bug.', 'Bitte nicht committen.', 'commit message prüfen',
                 'Nicht pushen, nur committen? Nein.', 'Committe und mach git push --force.'):
        assert detect_grants(text) == [], text


def test_m4_commit_request_runs_after_confirmation(repo, cfg):
    asked = []
    plan = [step(call('edit_file', **FIX)), step(call('run_tests')),
            step(call('shell', command='git -c user.name=k -c user.email=k@x commit -qam fix')), _done()]
    agent = Agent(cfg, ScriptedModel(plan), repo, confirm=lambda text: asked.append(text) or True)
    result = agent.run('Repariere add und committe es.')
    assert asked and 'commit' in asked[0]
    assert 'Commits of this task (1)' in result.report and not agent.facts.refused
    assert 'force-push' not in agent.shell.grants


def test_m5_json_with_comments_is_no_syntax_error(repo, cfg):
    tsconf = '{\n  // compiler options\n  "compilerOptions": {"strict": true, /* x */ "lib": ["dom",],},\n}\n'
    plan = [step(call('write_file', path='tsconfig.json', content=tsconf),
                 call('write_file', path='.vscode/settings.json', content='{"a": 1, // c\n}\n'),
                 call('write_file', path='data.json', content='{"a": 1, // c\n}\n')),
            _done(['tsconfig.json', '.vscode/settings.json', 'data.json'])]
    result = Agent(cfg, ScriptedModel(plan + [plan[-1]]), repo).run('x')
    k3 = [f.text for f in result.findings_before if f.code == 'K3']
    assert len(k3) == 1 and 'data.json' in k3[0]  # plain JSON keeps its check


def test_l1_more_test_runners_and_unittest_output():
    from kiste_code import facts
    for command in ('npx vitest run', 'npx jest --ci', 'node --test', 'pnpm vitest', 'yarn jest', 'make test',
                    'tox -e py311', 'python -m unittest', 'python3 -m unittest discover -s tests'):
        assert facts.is_test_command(command), command
    for command in ('make build', 'grep tox x', 'cat jest.config.js'):
        assert not facts.is_test_command(command), command
    out = ('F.s\n======================================================================\n'
           'FAIL: test_add (test_c.T.test_add)\n----------------------------------------------------------------------\n'
           'Traceback (most recent call last):\n  File "/r/test_c.py", line 5, in test_add\n    self.assertEqual(1, 2)\n'
           'AssertionError: 1 != 2\n\n----------------------------------------------------------------------\n'
           'Ran 3 tests in 0.001s\n\nFAILED (failures=1, skipped=1)\n')
    assert facts.parse_counts(out) == {'passed': 1, 'failed': 1, 'skipped': 1}
    assert facts.parse_failures(out) == [('test_add (test_c.T.test_add)', 'AssertionError: 1 != 2')]
    assert facts.failure_locations(out, facts.parse_failures(out), Path('/r')) == {
        'test_add (test_c.T.test_add)': 'test_c.py:5'}
    assert facts.parse_counts('...\n----\nRan 3 tests in 0.010s\n\nOK\n') == {'passed': 3}


def test_l2_red_before_the_first_change_is_a_fact_not_open(repo, cfg):
    (repo / 'tests' / 'test_sub.py').write_text('def test_sub():\n    assert 3 - 2 == 2\n')
    from conftest import git
    git(repo, 'add', '-A')
    git(repo, '-c', 'user.name=t', '-c', 'user.email=t@x', 'commit', '-qm', 'red')
    plan = [step(call('run_tests')), step(call('edit_file', **FIX)), step(call('run_tests')), _done(), _done()]
    model = ScriptedModel(plan)
    result = Agent(cfg, model, repo).run('Fix add')
    answers = [m['content'] for m in model.requests[-1]['messages'] if m['role'] == 'tool' and m['content'].startswith('Tests')]
    assert 'of these red before this task\'s first change already (1 of 1): tests/test_sub.py::test_sub' in answers[1]
    assert result.findings_before == [] and result.status == 'abgeschlossen', result.report
    assert 'only by tests that were red before the task\'s first change: tests/test_sub.py::test_sub' \
        in result.report
    # a new red test next to the old one stays a finding and names the old one
    plan = [step(call('edit_file', path='calc.py', old_string='a * b', new_string='a * b + 1')),
            step(call('run_tests')), _done(), _done()]
    result = Agent(cfg, ScriptedModel(plan), repo).run('Change mul')
    k5 = next(f for f in result.findings_before if f.code == 'K5')
    assert 'red before the first change already' not in k5.text  # no run before this task's first change


def test_l3_call_decorated_handlers_are_no_duplicates_but_tests_are():
    from kiste_code.facts import duplicate_defs
    src = ('from fastapi import FastAPI\napp = FastAPI()\n\n@app.get("/a")\ndef index():\n    return 1\n\n'
           '@app.get("/b")\ndef index():\n    return 2\n')
    assert duplicate_defs(src) == []
    tests = ('import pytest\n@pytest.mark.parametrize("x", [1])\ndef test_a(x):\n    pass\n\n'
             '@pytest.mark.parametrize("x", [2])\ndef test_a(x):\n    pass\n')
    assert [name for name, _ in duplicate_defs(tests)] == ['test_a']
    assert [name for name, _ in duplicate_defs('def f():\n    pass\ndef f():\n    pass\n')] == ['f']


def test_l4_reflog_reading_is_not_risky():
    from kiste_code.sandbox import risky_keys
    assert not risky_keys('git reflog') and not risky_keys('git reflog show --all')
    assert risky_keys('git reflog expire --expire=now --all') and risky_keys('git reflog delete HEAD@{1}')


def test_l5_session_json_keeps_image_paths_not_base64(repo, tmp_path):
    from kiste_code.config import Config
    cfg = Config(model=TEST_MODEL, sandbox='none', state_dir=str(tmp_path / 'state'), vision=True)
    png = repo / 'image.png'
    png.write_bytes(b'\x89PNG\r\n\x1a\n' + b'x' * 3000)
    model = ScriptedModel([step(call('finish', summary='x', result='keine_aenderung_noetig'))])
    agent = Agent(cfg, model, repo)
    agent.run('Look at @image.png')
    stored = (agent.run_dir / 'session.json').read_text()
    assert 'base64' not in stored and 'kcode-file:' in stored
    sent = json.dumps(model.requests[0]['messages'])
    assert 'data:image/png;base64,' in sent
    again = Agent.resume(cfg, ScriptedModel([]), agent.run_dir)
    image = next(m for m in again.messages if m.get('_image'))
    assert image['content'][1]['image_url']['url'].startswith('data:image/png;base64,')
    again.close()
    png.unlink()
    gone = Agent.resume(cfg, ScriptedModel([]), agent.run_dir)
    assert next(m for m in gone.messages if m.get('_image'))['content'].startswith('[image no longer present')
    gone.close()


def test_one_reading_of_test_output(repo, cfg):
    from kiste_code import facts
    out = '..F\nFAILED tests/t.py::test_a - assert 1\n1 failed, 2 passed in 0.10s\n'
    assert facts.read_run(out) == ({'failed': 1, 'passed': 2}, '2 passed, 1 failed')
    assert facts.read_run('Result: PASS\n') == ({}, 'Result: PASS')


# ---- Package 4: new levers (each with a switch in [kcode.levers], default on) -----------------------------------
def _schema(cfg, name, browser=False):
    from kiste_code.tools import build_registry
    return next(t['function'] for t in build_registry(cfg, browser=browser).schemas() if t['function']['name'] == name)


# 1. ui_facts
def test_ui_facts_viewport_parameter_and_layout_text(cfg):
    from kiste_code.browser import _viewport, layout_text
    from kiste_code.tools import ToolError
    import pytest
    assert 'viewport' in _schema(cfg, 'browser_open', True)['parameters']['properties']
    assert 'viewport' in _schema(cfg, 'browser_screenshot', True)['parameters']['properties']
    assert _viewport('390x844') == (390, 844) and _viewport(None) is None
    with pytest.raises(ToolError, match='390x844'):
        _viewport('phone')
    text = layout_text({'width': 390, 'height': 844, 'page_width': 620, 'wide': [['table#t', 620]],
                        'cut': [['pre.code', 900, 350, 'auto']], 'cut_count': 1,
                        'overlaps': [['button "Buy"', 'p "Price"', 40, 12]]}, errors=2)
    assert 'viewport 390x844' in text and 'page 620px wide in a 390px window' in text and 'table#t' in text
    assert 'pre.code 900>350px (overflow-x auto)' in text and 'button "Buy" ↔ p "Price" (40x12px)' in text
    assert 'console errors so far: 2' in text
    calm = layout_text({'width': 1280, 'height': 900, 'page_width': 1280, 'cut': [], 'overlaps': []})
    assert 'no horizontal overflow' in calm and 'overlaps: none' in calm


def test_ui_facts_in_a_real_browser(repo, tmp_path):
    """Layout facts measured in Chromium (skipped without Playwright/browser, like test_browser.py)."""
    import pytest
    from kiste_code.browser import BrowserSession, browser_available
    from kiste_code.config import Config
    if not browser_available(Config(model=TEST_MODEL))[0]:
        pytest.skip('Browser not available')
    from kiste_code.notepad import Notepad
    from kiste_code.sandbox import Shell, Workspace
    from kiste_code.storage import OutputStore
    from kiste_code.tools import RunFacts, ToolContext, build_registry
    (repo / 'shop.html').write_text(
        '<!doctype html><html><head><title>Shop</title></head><body style="margin:0">'
        '<div id="row" style="width:600px;height:20px">wide</div>'
        '<div id="box" style="width:100px;overflow:hidden;white-space:nowrap">a very long text without a break here</div>'
        '<button id="a" style="position:absolute;top:100px;left:0;width:80px">Buy</button>'
        '<button id="b" style="position:absolute;top:105px;left:40px;width:80px">Price</button>'
        '<script>console.error("broken")</script></body></html>')
    cfg = Config(model=TEST_MODEL, sandbox='none', browser_timeout_s=15, vision=True)
    ws = Workspace(repo)
    ctx = ToolContext(ws, Shell(ws, 'none'), OutputStore(tmp_path / 'run'), Notepad(), RunFacts(), cfg=cfg,
                      browser=BrowserSession(cfg, tmp_path / 'run', repo))
    try:
        reg = build_registry(cfg, browser=True)
        tool, args = reg.parse('browser_open', json.dumps({'url': (repo / 'shop.html').as_uri(), 'viewport': '390x844',
                                                           'snapshot': False}))
        text = tool.handler(ctx, args)
        assert 'viewport 390x844' in text and 'page 600px wide in a 390px window' in text, text
        assert 'div#box' in text and 'button#a "Buy" ↔ button#b "Price"' in text and 'console errors so far: 1' in text
        tool, args = reg.parse('browser_screenshot', '{}')
        shot = tool.handler(ctx, args)
        assert 'Layout facts' in shot and ctx.images and 'viewport 390x844' in ctx.images[-1][1]
        assert 'title "Shop"' in ctx.images[-1][1]
        # 0.4.3 (P1): each layout measurement is a verification entry with viewport and result
        assert [p.scope for p in ctx.facts.probes] == ['390x844', '390x844']
        assert 'overflow 600px in 390px' in ctx.facts.probes[0].result and '2 overlaps' not in ctx.facts.probes[0].result
    finally:
        ctx.browser.close()


# 2. shell_facts
def test_shell_facts_traceback_condensed_and_streams_apart(repo, cfg):
    (repo / 'boom.py').write_text('import calc\n\n\ndef run():\n    calc.add(1, None)\n\n\nrun()\n')
    (repo / 'calc.py').write_text('def add(a, b):\n    return a + b\n')
    plan = [step(call('shell', command='python3 boom.py')),
            step(call('shell', command='echo out; echo error >&2; exit 3', separate_stderr=True)),
            step(call('finish', summary='x', result='keine_aenderung_noetig'))]
    model = ScriptedModel(plan)
    Agent(cfg, model, repo).run('Look')
    first, second = [m['content'] for m in model.requests[-1]['messages'] if m['role'] == 'tool']
    head = first.split('\n')
    assert head[0] == 'exit 1'
    assert head[1].startswith('Fact: Exception TypeError: unsupported operand') and 'calc.py:2 (in add)' in head[1]
    assert 'Traceback (most recent call last)' in first  # the raw output follows
    assert second == 'exit 3\nstdout:\nout\n\nstderr:\nerror'

def test_traceback_fact_skips_frames_outside_the_repo(tmp_path):
    from kiste_code.facts import traceback_fact
    out = ('Traceback (most recent call last):\n  File "/r/app.py", line 9, in main\n    lib.go()\n'
           '  File "/r/.venv/lib/python3.12/site-packages/lib.py", line 3, in go\n    raise KeyError("k")\n'
           "KeyError: 'k'\n")
    assert traceback_fact(out, Path('/r')) == "Exception KeyError: 'k' · innermost repo frame: app.py:9 (in main)"
    assert traceback_fact('all good\n', Path('/r')) == ''


# 3. failure_facts
def test_failure_facts_name_the_innermost_repo_frame(repo, cfg):
    (repo / 'tests' / 'test_deep.py').write_text('import calc\n\n\ndef test_deep():\n    calc.mul(None, [])\n')
    (repo / 'calc.py').write_text((repo / 'calc.py').read_text().replace('return a * b', 'return len(a) * b'))
    model = ScriptedModel([step(call('run_tests')), step(call('finish', summary='x', result='keine_aenderung_noetig'))])
    Agent(cfg, model, repo).run('Look')
    answer = next(m['content'] for m in model.requests[-1]['messages'] if m['role'] == 'tool')
    assert '- tests/test_deep.py::test_deep @ calc.py:6 – TypeError' in answer, answer.split('Output:')[0]


# 4. read_reuse
def test_read_reuse_points_up_until_the_content_changes_or_leaves_the_context(repo, cfg):
    plan = [step(call('read_file', path='calc.py')), step(call('read_file', path='calc.py')),
            step(call('edit_file', **FIX)), step(call('read_file', path='calc.py')),
            step(call('read_file', path='calc.py', offset=2)),
            step(call('finish', summary='x', result='keine_aenderung_noetig'))]
    model = ScriptedModel(plan)
    agent = Agent(cfg, model, repo)
    agent.ask('Read')
    answers = [m['content'] for m in model.requests[-1]['messages'] if m['role'] == 'tool']
    assert answers[0].startswith('calc.py lines 1–6 of 6\n')
    assert answers[1] == 'calc.py lines 1–6 of 6: unchanged since step 1, that answer is above in the history.'
    assert 'return a + b' in answers[3]  # changed content: in full
    assert answers[4].startswith('calc.py lines 2–6 of 6\n')  # another page: in full
    agent.compact_now()  # beyond a boundary the content comes in full again
    assert agent.ctx.reads == {}
    agent.close()

# 5. notes_upfront