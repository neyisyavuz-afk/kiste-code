"""Browser tools: one persistent Chromium page per run, driven with Playwright (optional extra).

* Engine: Playwright for Python (``pip install -e .[browser]``) with a Chromium that is already
  on the machine – never downloaded here. Search order: ``browser_executable``, Playwright's own
  browsers (``PLAYWRIGHT_BROWSERS_PATH``, ``~/.cache/ms-playwright``, ``/opt/pw-browsers``), then
  ``google-chrome``/``chromium`` on PATH. Without Playwright or a browser the tools are absent from
  the tool list (``kcode config`` names the reason).
* Snapshot: Playwright's accessibility snapshot in AI mode – a compact YAML tree with element refs
  (``[ref=e5]``) that the action tools take (``browser_click(ref="e5")``). This is the same ref
  format as the agent-browser CLI Hermes-Agent uses; we call Playwright directly, without a Node
  daemon. Navigation and actions return a fresh snapshot (Hermes ``_attach_auto_snapshot``); a
  large snapshot is stored and shown from the top with the exact ``read_output`` call.
* Console errors, uncaught page errors, failed requests and HTTP ≥ 400 responses are collected
  and reported after each action (new ones) and by ``browser_console``.
* Screenshots are files in the run directory; with ``vision = true`` the image is also shown to
  the model as a follow-up message, otherwise only the path is returned.
* With ``sandbox_network = false`` only local hosts are reachable; ``file://`` only inside the repo.
"""
from __future__ import annotations

import glob
import importlib.util
import json
import os
import re
import shutil
import time
import urllib.parse
from pathlib import Path
from typing import Any, Optional

from .redact import redact
from .tools import ToolContext, ToolError, stored_head
from .web import _LOCAL_ADDRESS, is_local_host

_PW_DIRS = ('~/.cache/ms-playwright', '/opt/pw-browsers', '/ms-playwright')
_PATH_NAMES = ('google-chrome', 'google-chrome-stable', 'chromium', 'chromium-browser', 'microsoft-edge')


def find_browser(cfg) -> tuple[Optional[str], str]:
    """(executable or None, how it was found / why missing)."""
    if cfg.browser_executable:
        path = os.path.expanduser(cfg.browser_executable)
        return (path, 'browser_executable') if os.access(path, os.X_OK) else (None, f'browser_executable {path!r} not executable')
    roots = [os.environ.get('PLAYWRIGHT_BROWSERS_PATH', '')] + [os.path.expanduser(d) for d in _PW_DIRS]
    for root in filter(None, roots):
        for pattern in ('chromium-*/chrome-linux*/chrome', 'chromium-*/chrome-mac*/Chromium.app/Contents/MacOS/Chromium',
                        'chromium_headless_shell-*/chrome-*/headless_shell'):
            hits = sorted(glob.glob(os.path.join(root, pattern)), reverse=True)
            for hit in hits:
                if 'headless_shell' in hit and not cfg.browser_headless:
                    continue
                if os.access(hit, os.X_OK):
                    return hit, f'Playwright browser {hit}'
    for name in _PATH_NAMES:
        path = shutil.which(name)
        if path:
            return path, f'{name} on PATH'
    return None, 'no Chromium/Chrome found (set browser_executable)'


def browser_available(cfg) -> tuple[bool, str]:
    if cfg.browser == 'off':
        return False, 'browser = off'
    if importlib.util.find_spec('playwright') is None:
        return False, "Playwright missing (pip install -e '.[browser]')"
    path, how = find_browser(cfg)
    return (True, how) if path else (False, how)


class BrowserSession:
    """Lazy: the browser starts at the first browser tool call and is closed at the end of the run.

    Playwright's sync API belongs to the thread that started it: every browser tool, the start and the shutdown run
    on one long-lived thread of the session (``call``), whichever thread the agent or the TUI uses per task."""

    def __init__(self, cfg, run_dir: Path, repo: Path, localnet=None):
        self.cfg = cfg
        self.localnet = localnet  # network off: the browser runs in the session's namespace (localhost works)
        self.run_dir = Path(run_dir)
        self.repo = Path(repo).resolve()
        self.executable = find_browser(cfg)[0]  # fixed at the start: a browser found later may be anyone's
        self._pw = None
        self._browser = None
        self._context = None
        self.page = None
        self.behind: list = []  # the pages before a link opened a new tab
        self.events: list[dict] = []
        self.reported = 0
        self.shots = 0
        self._executor = None
        self._thread: Optional[int] = None

    def call(self, fn, *args):
        """Run ``fn(*args)`` on the session's browser thread and return its result (exceptions included)."""
        import threading
        if self._thread == threading.get_ident():
            return fn(*args)
        if self._executor is None:
            from concurrent.futures import ThreadPoolExecutor
            self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='kcode-browser')

        def run():
            self._thread = threading.get_ident()
            return fn(*args)
        return self._executor.submit(run).result()

    # ---- lifecycle --------------------------------------------------------------------------
    def ensure(self):
        if self.page is not None and not self.page.is_closed():
            return self.page
        while self.behind:  # the tab closed itself: the page that opened it
            self.page = self.behind.pop()
            if not self.page.is_closed():
                return self.page
        if self._browser is not None and not self._browser.is_connected():
            self.close()  # the browser itself died: start fresh
        if self._pw is None:
            from playwright.sync_api import sync_playwright
            executable = self.executable
            if not executable:
                raise ToolError('Browser: no Chromium/Chrome found; allowed: configure browser_executable')
            if self.localnet is not None:
                executable = self._netns_wrapper(executable)
            self._pw = sync_playwright().start()
            try:
                self._browser = self._pw.chromium.launch(
                    executable_path=executable, headless=self.cfg.browser_headless,
                    args=['--no-first-run', '--no-default-browser-check', '--disable-dev-shm-usage'])
            except Exception as err:
                self.close()
                raise ToolError(f'Browser start failed ({executable}): {str(err)[:400]}') from None
            self._context = self._browser.new_context(viewport={'width': self.cfg.browser_width,
                                                                'height': self.cfg.browser_height},
                                                      accept_downloads=False)
            self._context.set_default_timeout(self.cfg.browser_timeout_s * 1000)
            self._context.route('file://**' if self.cfg.sandbox_network else '**/*', self._gate)
        self.page = self._context.new_page()
        self._watch(self.page)
        return self.page

    def _netns_wrapper(self, executable: str) -> str:
        """A start script that runs the browser inside the session's network namespace (where the
        dev servers of proc_start listen); Playwright talks to it over its pipes as usual."""
        import shlex
        script = self.run_dir / 'browser-netns.sh'
        script.write_text('#!/bin/sh\nexec ' + ' '.join(shlex.quote(p) for p in self.localnet.prefix())
                          + f' {shlex.quote(executable)} "$@"\n', encoding='utf-8')
        script.chmod(0o700)
        return str(script)

    def _gate(self, route):
        """What a page may load: local files only from the project (also from frames, links and scripts), and
        with the network off only local hosts."""
        url = route.request.url
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme == 'file':
            ok, why = self.in_project(url), 'file outside the project'
        else:
            ok = parsed.scheme in ('data', 'blob', 'about') or is_local_host(parsed.hostname or '')
            why = 'network off'
        if ok:
            return route.continue_()
        self._add('blocked', f'{why}: {url}')
        return route.abort()

    def in_project(self, file_url: str) -> bool:
        path = urllib.parse.unquote(urllib.parse.urlparse(file_url).path)
        return Path(path).resolve().is_relative_to(self.repo)

    def _watch(self, page) -> None:
        page.on('console', lambda m: self._add(m.type, m.text, m.location.get('url', '') if m.location else '')
                if m.type in ('error', 'warning') else None)
        page.on('pageerror', lambda e: self._add('pageerror', str(e)))
        page.on('requestfailed', lambda r: self._add('requestfailed', f'{r.method} {r.url} – {r.failure}'))
        page.on('response', lambda r: self._add('http', f'{r.status} {r.request.method} {r.url}') if r.status >= 400 else None)
        page.on('dialog', self._dialog)
        page.on('popup', self._opened)
        page.on('download', lambda d: self._add('download', f'{d.suggested_filename} from {d.url} (not saved; to get the file: '
                                                            'shell with curl)'))
        page.on('crash', lambda *_: self._crashed())

    def _opened(self, page) -> None:
        """A link with target=_blank or window.open: what a person sees next is the new tab."""
        self._watch(page)
        self.behind.append(self.page)
        self.page = page
        self._add('tab', 'a new tab was opened and is the current page now; browser_open(url="back") closes it')

    def _crashed(self) -> None:
        self._add('pageerror', 'page crashed (renderer); the next browser call opens a new tab')
        self.page = None

    def _dialog(self, dialog) -> None:
        self._add('dialog', f'{dialog.type}: {dialog.message} (automatically '
                  + ('accepted' if dialog.type in ('alert', 'beforeunload') else 'dismissed') + ')')
        try:
            dialog.accept() if dialog.type in ('alert', 'beforeunload') else dialog.dismiss()
        except Exception:
            pass

    def _add(self, kind: str, text: str, where: str = '') -> None:
        if (where or text).endswith('/favicon.ico'):  # the browser asks for it on its own: no error of the page
            return
        cut = len(text) > 2000
        self.events.append({'n': len(self.events) + 1, 'kind': kind,
                            'text': text[:2000] + (f' …[+{len(text) - 2000} chars cut at 2000; '
                                                  'browser_eval may repeat the value]' if cut else ''),
                            'where': where})

    def close(self) -> None:
        """Shut the browser down on its own thread, then end that thread."""
        if self._executor is None:
            self._close()
            return
        try:
            self.call(self._close)
        finally:
            self._executor.shutdown(wait=True)
            self._executor, self._thread = None, None

    def _close(self) -> None:
        for closer in (self._context, self._browser):
            try:
                if closer is not None:
                    closer.close()
            except Exception:
                pass
        try:
            if self._pw is not None:
                self._pw.stop()
        except Exception:
            pass
        self._pw = self._browser = self._context = self.page = None
        self.behind = []

    @property
    def running(self) -> bool:
        return self._pw is not None

    # ---- output -----------------------------------------------------------------------------
    def new_events(self) -> str:
        fresh = self.events[self.reported:]
        self.reported = len(self.events)
        if not fresh:
            return ''
        head = 'New console/network errors' if any(e['kind'] not in ('tab', 'dialog', 'download') for e in fresh) else 'New events'
        return f'{head}:\n' + '\n'.join(_event_line(e) for e in fresh[-20:]) + \
            (f'\n(… {len(fresh) - 20} more: browser_console)' if len(fresh) > 20 else '')

    def opened(self):
        page = self.ensure()
        if page.url == 'about:blank':
            raise ToolError('no page is open yet; allowed: browser_open(url="http://localhost:3000") first')
        return page

    def snapshot(self, ref: Optional[str] = None) -> str:
        page = self.opened()
        try:
            if ref:
                return self.locator(ref).aria_snapshot(mode='ai')
            return page.aria_snapshot(mode='ai')
        except ToolError:
            raise
        except Exception as err:
            raise ToolError(f'snapshot failed: {str(err)[:300]}') from None

    def locator(self, ref: str):
        """The element of a snapshot ref ("e5", also as "[ref=e5]" or copied with its line) or of a CSS selector that
        matches exactly one element ("#save")."""
        page = self.opened()
        found = re.findall(r'(?<![\w-])(?:f\d+)?e\d+(?![\w-])', ref)
        css = not found and re.search(r'[#.\[>]', ref)
        loc = page.locator(f'css={ref}' if css else f'aria-ref={found[-1] if found else ref}')
        try:
            count = loc.count()
        except Exception:
            count = 0
        if count == 1:
            return loc
        raise ToolError(f'got ref {ref!r}: ' + (f'matches {count} elements' if count else 'not (or no longer) on the page')
                        + '; allowed: a ref from the latest snapshot (e.g. "e5") – after a navigation/change read '
                        'browser_snapshot again')

    def describe(self) -> str:
        page = self.ensure()
        try:
            title = page.title()
        except Exception:
            title = ''
        size = page.viewport_size or {}
        viewport = f' (Viewport {size.get("width")}x{size.get("height")})' if size else ''
        return f'Page: {page.url}' + (f' – "{title}"' if title else '') + viewport


# ---- layout facts ---------------------------------------------------------------------------------------
# What a person sees at once on a narrow screen and a model cannot read from the accessibility tree: the page is
# wider than the window, an element's content is wider than its box (scrollWidth > clientWidth), two visible
# elements cover each other. Measured in the page, reported as facts (no verdict).
LAYOUT_PROBE = r'''() => {
  const W = window.innerWidth, H = window.innerHeight, doc = document.documentElement;
  const label = el => {
    let s = el.tagName.toLowerCase();
    if (el.id) s += '#' + el.id; else if (el.classList.length) s += '.' + [...el.classList].slice(0, 2).join('.');
    const t = (el.innerText || el.value || el.alt || '').trim().replace(/\s+/g, ' ').slice(0, 30);
    return t ? s + ' "' + t + '"' : s;
  };
  const shown = [...document.querySelectorAll('body *')].filter(el => {
    const r = el.getBoundingClientRect(), cs = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && cs.visibility !== 'hidden' && cs.display !== 'none' && cs.opacity !== '0';
  });
  const cut = shown.filter(el => el.clientWidth > 0 && el.scrollWidth > el.clientWidth + 1
                           && !['SCRIPT', 'STYLE'].includes(el.tagName));
  const innermost = cut.filter(el => !cut.some(o => o !== el && el.contains(o)));
  const wide = shown.filter(el => el.getBoundingClientRect().right > W + 1);
  const leaves = shown.filter(el => /^(A|BUTTON|INPUT|SELECT|TEXTAREA|IMG|LABEL|H[1-6]|P|LI|SPAN|TD|TH)$/.test(el.tagName)
                                    || (el.children.length === 0 && (el.innerText || '').trim()))
                      .slice(0, 400);
  const over = [];
  for (let i = 0; i < leaves.length && over.length < 10; i++) {
    const a = leaves[i], ra = a.getBoundingClientRect();
    for (let j = i + 1; j < leaves.length && over.length < 10; j++) {
      const b = leaves[j];
      if (a.contains(b) || b.contains(a)) continue;
      const rb = b.getBoundingClientRect();
      const w = Math.min(ra.right, rb.right) - Math.max(ra.left, rb.left);
      const h = Math.min(ra.bottom, rb.bottom) - Math.max(ra.top, rb.top);
      if (w > 4 && h > 4) over.push([label(a), label(b), Math.round(w), Math.round(h)]);
    }
  }
  return {width: W, height: H, page_width: doc.scrollWidth, title: document.title,
          cut: innermost.slice(0, 10).map(el => [label(el), el.scrollWidth, el.clientWidth, getComputedStyle(el).overflowX]),
          cut_count: innermost.length,
          wide: wide.filter(el => !wide.some(o => o !== el && o.contains(el))).slice(0, 10)
                    .map(el => [label(el), Math.round(el.getBoundingClientRect().right)]),
          wide_count: wide.filter(el => !wide.some(o => o !== el && o.contains(el))).length,
          overlaps: over};
}'''


def layout_text(data: dict, errors: int = 0) -> str:
    """The layout facts of one measurement as text (empty lists are said too: a fact as well)."""
    w, h = data.get('width'), data.get('height')
    lines = [f'Layout facts (viewport {w}x{h}):']
    page = data.get('page_width') or 0
    if page > (w or 0) + 1:
        wide_data = data.get('wide') or []
        wide = ', '.join(f'{name} (right edge at {right}px)' for name, right in wide_data)
        wide_more = (data.get('wide_count') or len(wide_data)) - len(wide_data)
        suffix = (f' … {wide_more} more (full list: browser_eval measures all elements)'
                  if wide_more > 0 else '')
        lines.append(f'- horizontal overflow: page {page}px wide in a {w}px window'
                     + (f'; sticking out: {wide}{suffix}' if wide else ''))
    else:
        lines.append('- no horizontal overflow')
    cut = data.get('cut') or []
    if cut:
        more = (data.get('cut_count') or len(cut)) - len(cut)
        lines.append('- content wider than its element (scrollWidth > clientWidth): '
                     + ', '.join(f'{name} {sw}>{cw}px (overflow-x {ov})' for name, sw, cw, ov in cut)
                     + (f' … {more} more (full list: browser_eval measures all elements)' if more > 0 else ''))
    else:
        lines.append('- no element with content wider than the element')
    over = data.get('overlaps') or []
    over_cap = ' (list capped at 10; browser_eval measures more overlaps)' if len(over) >= 10 else ''
    lines.append('- overlaps: ' + ('; '.join(f'{a} ↔ {b} ({ow}x{oh}px)' for a, b, ow, oh in over) if over else 'none')
                 + over_cap)
    lines.append(f'- console errors so far: {errors}')
    return '\n'.join(lines)


# Also the pattern in the tool schema (plain character classes: every server's grammar understands them).
VIEWPORT = r'^ *([0-9]{2,5}) *[x×] *([0-9]{2,5}) *$'


def _viewport(text) -> Optional[tuple[int, int]]:
    if text in (None, ''):
        return None
    m = re.match(VIEWPORT, str(text))
    if not m:
        raise ToolError(f'got viewport {text!r}; allowed: WIDTHxHEIGHT in pixels, e.g. "390x844" (phone) or "1280x900"')
    return int(m.group(1)), int(m.group(2))


def _set_viewport(ctx: ToolContext, a: dict) -> None:
    size = _viewport(a.get('viewport'))
    if size:
        _session(ctx).ensure().set_viewport_size({'width': size[0], 'height': size[1]})


def _layout(ctx: ToolContext) -> str:
    """The layout facts of the current page (or why they cannot be measured)."""
    session = _session(ctx)
    try:
        data = session.page.evaluate(LAYOUT_PROBE)
    except Exception as err:
        return f'Layout facts not measurable: {str(err).splitlines()[0][:200] if str(err) else type(err).__name__}'
    errors = sum(1 for e in session.events if e.get('kind') in ('error', 'pageerror'))
    record_probe(ctx, session.page.url, data, errors)
    return _clean(ctx, layout_text(data, errors))


def layout_verdict(data: dict, errors: int = 0) -> str:
    """The layout facts in one line (the verification entry of P1)."""
    w = data.get('width') or 0
    parts = [f'overflow {data.get("page_width")}px in {w}px' if (data.get('page_width') or 0) > w + 1 else 'no overflow',
             f'{data.get("cut_count") or len(data.get("cut") or [])} cut off' if data.get('cut') else 'nothing cut off',
             f'{len(data.get("overlaps") or [])} overlaps' if data.get('overlaps') else 'no overlaps',
             f'{errors} console errors']
    return ' · '.join(parts)


def record_probe(ctx: ToolContext, url: str, data: dict, errors: int = 0) -> None:
    """A browser layout check as a verification entry (P1): URL, viewport, result, file state it holds for."""
    from .tools import Probe, take_snapshot
    ctx.facts.probes.append(Probe(ctx.facts.step, 'browser', redact(url) if ctx.cfg.redact_secrets else url,
                                  f'{data.get("width")}x{data.get("height")}', layout_verdict(data, errors),
                                  take_snapshot(ctx.ws)))


def _event_line(e: dict) -> str:
    return f'[{e["kind"]}] {e["text"]}' + (f' ({e["where"]})' if e.get('where') else '')


def on_browser_thread(handler):
    """A browser tool's handler, run on the session's browser thread."""
    def run(ctx: ToolContext, a: dict) -> str:
        if ctx.browser is None:
            return handler(ctx, a)
        return ctx.browser.call(handler, ctx, a)
    run.__name__ = getattr(handler, '__name__', 'browser_tool')
    return run


def _session(ctx: ToolContext) -> BrowserSession:
    if ctx.browser is None:
        raise ToolError('Browser is not available in this run')
    return ctx.browser


def _clean(ctx: ToolContext, text: str) -> str:
    return redact(text) if ctx.cfg.redact_secrets else text


def _after(ctx: ToolContext, done: str, with_snapshot: bool = True, layout: bool = False) -> str:
    """Result of an action: what happened, page, new errors, fresh snapshot (stored when large)."""
    session = _session(ctx)
    try:
        session.page.wait_for_load_state('domcontentloaded', timeout=5000)
    except Exception:
        pass
    parts = [done, session.describe()]
    errors = session.new_events()
    if errors:
        parts.append(errors)
    if layout:
        parts.append(_layout(ctx))
    header = '\n'.join(p for p in parts if p)
    if not with_snapshot:
        return _clean(ctx, header)
    snap = _clean(ctx, session.snapshot())
    return stored_head(ctx, _clean(ctx, header) + '\nSnapshot (refs for browser_click/type/select):', snap,
                       f'browser_snapshot({session.page.url})')


def _check_target(ctx: ToolContext, url: str, current: str = '') -> str:
    url = url.strip()
    if url.startswith('/') and re.match(r'https?://', current) and not Path(url).is_file():
        url = urllib.parse.urljoin(current, url)  # "/help.html" of the site that is open
    elif '://' not in url and (local := ctx.ws.repo / url).is_file():
        url = local.resolve().as_uri()  # a page of the repository
    if _LOCAL_ADDRESS.match(url):
        url = 'http://' + url  # "localhost:3000/x" as typed
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme == 'file':
        if not _session(ctx).in_project(url):
            raise ToolError(f'browser_open: got url {url!r}; allowed: file:// only below {ctx.ws.repo}')
        return url
    if parsed.scheme not in ('http', 'https') or not parsed.netloc:
        raise ToolError(f'browser_open: got url {url!r}; allowed: http(s)://host[:port]/path, file:// inside the repository, '
                        'or "back", "forward", "reload"')
    if not ctx.network and not is_local_host(parsed.hostname or ''):
        raise ToolError(f'browser_open: got url {url!r}: the network is off (sandbox_network=false); '
                        'allowed: localhost/127.0.0.1 only')
    return url


# ---- tool handlers --------------------------------------------------------------------------
def t_browser_open(ctx: ToolContext, a: dict) -> str:
    session = _session(ctx)
    target = a['url'].strip()
    page = session.ensure()
    _set_viewport(ctx, a)
    before = page.url
    try:
        if target in ('back', 'forward', 'reload'):
            response = {'back': page.go_back, 'forward': page.go_forward, 'reload': page.reload}[target]()
        else:
            target = _check_target(ctx, target, page.url)
            response = page.goto(target, wait_until=a.get('wait_until', 'load'))
    except ToolError:
        raise
    except Exception as err:
        first = str(err).splitlines()[0][:300]
        try:  # the browser's error page loads on: it would interrupt the next browser_open
            page.wait_for_url('chrome-error://**', timeout=1000)
        except Exception:
            pass
        hint = ''
        if 'ERR_CONNECTION_REFUSED' in first:
            port = urllib.parse.urlparse(target).port
            hint = f'Nothing listens there: start the server first with proc_start(command="...", wait_for="port:{port or 80}"). '
        elif 'Download is starting' in first:
            hint = 'This address is a file to download, not a page: shell with curl. '
        raise ToolError(f'browser_open: {target} – {first}. {hint}' + session.new_events()) from None
    if target == 'back' and response is None and page.url == before and session.behind:
        page.close()  # nothing before it in this tab: back to the page that opened it
        session.page = session.behind.pop()
        return _after(ctx, 'Back to the page before (tab closed).', a.get('snapshot', True), layout=True)
    status = f'HTTP {response.status}' if response is not None else 'no response (same page)'
    return _after(ctx, f'Opened ({status}).', a.get('snapshot', True), layout=True)


def t_browser_snapshot(ctx: ToolContext, a: dict) -> str:
    session = _session(ctx)
    session.ensure()
    snap = _clean(ctx, session.snapshot(a.get('ref')))
    header = session.describe() + (f' – excerpt {a["ref"]}' if a.get('ref') else '')
    errors = session.new_events()
    if errors:
        header += '\n' + _clean(ctx, errors)
    return stored_head(ctx, header + '\nSnapshot:', snap, f'browser_snapshot({session.page.url})')


_LOG_NOISE = re.compile(r'(\d+ × )?(waiting|retrying|attempting|scrolling|performing) |done scrolling|locator resolved|element is visible|'
                        r'\w+\(|Call log|at ')
REF_ADVICE = 'browser_snapshot shows the page as it is now.'


def _act(ctx: ToolContext, what: str, fn, advice: str = REF_ADVICE) -> None:
    """Run one browser action; a failure names Playwright's reason (disabled, covered, no such option ...)."""
    try:
        fn()
    except ToolError:
        raise
    except Exception as err:
        lines = str(err).splitlines() or [type(err).__name__]
        log = [line.strip().removeprefix('- ').strip() for line in lines[1:]]
        why = list(dict.fromkeys(line[:200] for line in log if line and not _LOG_NOISE.match(line)))[-3:]
        raise ToolError(f'{what} failed: {lines[0][:300].rstrip(".")}' + (f' ({"; ".join(why)})' if why else '') + f'. {advice}') from None


_KEYS = {key.lower(): key for key in ('Enter', 'Escape', 'Tab', 'Backspace', 'Delete', 'Insert', 'Home', 'End', 'PageUp', 'PageDown',
                                      'ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight', 'Space', 'Shift', 'Control', 'Alt', 'Meta')}
_KEYS |= {'return': 'Enter', 'esc': 'Escape', 'del': 'Delete', 'up': 'ArrowUp', 'down': 'ArrowDown', 'left': 'ArrowLeft',
          'right': 'ArrowRight', 'spacebar': 'Space', 'ctrl': 'Control', 'cmd': 'Meta', 'command': 'Meta', 'option': 'Alt'}


def _key(text: str) -> str:
    """Playwright's name of a key: "enter", "Ctrl+A", "esc"."""
    parts = [p.strip() for p in text.strip().split('+')] if len(text.strip()) > 1 else [text]
    names = [_KEYS.get(p.lower().replace(' ', ''), p) for p in parts]
    if len(names) > 1 and len(names[-1]) == 1 and 'Shift' not in names:
        names[-1] = names[-1].lower()  # Ctrl+A without the shift key
    return '+'.join(names)


def t_browser_click(ctx: ToolContext, a: dict) -> str:
    loc = _session(ctx).locator(a['ref'])
    button = a.get('button', 'left')
    if a.get('double'):
        _act(ctx, 'Double click', lambda: loc.dblclick(button=button))
    else:
        _act(ctx, 'Click', lambda: loc.click(button=button))
    _session(ctx).page.wait_for_timeout(100)  # a new tab or a download is reported a moment later
    return _after(ctx, f'Clicked: {a["ref"]}.', a.get('snapshot', True))


def t_browser_type(ctx: ToolContext, a: dict) -> str:
    loc = _session(ctx).locator(a['ref'])
    text = a['text']
    advice = 'Allowed: the ref of a text field; checkbox and button take browser_click, a list browser_select.'
    if a.get('slowly'):
        _act(ctx, 'Typing', lambda: (loc.fill('') if a.get('clear', True) else None, loc.press_sequentially(text)), advice)
    elif a.get('clear', True):
        _act(ctx, 'Input', lambda: loc.fill(text), advice)
    else:
        _act(ctx, 'Input', lambda: (loc.focus(), _session(ctx).page.keyboard.insert_text(text)), advice)
    if a.get('submit'):
        _act(ctx, 'Enter', lambda: loc.press('Enter'))
    return _after(ctx, f'Entered into {a["ref"]}: {len(text)} characters' + (' + Enter' if a.get('submit') else '') + '.',
                  a.get('snapshot', True))


def t_browser_select(ctx: ToolContext, a: dict) -> str:
    loc = _session(ctx).locator(a['ref'])
    values = [str(v) for v in a['values']]
    chosen: list = []
    try:
        options = loc.evaluate('el => [...el.options].map(o => o.label + (o.value === o.label ? "" : ` (value ${o.value})`))')
    except Exception:  # no <select>
        options = []
    _act(ctx, 'Selection', lambda: chosen.extend(loc.select_option(values) or []),
         f'Allowed: values={options[:30]}' if options else 'Allowed: the ref of a <select> list (role combobox); an own list '
         'opens with browser_click, then its option is clicked.')
    return _after(ctx, f'Selected in {a["ref"]}: {", ".join(chosen) or "(nothing)"}.', a.get('snapshot', True))


def t_browser_press(ctx: ToolContext, a: dict) -> str:
    session = _session(ctx)
    key = _key(a['key'])
    advice = 'Allowed: Enter, Escape, Tab, Space, Backspace, ArrowDown, a character, or with modifiers "Control+a".'
    if a.get('ref'):
        loc = session.locator(a['ref'])
        _act(ctx, f'Key {key}', lambda: loc.press(key), advice)
    else:
        session.ensure()
        _act(ctx, f'Key {key}', lambda: session.page.keyboard.press(key), advice)
    return _after(ctx, f'Pressed key {key}.', a.get('snapshot', True))


def t_browser_screenshot(ctx: ToolContext, a: dict) -> str:
    session = _session(ctx)
    page = session.ensure()
    _set_viewport(ctx, a)
    session.shots += 1
    folder = session.run_dir / 'screens'
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f'S{session.shots}.png'
    loc = session.locator(a['ref']) if a.get('ref') else None
    shoot = (lambda: loc.screenshot(path=str(path))) if loc is not None else \
        (lambda: page.screenshot(path=str(path), full_page=bool(a.get('full_page'))))
    for attempt in range(3):
        # Headless Chrome sometimes reports "Unable to capture screenshot" before the first paint.
        try:
            shoot()
            break
        except Exception:
            if attempt == 2:
                _act(ctx, 'Screenshot', shoot)
            page.wait_for_timeout(300)
    size = path.stat().st_size
    layout = _layout(ctx)
    if ctx.cfg.vision:
        head = f'Screenshot S{session.shots} of {page.url}'
        # the image's head: URL, viewport, title
        vp = page.viewport_size or {}
        try:
            title = page.title()
        except Exception:
            title = ''
        head += f', viewport {vp.get("width")}x{vp.get("height")}' + (f', title "{title}"' if title else '')
        ctx.images.append((str(path), head))
        shown = 'The image follows as the next message.'
    else:
        shown = ('Image not shown (vision=false); check the content with browser_snapshot. '
                 'File saved for the human.')
    return (f'Screenshot S{session.shots} saved: {path} ({size} bytes). {shown}\n{session.describe()}'
            + (f'\n{layout}' if layout else ''))


def t_browser_wait(ctx: ToolContext, a: dict) -> str:
    session = _session(ctx)
    page = session.ensure()
    timeout = (a.get('timeout_s') or ctx.cfg.browser_timeout_s) * 1000
    done = []
    start = time.monotonic()
    if a.get('text'):
        _act(ctx, f'Waiting for text {a["text"]!r}', lambda: page.get_by_text(a['text']).first.wait_for(state='visible', timeout=timeout))
        done.append(f'text {a["text"]!r} visible')
    if a.get('text_gone'):
        _act(ctx, f'Waiting until text {a["text_gone"]!r} is gone',
             lambda: page.get_by_text(a['text_gone']).first.wait_for(state='hidden', timeout=timeout))
        done.append(f'text {a["text_gone"]!r} gone')
    if a.get('selector'):
        _act(ctx, f'Waiting for {a["selector"]!r}', lambda: page.wait_for_selector(a['selector'], timeout=timeout))
        done.append(f'selector {a["selector"]!r} present')
    if a.get('url'):
        _act(ctx, f'Waiting for URL {a["url"]!r}', lambda: page.wait_for_url(a['url'], timeout=timeout))
        done.append(f'URL {page.url}')
    if a.get('load'):
        _act(ctx, 'Waiting for load state', lambda: page.wait_for_load_state(a['load'], timeout=timeout))
        done.append(f'load state {a["load"]}')
    if a.get('seconds'):
        page.wait_for_timeout(float(a['seconds']) * 1000)
        done.append(f'waited {a["seconds"]}s')
    if not done:
        raise ToolError('browser_wait: nothing given; allowed: text, text_gone, selector, url, load '
                        '(load|domcontentloaded|networkidle) or seconds')
    return _after(ctx, f'Reached after {time.monotonic() - start:.1f}s: ' + '; '.join(done) + '.', a.get('snapshot', True))


def t_browser_console(ctx: ToolContext, a: dict) -> str:
    session = _session(ctx)
    if not session.running:
        return 'Browser not started yet (browser_open first).'
    events = session.events
    kinds = a.get('kinds')
    if kinds:
        events = [e for e in events if e['kind'] in kinds]
    session.reported = len(session.events)
    if not events:
        return f'No console errors/warnings, page errors or failed requests. {session.describe()}'
    lines = '\n'.join(f'{e["n"]}. {_event_line(e)}' for e in events)
    return stored_head(ctx, f'{len(events)} events ({session.describe()}):', _clean(ctx, lines), 'browser_console')


def t_browser_eval(ctx: ToolContext, a: dict) -> str:
    session = _session(ctx)
    page = session.ensure()
    expression = a['expression']
    holder: list[Any] = []
    target = session.locator(a['ref']) if a.get('ref') else page

    def evaluate() -> None:
        try:
            holder.append(target.evaluate(expression))
        except Exception as err:
            if not re.search('Illegal return statement|await is only valid', str(err)):
                raise
            # Statements with "return" or a bare "await": the body of a function is meant. Only for these two messages:
            # they come before anything has run (a SyntaxError of JSON.parse does not, and would repeat a request).
            body = expression if re.search(r'\breturn\b', expression) else f'return ({expression.rstrip().rstrip(";")})'
            holder.append(target.evaluate(f'async () => {{ {body}\n}}'))
    _act(ctx, 'JavaScript', evaluate, 'Allowed: one expression (document.title) or a function (() => { ...; return x; }).')
    try:
        text = json.dumps(holder[0], ensure_ascii=False, indent=1, default=str)
    except (TypeError, ValueError):
        text = repr(holder[0])
    errors = session.new_events()
    return stored_head(ctx, 'Result (JSON):' + (f'\n{errors}' if errors else ''), _clean(ctx, text), 'browser_eval')
