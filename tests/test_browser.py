"""Browser tools against a local http.server page (skipped cleanly without Playwright/Chromium)."""
import json
import re
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

import pytest

from kiste_code.browser import BrowserSession, browser_available, find_browser
from kiste_code.config import Config
from kiste_code.notepad import Notepad
from kiste_code.sandbox import Shell, Workspace
from kiste_code.storage import OutputStore
from kiste_code.tools import RunFacts, ToolContext, ToolError, build_registry

from conftest import PYTEST

AVAILABLE, WHY = browser_available(Config())
pytestmark = pytest.mark.skipif(not AVAILABLE, reason=f'Browser not available: {WHY}')

PAGE = '''<!doctype html><html><head><meta charset="utf-8"><title>Test shop</title></head><body>
<h1>Order</h1>
<label for="name">Name</label><input id="name">
<label for="size">Size</label><select id="size"><option value="s">Small</option><option value="l">Large</option></select>
<button id="go" onclick="document.getElementById('out').textContent = 'Thanks ' + document.getElementById('name').value + ' (' + document.getElementById('size').value + ')'">Submit</button>
<p id="out"></p>
<button onclick="console.error('broken: cart empty')">Error</button>
<button onclick="setTimeout(() => {const p = document.createElement('p'); p.textContent = 'late there'; document.body.append(p)}, 300)">Later</button>
<script>fetch('/missing.json').catch(() => {});</script>
</body></html>'''


def _ref(snapshot: str, role: str, name: str) -> str:
    m = re.search(rf'{role} "{re.escape(name)}"[^\n]*\[ref=(\w+)\]', snapshot)
    assert m, f'{role} {name!r} not in the snapshot:\n{snapshot}'
    return m.group(1)


@pytest.fixture
def site(tmp_path):
    root = tmp_path / 'www'
    root.mkdir()
    (root / 'index.html').write_text(PAGE, encoding='utf-8')
    class Quiet(SimpleHTTPRequestHandler):
        def log_message(self, *a):
            pass
    handler = partial(Quiet, directory=str(root))
    httpd = ThreadingHTTPServer(('127.0.0.1', 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f'http://127.0.0.1:{httpd.server_port}'
    httpd.shutdown()


@pytest.fixture
def ctx(repo, tmp_path):
    cfg = Config(sandbox='none', browser_timeout_s=15)
    ws = Workspace(repo)
    c = ToolContext(ws, Shell(ws, 'none'), OutputStore(tmp_path / 'run'), Notepad(), RunFacts(), inline_chars=12000,
                    cfg=cfg, browser=BrowserSession(cfg, tmp_path / 'run', repo))
    yield c
    c.browser.close()


def run(ctx, name, **args):
    tool, clean = build_registry(ctx.cfg, browser=True).parse(name, json.dumps(args))
    return tool.handler(ctx, clean)


def test_find_browser_never_downloads():
    path, how = find_browser(Config())
    assert path and how
    assert find_browser(Config(browser_executable='/not/here'))[0] is None
    assert browser_available(Config(browser='off')) == (False, 'browser = off')


def test_open_snapshot_type_select_click(ctx, site):
    out = run(ctx, 'browser_open', url=site + '/index.html')
    assert 'HTTP 200' in out and 'Test shop' in out and 'heading "Order"' in out
    assert '404' in out and 'missing.json' in out  # failed request reported right away
    name = _ref(out, 'textbox', 'Name')
    out = run(ctx, 'browser_type', ref=name, text='Ada')
    size = _ref(out, 'combobox', 'Size')
    out = run(ctx, 'browser_select', ref=size, values=['Large'])
    assert 'Selected' in out and ': l.' in out
    out = run(ctx, 'browser_click', ref=_ref(out, 'button', 'Submit'))
    assert 'Thanks Ada (l)' in out
    assert '"Thanks Ada (l)"' in run(ctx, 'browser_eval', expression="document.getElementById('out').textContent")
    value = run(ctx, 'browser_eval', expression='el => el.value', ref=name)
    assert '"Ada"' in value


def test_console_errors_wait_and_stale_ref(ctx, site):
    out = run(ctx, 'browser_open', url=site + '/index.html')
    out = run(ctx, 'browser_click', ref=_ref(out, 'button', 'Error'))
    assert 'broken: cart empty' in out
    console = run(ctx, 'browser_console', kinds=['error'])
    assert 'broken' in console
    out = run(ctx, 'browser_click', ref=_ref(out, 'button', 'Later'), snapshot=False)
    assert 'Snapshot' not in out
    out = run(ctx, 'browser_wait', text='late there')
    assert "text 'late there' visible" in out
    with pytest.raises(ToolError) as err:
        run(ctx, 'browser_click', ref='e999')
    assert 'read browser_snapshot again' in str(err.value)
    with pytest.raises(ToolError):
        run(ctx, 'browser_wait')


def test_screenshot_file_and_vision_flag(ctx, site):
    run(ctx, 'browser_open', url=site + '/index.html', snapshot=False)
    out = run(ctx, 'browser_screenshot')
    path = out.split('saved: ')[1].split(' (')[0]
    assert path.endswith('S1.png') and open(path, 'rb').read(4) == b'\x89PNG'
    assert 'vision=false' in out and ctx.images == []
    ctx.cfg.vision = True
    run(ctx, 'browser_screenshot', full_page=True)
    assert ctx.images and ctx.images[0][0].endswith('S2.png')


def test_url_policy(ctx, site, repo):
    with pytest.raises(ToolError) as err:
        run(ctx, 'browser_open', url='file:///etc/passwd')
    assert 'only below' in str(err.value)
    (repo / 'page.html').write_text('<h1>Local</h1>')
    assert 'heading "Local"' in run(ctx, 'browser_open', url=f'file://{repo}/page.html')
    ctx.cfg.sandbox_network = False
    with pytest.raises(ToolError) as err:
        run(ctx, 'browser_open', url='https://example.com/')
    assert 'network is off' in str(err.value)
    assert 'Order' in run(ctx, 'browser_open', url=site + '/index.html')
    assert 'Order' in run(ctx, 'browser_open', url='reload')
    assert 'Order' in run(ctx, 'browser_open', url=site.removeprefix('http://') + '/index.html')  # as typed


def test_large_snapshot_is_stored_with_pointer(ctx, site, tmp_path):
    big = tmp_path / 'www' / 'big.html'
    big.write_text('<ul>' + ''.join(f'<li><a href="/p{i}">Entry number {i}</a></li>' for i in range(600)) + '</ul>')
    out = run(ctx, 'browser_open', url=site + '/big.html')
    assert "read_output(id='T1'" in out and len(out) <= ctx.inline_chars
    assert 'Entry number 599' in ctx.store.get('T1')


def test_session_closes(ctx, site):
    run(ctx, 'browser_open', url=site + '/index.html', snapshot=False)
    assert ctx.browser.running
    ctx.browser.close()
    assert not ctx.browser.running
    assert 'Order' in run(ctx, 'browser_open', url=site + '/index.html')  # restarts lazily


def test_agent_run_uses_and_closes_browser(repo, tmp_path, site):
    from kiste_code.agent import Agent
    from kiste_code.model import ScriptedModel
    from conftest import call, step
    cfg = Config(sandbox='none', state_dir=str(tmp_path / 'state'), test_command=PYTEST + ' -q')

    def script(messages, tools, i):
        if i == 0:
            assert 'browser_open' in [t['function']['name'] for t in tools]
            return step(call('browser_open', url=site + '/index.html'))
        return step(call('finish', summary='UI checked', result='no_change_needed'))
    model = ScriptedModel(script)
    agent = Agent(cfg, model, repo)
    result = agent.run('Check the page')
    assert result.status == 'completed'
    tool_msgs = [m['content'] for m in model.requests[1]['messages'] if m['role'] == 'tool']
    assert 'heading "Order"' in tool_msgs[0]
    assert not agent.ctx.browser.running


# ---- as small models use it: other notations, reasons that name the valid call -----------------------------------
SHOP = '''<!doctype html><html><head><meta charset="utf-8"><title>Shop</title></head><body>
<label for="n">Name</label><input id="n"><p id="o"></p>
<button id="go" onclick="document.getElementById('o').textContent = 'Hello ' + document.getElementById('n').value">Send</button>
<a href="two.html" target="_blank">New window</a> <a href="data.zip" download>Zip</a>
<button disabled>Locked</button><select aria-label="Size"><option value="s">Small</option><option value="l">Large</option></select>
<input type="checkbox" aria-label="Agree">
<div style="position:relative;width:200px;height:40px"><button>Covered</button><div style="position:absolute;inset:0"></div></div>
</body></html>'''


@pytest.fixture
def shop(ctx, site, tmp_path):
    (tmp_path / 'www' / 'shop.html').write_text(SHOP, encoding='utf-8')
    (tmp_path / 'www' / 'two.html').write_text('<title>Two</title><h1>Second page</h1>', encoding='utf-8')
    (tmp_path / 'www' / 'data.zip').write_bytes(b'PK')
    ctx.browser.cfg.browser_timeout_s = 2
    ctx.cfg.browser_timeout_s = 2
    return run(ctx, 'browser_open', url=site + '/shop.html')


def _refusal(ctx, name, **args):
    with pytest.raises(ToolError) as err:
        run(ctx, name, **args)
    return str(err.value)


def test_an_element_in_every_notation_of_its_ref(ctx, shop):
    ref = _ref(shop, 'button', 'Send')
    line = next(line.strip() for line in shop.split('\n') if f'[ref={ref}]' in line)
    run(ctx, 'browser_type', ref=_ref(shop, 'textbox', 'Name'), text='Jörg', snapshot=False)
    for way in ({'ref': f'[ref={ref}]'}, {'ref': f'ref={ref}'}, {'ref': line}, {'ref': '#go'}, {'selector': '#go'}):
        assert 'Hello Jörg' in run(ctx, 'browser_click', **way)
    for unclear in ('button', '.none', 'a[href]', 'Send'):  # nothing, or several elements
        assert 'browser_snapshot' in _refusal(ctx, 'browser_click', ref=unclear)


def test_a_new_tab_is_followed_and_back_closes_it(ctx, shop):
    out = run(ctx, 'browser_click', ref=_ref(shop, 'link', 'New window'))
    assert 'a new tab was opened' in out and 'heading "Second page"' in out
    assert 'button "Send"' in run(ctx, 'browser_open', url='back')
    assert 'data.zip' in run(ctx, 'browser_click', ref='a[download]', snapshot=False)


def test_a_failed_action_names_the_reason_and_the_allowed_call(ctx, shop):
    assert 'not enabled' in _refusal(ctx, 'browser_click', ref=_ref(shop, 'button', 'Locked'))
    assert 'intercepts pointer events' in _refusal(ctx, 'browser_click', ref=_ref(shop, 'button', 'Covered'))
    size = _ref(shop, 'combobox', 'Size')
    allowed = _refusal(ctx, 'browser_select', ref=size, values=['XL'])
    assert "'Large (value l)'" in allowed
    for value in ('l', 'Large'):
        assert 'Selected' in run(ctx, 'browser_select', ref=size, values=value, snapshot=False)
    agree = _ref(shop, 'checkbox', 'Agree')
    assert 'browser_click' in _refusal(ctx, 'browser_type', ref=agree, text='true')
    assert '[checked]' in run(ctx, 'browser_click', ref=agree)


def test_keys_and_statements_as_models_write_them(ctx, shop):
    for key in ('enter', 'Return', 'esc', 'Ctrl+A', 'ctrl + a', 'arrow down', 'x'):
        assert 'Pressed key' in run(ctx, 'browser_press', key=key, snapshot=False)
    assert 'Allowed: Enter' in _refusal(ctx, 'browser_press', key='Submit')
    for expression in ('document.title', 'return document.title', 'const t = document.title; return t', '() => document.title',
                       'await Promise.resolve(document.title)'):
        assert '"Shop"' in run(ctx, 'browser_eval', expression=expression)
    text = _refusal(ctx, 'browser_eval', expression='Promise.resolve().then(() => { window.runs = (window.runs || 0) + 1; '
                                                    'return JSON.parse("<html>"); })')
    assert 'not valid JSON' in text and '1' in run(ctx, 'browser_eval', expression='window.runs').split('\n')[1]  # not run again


def test_addresses_in_other_notations_and_a_server_that_is_not_there(ctx, site, shop, repo):
    assert 'Second page' in run(ctx, 'browser_open', url='/two.html')  # of the site that is open
    (repo / 'web').mkdir()
    (repo / 'web' / 'page.html').write_text('<h1>Local</h1>')
    assert 'heading "Local"' in run(ctx, 'browser_open', url='web/page.html')
    with ThreadingHTTPServer(('127.0.0.1', 0), SimpleHTTPRequestHandler) as free:
        port = free.server_port
    text = _refusal(ctx, 'browser_open', url=f'http://localhost:{port}/')
    assert 'proc_start(command="...", wait_for="port:%d")' % port in text
    assert 'Second page' in run(ctx, 'browser_open', url=site + '/two.html')  # the failed page does not disturb the next one


def test_a_tool_before_the_first_page_says_how_to_open_one(ctx, site):
    for name, args in (('browser_click', {'ref': 'e5'}), ('browser_snapshot', {})):
        assert 'browser_open(url=' in _refusal(ctx, name, **args)


def test_a_missing_favicon_is_no_error_of_the_page(ctx, shop):
    ctx.browser._add('error', 'Failed to load resource: 404', 'http://localhost:1/favicon.ico')
    ctx.browser._add('http', '404 GET http://localhost:1/favicon.ico')
    assert 'favicon' not in run(ctx, 'browser_console')
