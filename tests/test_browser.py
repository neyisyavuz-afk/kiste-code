"""Browser tools against a local http.server page (skipped cleanly without Playwright/Chromium)."""
import json
import re
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

import pytest

from kch.browser import BrowserSession, browser_available, find_browser
from kch.config import Config
from kch.notepad import Notepad
from kch.sandbox import Shell, Workspace
from kch.storage import OutputStore
from kch.tools import RunFacts, ToolContext, ToolError, build_registry

from conftest import PYTEST

AVAILABLE, WHY = browser_available(Config())
pytestmark = pytest.mark.skipif(not AVAILABLE, reason=f'Browser nicht verfügbar: {WHY}')

PAGE = '''<!doctype html><html><head><meta charset="utf-8"><title>Testshop</title></head><body>
<h1>Bestellung</h1>
<label for="name">Name</label><input id="name">
<label for="size">Größe</label><select id="size"><option value="s">Klein</option><option value="l">Groß</option></select>
<button id="go" onclick="document.getElementById('out').textContent = 'Danke ' + document.getElementById('name').value + ' (' + document.getElementById('size').value + ')'">Absenden</button>
<p id="out"></p>
<button onclick="console.error('kaputt: Warenkorb leer')">Fehler</button>
<button onclick="setTimeout(() => {const p = document.createElement('p'); p.textContent = 'spät da'; document.body.append(p)}, 300)">Später</button>
<script>fetch('/fehlt.json').catch(() => {});</script>
</body></html>'''


def _ref(snapshot: str, role: str, name: str) -> str:
    m = re.search(rf'{role} "{re.escape(name)}"[^\n]*\[ref=(\w+)\]', snapshot)
    assert m, f'{role} {name!r} nicht im Snapshot:\n{snapshot}'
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
    assert find_browser(Config(browser_executable='/nicht/da'))[0] is None
    assert browser_available(Config(browser='off')) == (False, 'browser = off')


def test_open_snapshot_type_select_click(ctx, site):
    out = run(ctx, 'browser_open', url=site + '/index.html')
    assert 'HTTP 200' in out and 'Testshop' in out and 'heading "Bestellung"' in out
    assert '404' in out and 'fehlt.json' in out  # failed request reported right away
    name = _ref(out, 'textbox', 'Name')
    out = run(ctx, 'browser_type', ref=name, text='Ada')
    size = _ref(out, 'combobox', 'Größe')
    out = run(ctx, 'browser_select', ref=size, values=['Groß'])
    assert 'Ausgewählt' in out and ': l.' in out
    out = run(ctx, 'browser_click', ref=_ref(out, 'button', 'Absenden'))
    assert 'Danke Ada (l)' in out
    assert '"Danke Ada (l)"' in run(ctx, 'browser_eval', expression="document.getElementById('out').textContent")
    value = run(ctx, 'browser_eval', expression='el => el.value', ref=name)
    assert '"Ada"' in value


def test_console_errors_wait_and_stale_ref(ctx, site):
    out = run(ctx, 'browser_open', url=site + '/index.html')
    out = run(ctx, 'browser_click', ref=_ref(out, 'button', 'Fehler'))
    assert 'kaputt: Warenkorb leer' in out
    console = run(ctx, 'browser_console', kinds=['error'])
    assert 'kaputt' in console
    out = run(ctx, 'browser_click', ref=_ref(out, 'button', 'Später'), snapshot=False)
    assert 'Snapshot' not in out
    out = run(ctx, 'browser_wait', text='spät da')
    assert 'Text \'spät da\' sichtbar' in out
    with pytest.raises(ToolError) as err:
        run(ctx, 'browser_click', ref='e999')
    assert 'browser_snapshot neu lesen' in str(err.value)
    with pytest.raises(ToolError):
        run(ctx, 'browser_wait')


def test_screenshot_file_and_vision_flag(ctx, site):
    run(ctx, 'browser_open', url=site + '/index.html', snapshot=False)
    out = run(ctx, 'browser_screenshot')
    path = out.split('gespeichert: ')[1].split(' (')[0]
    assert path.endswith('S1.png') and open(path, 'rb').read(4) == b'\x89PNG'
    assert 'vision=false' in out and ctx.images == []
    ctx.cfg.vision = True
    run(ctx, 'browser_screenshot', full_page=True)
    assert ctx.images and ctx.images[0][0].endswith('S2.png')


def test_url_policy(ctx, site, repo):
    with pytest.raises(ToolError) as err:
        run(ctx, 'browser_open', url='file:///etc/passwd')
    assert 'nur unter' in str(err.value)
    (repo / 'page.html').write_text('<h1>Lokal</h1>')
    assert 'heading "Lokal"' in run(ctx, 'browser_open', url=f'file://{repo}/page.html')
    ctx.cfg.sandbox_network = False
    with pytest.raises(ToolError) as err:
        run(ctx, 'browser_open', url='https://example.com/')
    assert 'Netzwerk ist abgeschaltet' in str(err.value)
    assert 'Bestellung' in run(ctx, 'browser_open', url=site + '/index.html')
    assert 'Bestellung' in run(ctx, 'browser_open', url='reload')
    assert 'Bestellung' in run(ctx, 'browser_open', url=site.removeprefix('http://') + '/index.html')  # as typed


def test_large_snapshot_is_stored_with_pointer(ctx, site, tmp_path):
    big = tmp_path / 'www' / 'big.html'
    big.write_text('<ul>' + ''.join(f'<li><a href="/p{i}">Eintrag Nummer {i}</a></li>' for i in range(600)) + '</ul>')
    out = run(ctx, 'browser_open', url=site + '/big.html')
    assert "read_output(id='T1'" in out and len(out) <= ctx.inline_chars
    assert 'Eintrag Nummer 599' in ctx.store.get('T1')


def test_session_closes(ctx, site):
    run(ctx, 'browser_open', url=site + '/index.html', snapshot=False)
    assert ctx.browser.running
    ctx.browser.close()
    assert not ctx.browser.running
    assert 'Bestellung' in run(ctx, 'browser_open', url=site + '/index.html')  # restarts lazily


def test_agent_run_uses_and_closes_browser(repo, tmp_path, site):
    from kch.agent import Agent
    from kch.model import ScriptedModel
    from conftest import call, step
    cfg = Config(sandbox='none', state_dir=str(tmp_path / 'state'), test_command=PYTEST + ' -q')

    def script(messages, tools, i):
        if i == 0:
            assert 'browser_open' in [t['function']['name'] for t in tools]
            return step(call('browser_open', url=site + '/index.html'))
        return step(call('finish', summary='UI geprüft', result='keine_aenderung_noetig'))
    model = ScriptedModel(script)
    agent = Agent(cfg, model, repo)
    result = agent.run('Prüfe die Seite')
    assert result.status == 'abgeschlossen'
    tool_msgs = [m['content'] for m in model.requests[1]['messages'] if m['role'] == 'tool']
    assert 'heading "Bestellung"' in tool_msgs[0]
    assert not agent.ctx.browser.running
