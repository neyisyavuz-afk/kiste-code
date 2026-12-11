"""Browser tools: one persistent Chromium page per run, driven with Playwright (optional extra).

* Engine: Playwright for Python (``pip install -e .[browser]``) with a Chromium that is already
  on the machine – never downloaded here. Search order: ``browser_executable``, Playwright's own
  browsers (``PLAYWRIGHT_BROWSERS_PATH``, ``~/.cache/ms-playwright``, ``/opt/pw-browsers``), then
  ``google-chrome``/``chromium`` on PATH. Without Playwright or a browser the tools are absent from
  the tool list (``kch config`` names the reason).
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
from .web import is_local_host

_PW_DIRS = ('~/.cache/ms-playwright', '/opt/pw-browsers', '/ms-playwright')
_PATH_NAMES = ('google-chrome', 'google-chrome-stable', 'chromium', 'chromium-browser', 'microsoft-edge')


def find_browser(cfg) -> tuple[Optional[str], str]:
    """(executable or None, how it was found / why missing)."""
    if cfg.browser_executable:
        path = os.path.expanduser(cfg.browser_executable)
        return (path, 'browser_executable') if os.access(path, os.X_OK) else (None, f'browser_executable {path!r} nicht ausführbar')
    roots = [os.environ.get('PLAYWRIGHT_BROWSERS_PATH', '')] + [os.path.expanduser(d) for d in _PW_DIRS]
    for root in filter(None, roots):
        for pattern in ('chromium-*/chrome-linux*/chrome', 'chromium-*/chrome-mac*/Chromium.app/Contents/MacOS/Chromium',
                        'chromium_headless_shell-*/chrome-*/headless_shell'):
            hits = sorted(glob.glob(os.path.join(root, pattern)), reverse=True)
            for hit in hits:
                if 'headless_shell' in hit and not cfg.browser_headless:
                    continue
                if os.access(hit, os.X_OK):
                    return hit, f'Playwright-Browser {hit}'
    for name in _PATH_NAMES:
        path = shutil.which(name)
        if path:
            return path, f'{name} im PATH'
    return None, 'kein Chromium/Chrome gefunden (browser_executable setzen)'


def browser_available(cfg) -> tuple[bool, str]:
    if cfg.browser == 'off':
        return False, 'browser = off'
    if importlib.util.find_spec('playwright') is None:
        return False, "Playwright fehlt (pip install -e '.[browser]')"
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
        self.repo = Path(repo)
        self._pw = None
        self._browser = None
        self._context = None
        self.page = None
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
            self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='kch-browser')

        def run():
            self._thread = threading.get_ident()
            return fn(*args)
        return self._executor.submit(run).result()

    # ---- lifecycle --------------------------------------------------------------------------
    def ensure(self):
        if self.page is not None and not self.page.is_closed():
            return self.page
        if self._browser is not None and not self._browser.is_connected():
            self.close()  # the browser itself died: start fresh
        if self._pw is None:
            from playwright.sync_api import sync_playwright
            executable, _ = find_browser(self.cfg)
            if not executable:
                raise ToolError('Browser: kein Chromium/Chrome gefunden; erlaubt: browser_executable konfigurieren')
            if self.localnet is not None:
                executable = self._netns_wrapper(executable)
            self._pw = sync_playwright().start()
            try:
                self._browser = self._pw.chromium.launch(
                    executable_path=executable, headless=self.cfg.browser_headless,
                    args=['--no-first-run', '--no-default-browser-check', '--disable-dev-shm-usage'])
            except Exception as err:
                self.close()
                raise ToolError(f'Browser-Start fehlgeschlagen ({executable}): {str(err)[:400]}') from None
            self._context = self._browser.new_context(viewport={'width': self.cfg.browser_width,
                                                                'height': self.cfg.browser_height},
                                                      accept_downloads=False)
            self._context.set_default_timeout(self.cfg.browser_timeout_s * 1000)
            if not self.cfg.sandbox_network:
                self._context.route('**/*', self._local_only)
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

    def _local_only(self, route):
        url = route.request.url
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme in ('data', 'blob', 'about', 'file') or is_local_host(parsed.hostname or ''):
            return route.continue_()
        self._add('blocked', f'Netz aus: {url}')
        return route.abort()

    def _watch(self, page) -> None:
        page.on('console', lambda m: self._add(m.type, m.text, m.location.get('url', '') if m.location else '')
                if m.type in ('error', 'warning') else None)
        page.on('pageerror', lambda e: self._add('pageerror', str(e)))
        page.on('requestfailed', lambda r: self._add('requestfailed', f'{r.method} {r.url} – {r.failure}'))
        page.on('response', lambda r: self._add('http', f'{r.status} {r.request.method} {r.url}') if r.status >= 400 else None)
        page.on('dialog', self._dialog)
        page.on('crash', lambda *_: self._crashed())

    def _crashed(self) -> None:
        self._add('pageerror', 'Seite abgestürzt (Renderer); nächster Browser-Aufruf öffnet einen neuen Tab')
        self.page = None

    def _dialog(self, dialog) -> None:
        self._add('dialog', f'{dialog.type}: {dialog.message} (automatisch '
                  + ('bestätigt' if dialog.type in ('alert', 'beforeunload') else 'abgebrochen') + ')')
        try:
            dialog.accept() if dialog.type in ('alert', 'beforeunload') else dialog.dismiss()
        except Exception:
            pass

    def _add(self, kind: str, text: str, where: str = '') -> None:
        self.events.append({'n': len(self.events) + 1, 'kind': kind, 'text': text[:2000], 'where': where})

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

    @property
    def running(self) -> bool:
        return self._pw is not None

    # ---- output -----------------------------------------------------------------------------
    def new_events(self) -> str:
        fresh = self.events[self.reported:]
        self.reported = len(self.events)
        if not fresh:
            return ''
        return 'Neue Konsolen-/Netzfehler:\n' + '\n'.join(_event_line(e) for e in fresh[-20:]) + \
            (f'\n(… {len(fresh) - 20} weitere: browser_console)' if len(fresh) > 20 else '')

    def snapshot(self, ref: Optional[str] = None) -> str:
        page = self.ensure()
        try:
            if ref:
                return self.locator(ref).aria_snapshot(mode='ai')
            return page.aria_snapshot(mode='ai')
        except ToolError:
            raise
        except Exception as err:
            raise ToolError(f'Snapshot fehlgeschlagen: {str(err)[:300]}') from None

    def locator(self, ref: str):
        ref = ref.strip().lstrip('@').removeprefix('ref=')
        loc = self.ensure().locator(f'aria-ref={ref}')
        try:
            count = loc.count()
        except Exception:
            count = 0
        if not count:
            raise ToolError(f'ref erhalten {ref!r}: nicht (mehr) auf der Seite; erlaubt: eine ref aus dem jüngsten '
                            'Snapshot (z. B. "e5") – nach Navigation/Änderung browser_snapshot neu lesen')
        return loc

    def describe(self) -> str:
        page = self.ensure()
        try:
            title = page.title()
        except Exception:
            title = ''
        size = page.viewport_size or {}
        viewport = f' (Viewport {size.get("width")}x{size.get("height")})' if size else ''
        return f'Seite: {page.url}' + (f' – „{title}“' if title else '') + viewport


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
          overlaps: over};
}'''


def layout_text(data: dict, errors: int = 0) -> str:
    """The layout facts of one measurement as text (empty lists are said too: a fact as well)."""
    w, h = data.get('width'), data.get('height')
    lines = [f'Layout-Fakten (Viewport {w}x{h}):']
    page = data.get('page_width') or 0
    if page > (w or 0) + 1:
        wide = ', '.join(f'{name} (rechts bei {right}px)' for name, right in data.get('wide') or [])
        lines.append(f'- horizontaler Überlauf: Seite {page}px breit bei {w}px Fenster' + (f'; ragt hinaus: {wide}' if wide else ''))
    else:
        lines.append('- kein horizontaler Überlauf')
    cut = data.get('cut') or []
    if cut:
        more = (data.get('cut_count') or len(cut)) - len(cut)
        lines.append('- Inhalt breiter als sein Element (scrollWidth > clientWidth): '
                     + ', '.join(f'{name} {sw}>{cw}px (overflow-x {ov})' for name, sw, cw, ov in cut)
                     + (f' … {more} weitere' if more > 0 else ''))
    else:
        lines.append('- kein Element mit Inhalt breiter als das Element')
    over = data.get('overlaps') or []
    lines.append('- Überlappungen: ' + ('; '.join(f'{a} ↔ {b} ({ow}x{oh}px)' for a, b, ow, oh in over) if over else 'keine'))
    lines.append(f'- Konsolenfehler bisher: {errors}')
    return '\n'.join(lines)


def _viewport(text) -> Optional[tuple[int, int]]:
    if text in (None, ''):
        return None
    m = re.match(r'^\s*(\d{2,5})\s*[x×]\s*(\d{2,5})\s*$', str(text))
    if not m:
        raise ToolError(f'viewport erhalten {text!r}; erlaubt: BREITExHÖHE in Pixeln, z. B. "390x844" (Handy) oder "1280x900"')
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
        return f'Layout-Fakten nicht messbar: {str(err).splitlines()[0][:200] if str(err) else type(err).__name__}'
    errors = sum(1 for e in session.events if e.get('kind') in ('error', 'pageerror'))
    record_probe(ctx, session.page.url, data, errors)
    return _clean(ctx, layout_text(data, errors))


def layout_verdict(data: dict, errors: int = 0) -> str:
    """The layout facts in one line (the verification entry of P1)."""
    w = data.get('width') or 0
    parts = [f'Überlauf {data.get("page_width")}px bei {w}px' if (data.get('page_width') or 0) > w + 1 else 'kein Überlauf',
             f'{data.get("cut_count") or len(data.get("cut") or [])} abgeschnitten' if data.get('cut') else 'nichts abgeschnitten',
             f'{len(data.get("overlaps") or [])} Überlappungen' if data.get('overlaps') else 'keine Überlappungen',
             f'{errors} Konsolenfehler']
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
        raise ToolError('Browser ist in diesem Lauf nicht verfügbar')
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
    return stored_head(ctx, _clean(ctx, header) + '\nSnapshot (refs für browser_click/type/select):', snap,
                       f'browser_snapshot({session.page.url})')


def _check_target(ctx: ToolContext, url: str) -> str:
    url = url.strip()
    if re.match(r'^(localhost|127\.\d+\.\d+\.\d+|\[::1\]|0\.0\.0\.0)(:\d+)?(/|$)', url):
        url = 'http://' + url  # "localhost:3000/x" as typed
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme == 'file':
        target = Path(urllib.parse.unquote(parsed.path)).resolve()
        repo = Path(ctx.ws.repo)
        if target != repo and repo not in target.parents:
            raise ToolError(f'browser_open: url erhalten {url!r}; erlaubt: file:// nur unter {repo}')
        return url
    if parsed.scheme not in ('http', 'https') or not parsed.netloc:
        raise ToolError(f'browser_open: url erhalten {url!r}; erlaubt: http(s)://host[:port]/pfad, file:// im Repository, '
                        'oder "back", "forward", "reload"')
    if not ctx.network and not is_local_host(parsed.hostname or ''):
        raise ToolError(f'browser_open: url erhalten {url!r}: Netzwerk ist abgeschaltet (sandbox_network=false); '
                        'erlaubt: nur localhost/127.0.0.1')
    return url


# ---- tool handlers --------------------------------------------------------------------------
def t_browser_open(ctx: ToolContext, a: dict) -> str:
    session = _session(ctx)
    target = a['url'].strip()
    page = session.ensure()
    _set_viewport(ctx, a)
    try:
        if target in ('back', 'forward', 'reload'):
            response = {'back': page.go_back, 'forward': page.go_forward, 'reload': page.reload}[target]()
        else:
            target = _check_target(ctx, target)
            response = page.goto(target, wait_until=a.get('wait_until', 'load'))
    except ToolError:
        raise
    except Exception as err:
        raise ToolError(f'browser_open: {target} – {str(err).splitlines()[0][:300]}. '
                        + session.new_events()) from None
    status = f'HTTP {response.status}' if response is not None else 'ohne Antwort (gleiche Seite)'
    return _after(ctx, f'Geöffnet ({status}).', a.get('snapshot', True), layout=True)


def t_browser_snapshot(ctx: ToolContext, a: dict) -> str:
    session = _session(ctx)
    session.ensure()
    snap = _clean(ctx, session.snapshot(a.get('ref')))
    header = session.describe() + (f' – Ausschnitt {a["ref"]}' if a.get('ref') else '')
    errors = session.new_events()
    if errors:
        header += '\n' + _clean(ctx, errors)
    return stored_head(ctx, header + '\nSnapshot:', snap, f'browser_snapshot({session.page.url})')


def _act(ctx: ToolContext, what: str, fn) -> None:
    try:
        fn()
    except ToolError:
        raise
    except Exception as err:
        first = str(err).splitlines()[0][:300] if str(err) else type(err).__name__
        raise ToolError(f'{what} fehlgeschlagen: {first}. Snapshot neu lesen (browser_snapshot) und ref prüfen.') from None


def t_browser_click(ctx: ToolContext, a: dict) -> str:
    loc = _session(ctx).locator(a['ref'])
    button = a.get('button', 'left')
    if a.get('double'):
        _act(ctx, 'Doppelklick', lambda: loc.dblclick(button=button))
    else:
        _act(ctx, 'Klick', lambda: loc.click(button=button))
    return _after(ctx, f'Geklickt: {a["ref"]}.', a.get('snapshot', True))


def t_browser_type(ctx: ToolContext, a: dict) -> str:
    loc = _session(ctx).locator(a['ref'])
    text = a['text']
    if a.get('slowly'):
        _act(ctx, 'Tippen', lambda: (loc.fill('') if a.get('clear', True) else None, loc.press_sequentially(text)))
    elif a.get('clear', True):
        _act(ctx, 'Eingabe', lambda: loc.fill(text))
    else:
        _act(ctx, 'Eingabe', lambda: (loc.focus(), _session(ctx).page.keyboard.insert_text(text)))
    if a.get('submit'):
        _act(ctx, 'Enter', lambda: loc.press('Enter'))
    return _after(ctx, f'Eingegeben in {a["ref"]}: {len(text)} Zeichen' + (' + Enter' if a.get('submit') else '') + '.',
                  a.get('snapshot', True))


def t_browser_select(ctx: ToolContext, a: dict) -> str:
    loc = _session(ctx).locator(a['ref'])
    values = [str(v) for v in a['values']]
    chosen: list = []
    _act(ctx, 'Auswahl', lambda: chosen.extend(loc.select_option(values) or []))
    return _after(ctx, f'Ausgewählt in {a["ref"]}: {", ".join(chosen) or "(nichts)"}.', a.get('snapshot', True))


def t_browser_press(ctx: ToolContext, a: dict) -> str:
    session = _session(ctx)
    key = a['key']
    if a.get('ref'):
        loc = session.locator(a['ref'])
        _act(ctx, f'Taste {key}', lambda: loc.press(key))
    else:
        session.ensure()
        _act(ctx, f'Taste {key}', lambda: session.page.keyboard.press(key))
    return _after(ctx, f'Taste {key} gedrückt.', a.get('snapshot', True))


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
        head = f'Screenshot S{session.shots} von {page.url}'
        # the image's head: URL, viewport, title
        vp = page.viewport_size or {}
        try:
            title = page.title()
        except Exception:
            title = ''
        head += f', Viewport {vp.get("width")}x{vp.get("height")}' + (f', Titel „{title}“' if title else '')
        ctx.images.append((str(path), head))
        shown = 'Das Bild folgt als nächste Nachricht.'
    else:
        shown = ('Bild wird nicht gezeigt (vision=false); Inhalt über browser_snapshot prüfen. '
                 'Datei für den Menschen gespeichert.')
    return (f'Screenshot S{session.shots} gespeichert: {path} ({size} Bytes). {shown}\n{session.describe()}'
            + (f'\n{layout}' if layout else ''))


def t_browser_wait(ctx: ToolContext, a: dict) -> str:
    session = _session(ctx)
    page = session.ensure()
    timeout = (a.get('timeout_s') or ctx.cfg.browser_timeout_s) * 1000
    done = []
    start = time.monotonic()
    if a.get('text'):
        _act(ctx, f'Warten auf Text {a["text"]!r}', lambda: page.get_by_text(a['text']).first.wait_for(state='visible', timeout=timeout))
        done.append(f'Text {a["text"]!r} sichtbar')
    if a.get('text_gone'):
        _act(ctx, f'Warten bis Text {a["text_gone"]!r} weg ist',
             lambda: page.get_by_text(a['text_gone']).first.wait_for(state='hidden', timeout=timeout))
        done.append(f'Text {a["text_gone"]!r} verschwunden')
    if a.get('selector'):
        _act(ctx, f'Warten auf {a["selector"]!r}', lambda: page.wait_for_selector(a['selector'], timeout=timeout))
        done.append(f'Selektor {a["selector"]!r} da')
    if a.get('url'):
        _act(ctx, f'Warten auf URL {a["url"]!r}', lambda: page.wait_for_url(a['url'], timeout=timeout))
        done.append(f'URL {page.url}')
    if a.get('load'):
        _act(ctx, 'Warten auf Ladezustand', lambda: page.wait_for_load_state(a['load'], timeout=timeout))
        done.append(f'Ladezustand {a["load"]}')
    if a.get('seconds'):
        page.wait_for_timeout(float(a['seconds']) * 1000)
        done.append(f'{a["seconds"]}s gewartet')
    if not done:
        raise ToolError('browser_wait: nichts angegeben; erlaubt: text, text_gone, selector, url, load '
                        '(load|domcontentloaded|networkidle) oder seconds')
    return _after(ctx, f'Erreicht nach {time.monotonic() - start:.1f}s: ' + '; '.join(done) + '.', a.get('snapshot', True))


def t_browser_console(ctx: ToolContext, a: dict) -> str:
    session = _session(ctx)
    if not session.running:
        return 'Browser noch nicht gestartet (browser_open zuerst).'
    events = session.events
    kinds = a.get('kinds')
    if kinds:
        events = [e for e in events if e['kind'] in kinds]
    session.reported = len(session.events)
    if not events:
        return f'Keine Konsolenfehler/-warnungen, Seitenfehler oder fehlgeschlagenen Anfragen. {session.describe()}'
    lines = '\n'.join(f'{e["n"]}. {_event_line(e)}' for e in events)
    return stored_head(ctx, f'{len(events)} Ereignisse ({session.describe()}):', _clean(ctx, lines), 'browser_console')


def t_browser_eval(ctx: ToolContext, a: dict) -> str:
    session = _session(ctx)
    page = session.ensure()
    expression = a['expression']
    holder: list[Any] = []
    target = session.locator(a['ref']) if a.get('ref') else None
    if target is not None:
        _act(ctx, 'JavaScript', lambda: holder.append(target.evaluate(expression)))
    else:
        _act(ctx, 'JavaScript', lambda: holder.append(page.evaluate(expression)))
    try:
        text = json.dumps(holder[0], ensure_ascii=False, indent=1, default=str)
    except (TypeError, ValueError):
        text = repr(holder[0])
    errors = session.new_events()
    return stored_head(ctx, 'Ergebnis (JSON):' + (f'\n{errors}' if errors else ''), _clean(ctx, text), 'browser_eval')
