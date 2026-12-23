"""Background processes, web_fetch / web_search, redaction."""
import gzip
import json
import os
import re
import sys
import threading
import time
import zlib
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from kiste_code.config import Config
from kiste_code.notepad import Notepad
from kiste_code.procs import ProcessManager
from kiste_code.redact import redact
from kiste_code.sandbox import Shell, Workspace
from kiste_code.storage import OutputStore
from kiste_code.tools import RunFacts, ToolContext, ToolError, build_registry
from kiste_code.web import _decode, html_to_markdown, search_available


@pytest.fixture
def ctx(repo, tmp_path):
    ws = Workspace(repo)
    shell = Shell(ws, 'none')
    return ToolContext(ws, shell, OutputStore(tmp_path / 'run'), Notepad(), RunFacts(), inline_chars=4000,
                       cfg=Config(sandbox='none'), procs=ProcessManager(shell, tmp_path / 'run'))


def run(ctx, name, search=False, **args):
    tool, clean = build_registry(ctx.cfg, search=search).parse(name, json.dumps(args))
    return tool.handler(ctx, clean)


class Site:
    PAGES = {
        '/doc': ('text/html; charset=utf-8', '<html><head><title>Docs</title><script>var x=1</script></head><body>'
                 '<nav><a href="/">Home</a> Menu</nav><main><h1>API</h1><p>The function <code>add</code> adds '
                 '<b>two</b> numbers. See <a href="/more">more</a>.</p><ul><li>one</li><li>two</li></ul>'
                 '<pre class="language-python">print(1)\n  print(2)</pre>'
                 '<table><tr><th>A</th><th>B</th></tr><tr><td>1</td><td>2</td></tr></table>'
                 '<form><p>unclosed<input name="q"></form><p>After the form</p>'
                 '<div hidden>hidden</div><p>KEY: OPENAI_API_KEY=sk-abc...1234</p></main>'
                 '<footer>Imprint</footer></body></html>'),
        '/api': ('application/json', '{"ok": true, "items": [1, 2]}'),
        '/long': ('text/plain', '\n'.join(f'Line {i} ' + 'x' * 60 for i in range(400))),
        '/search': ('application/json', json.dumps({'results': [{'title': 'Result A', 'url': 'http://a.example/', 'content': 'Text A'}]})),
    }

    def __init__(self):
        pages = self.PAGES
        self.hits = []
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                path = self.path.split('?')[0]
                outer.hits.append(self.path)
                if path not in pages:
                    self.send_response(404)
                    self.end_headers()
                    return
                ctype, body = pages[path]
                data = body.encode()
                self.send_response(200)
                self.send_header('Content-Type', ctype)
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.httpd = HTTPServer(('127.0.0.1', 0), H)
        self.url = f'http://127.0.0.1:{self.httpd.server_port}'
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()


@pytest.fixture
def site():
    s = Site()
    yield s
    s.close()


def test_web_fetch_html_to_markdown(ctx, site, monkeypatch):
    out = run(ctx, 'web_fetch', url=site.url + '/doc')
    assert 'HTTP 200, HTML→Markdown' in out
    assert '# API' in out and '`add`' in out and '**two**' in out and f'[more]({site.url}/more)' in out
    assert '- one' in out and '```python\nprint(1)\n  print(2)\n```' in out and '| A | B |' in out
    assert 'After the form' in out  # an unclosed tag inside a skipped form does not swallow the rest
    assert 'Menu' not in out and 'Imprint' not in out and 'hidden' not in out and 'var x' not in out
    assert 'sk-abcdefghijklmnop1234' not in out and 'sk-a…[redacted]' in out
    run(ctx, 'web_fetch', url=site.url + '/doc')
    assert site.hits.count('/doc') == 2  # the project's own server changes with every edit: never from the cache
    monkeypatch.setattr('kiste_code.web.is_local_host', lambda host: False)
    run(ctx, 'web_fetch', url=site.url + '/doc')
    assert run(ctx, 'web_fetch', url=site.url + '/doc').startswith('(from the run cache') and site.hits.count('/doc') == 3


def test_web_fetch_json_long_and_errors(ctx, site):
    assert '"items": [\n    1,' in run(ctx, 'web_fetch', url=site.url + '/api')
    out = run(ctx, 'web_fetch', url=site.url + '/long')
    assert 'stored' in out and "read_output(id='T1', offset=" in out and len(out) <= ctx.inline_chars
    assert ctx.store.get('T1').count('\n') == 399
    assert 'HTTP 404' in run(ctx, 'web_fetch', url=site.url + '/missing')
    with pytest.raises(ToolError) as err:
        run(ctx, 'web_fetch', url='file:///etc/passwd')
    assert 'allowed: http://' in str(err.value)
    ctx.cfg.sandbox_network = False
    with pytest.raises(ToolError) as err:
        run(ctx, 'web_fetch', url='https://example.com/')
    assert 'network is off' in str(err.value)
    assert 'HTTP 200' in run(ctx, 'web_fetch', url=site.url + '/api', refresh=True)  # local stays reachable


def test_web_fetch_reads_what_the_page_is_not_what_its_type_says(ctx, monkeypatch):
    latin = '<meta charset="iso-8859-1"><h1>Größe</h1>'.encode('latin-1')
    raw = zlib.compress(b'<h1>Deflated</h1>')[2:-4]
    pages = {'/latin': ('text/html', latin, ''), '/yaml': ('application/yaml', b'a: 1\n', ''), '/raw': ('application/octet-stream', b'x = 1\n', ''),
             '/deflate': ('text/html', raw, 'deflate'), '/cut': ('text/html', gzip.compress(b'<p>Head</p>' + os.urandom(9000).hex().encode())[:4000], 'gzip'),
             '/Gr%C3%B6%C3%9Fe?q=a%20b': ('text/plain', b'encoded', ''), '/pdf': ('application/pdf', b'%PDF-1.4\n\0\0', ''),
             '/app': ('text/html', b'<!doctype html><title>App</title><div id=root></div><script src=x.js></script>', '')}
    monkeypatch.setattr('kiste_code.web.fetch', lambda url, *a, **k: (200, (page := pages[url.split('test', 1)[1]])[0], _decode(page[1], page[2]), url))
    monkeypatch.setattr('kiste_code.web.is_local_host', lambda host: False)
    for path, text in (('/latin', '# Größe'), ('/yaml', 'a: 1'), ('/raw', 'x = 1'), ('/deflate', '# Deflated'), ('/cut', 'Head'),
                       ('/Größe?q=a b', 'encoded'), ('/app', 'JavaScript builds it')):
        assert text in run(ctx, 'web_fetch', url=f'http://docs.test{path}')
    assert 'encoded' in run(ctx, 'web_fetch', url='<http://docs.test/Größe?q=a b>')
    with pytest.raises(ToolError, match='is not text'):
        run(ctx, 'web_fetch', url='http://docs.test/pdf')


def test_web_fetch_of_a_local_server_as_typed_and_when_it_is_not_running(ctx, site):
    assert 'add' in run(ctx, 'web_fetch', url=site.url.removeprefix('http://') + '/doc')
    with HTTPServer(('127.0.0.1', 0), BaseHTTPRequestHandler) as free:
        port = free.server_port
    with pytest.raises(ToolError) as err:
        run(ctx, 'web_fetch', url=f'http://localhost:{port}/x')
    wait_for = re.search(r'proc_start\(command="\.\.\.", wait_for="(port:\d+)"\)', str(err.value)).group(1)
    answer = run(ctx, 'proc_start', command=f'{sys.executable} -m http.server {port} --bind 127.0.0.1', wait_for=wait_for, timeout_s=20)
    try:
        assert f'Port {port} reachable' in answer
        assert 'calc.py' in run(ctx, 'web_fetch', url=f'http://localhost:{port}/')
    finally:
        ctx.procs.stop_all()


def test_html_to_markdown_with_optional_end_tags_left_out():
    text = html_to_markdown('<table><tr><th>A<th>B<tr><td>1<td>2</table><ul><li>a<ul><li>b</ul><li>c</ul>')[1]
    assert '| A | B |' in text and '| 1 | 2 |' in text and '- c' in text


def test_web_search_only_with_provider(ctx, site):
    names = [t['function']['name'] for t in build_registry(Config()).schemas()]
    assert 'web_search' not in names and 'web_fetch' in names
    cfg = Config(search_provider='searxng', search_url=site.url)
    assert search_available(cfg) == (True, 'searxng')
    assert search_available(Config(search_provider='brave'))[0] is False
    ctx.cfg = cfg
    out = run(ctx, 'web_search', search=True, query='kcode test')
    assert '1. Result A' in out and 'http://a.example/' in out and any(h.startswith('/search?q=kcode') for h in site.hits)
    assert 'web_fetch' not in [t['function']['name'] for t in build_registry(Config(web=False)).schemas()]


def test_html_to_markdown_ordered_list_and_title():
    title, md = html_to_markdown('<title>T</title><ol><li>a</li><li>b</li></ol>')
    assert title == 'T' and '1. a' in md and '2. b' in md


def test_redact_patterns():
    text = ('ghp_abcdefghijklmnopqrstuv Authorization: Bearer abcdefghijklmnopqrstuvwxyz123 '
            'eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abc123def4 -----BEGIN RSA PRIVATE KEY-----\nxyz\n-----END RSA PRIVATE KEY-----')
    out = redact(text)
    assert 'abcdefghijklmnopqrstuv' not in out and 'PRIVATE KEY-----\nxyz' not in out and 'eyJzdWIi' not in out
    assert redact('normal text with key=1') == 'normal text with key=1'


def test_proc_start_wait_logs_stop(ctx, repo):
    script = repo / 'srv.py'
    script.write_text('import time, sys\nprint("starting", flush=True)\ntime.sleep(0.5)\nprint("ready on 8000", flush=True)\n'
                      'while True:\n    time.sleep(1)\n')
    out = run(ctx, 'proc_start', command=f'{sys.executable} srv.py', wait_for='ready', timeout_s=20)
    assert out.startswith('P1 started') and "log contains 'ready'" in out and 'starting' in out
    proc = ctx.procs.get('P1')
    assert proc.popen.poll() is None
    listing = run(ctx, 'proc_logs')
    assert 'P1: running' in listing
    logs = run(ctx, 'proc_logs', id='P1', offset=1)
    assert 'log lines 1–2 of 2' in logs
    stopped = run(ctx, 'proc_stop', id='P1')
    assert 'exited' in stopped and proc.popen.poll() is not None
    with pytest.raises(ToolError) as err:
        run(ctx, 'proc_logs', id='P7')
    assert 'P1' in str(err.value)


def test_proc_port_wait_and_stop_all_kills_group(ctx, repo):
    out = run(ctx, 'proc_start', command=f'{sys.executable} -m http.server 0 --bind 127.0.0.1 & sleep 300',
              wait_for='Serving', timeout_s=20)
    assert 'P1 started' in out
    proc = ctx.procs.get('P1')
    pgid = proc.popen.pid
    stopped = ctx.procs.stop_all()
    assert stopped and proc.popen.poll() is not None
    time.sleep(0.2)
    with pytest.raises(ProcessLookupError):
        os.killpg(pgid, 0)  # the whole group (also the background child) is gone


def test_proc_start_risky_needs_approval(ctx):
    with pytest.raises(ToolError) as err:
        run(ctx, 'proc_start', command='sudo python3 -m http.server')
    assert 'foreground' in str(err.value)  # 0.4.4: said before any question (no background use of sudo)
    with pytest.raises(ToolError) as err:
        run(ctx, 'proc_start', command='git reset --hard && python3 -m http.server')
    assert 'human approval' in str(err.value)


def test_html_whole_page_in_form_and_head_without_end_tag():
    _, md = html_to_markdown('<body><form id="aspnet"><h1>Page</h1><p>Content</p></form></body>')
    assert '# Page' in md and 'Content' in md
    title, md = html_to_markdown('<html><head><title>T</title><body><p>Text after head</p>')
    assert title == 'T' and 'Text after head' in md
    _, md = html_to_markdown('<pre><code class="language-js">let x = 1</code></pre><aside>Hint</aside>'
                             '<ul><li>a<ul><li>b</li></ul></li></ul>')
    assert '```js\nlet x = 1' in md and 'Hint' in md and '\n  - b' in md


def test_stop_kills_group_after_leader_exited(ctx):
    out = run(ctx, 'proc_start', command=f'{sys.executable} -c "import time; time.sleep(300)" &', timeout_s=5)
    proc = ctx.procs.get('P1')
    proc.popen.wait(5)  # bash returns at once, the child keeps the group alive
    assert ctx.procs.group_alive(proc) and 'child processes still running' in proc.state()
    assert ctx.procs.stop_all()
    assert not ctx.procs.group_alive(proc)
