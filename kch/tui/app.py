"""The kch TUI: full-screen prompt_toolkit application around the same ``Agent`` as ``kch chat``.

Stack and interaction rules follow Hermes-Agent's interactive CLI (``hermes_cli/cli_tui_mixin.py``,
``cli_tui_runtime_mixin.py``, ``cli_model_switch_mixin.py``; MIT, © 2025 Nous Research):
prompt_toolkit, a multiline TextArea with history and slash completion, Enter submits and
Ctrl+J / Alt+Enter insert a newline, overlays as bordered panels above the input (approval,
model picker, confirmations) with ↑/↓, 1–9, Enter and Esc, and the Ctrl+C priority
(close overlay → clear a draft → interrupt the running step → second press quits after asking).
kch keeps its own core: the agent runs in a worker thread and reports through a display-only
listener; the messages it sends are the same as headless, so prompts stay byte-identical.
"""
from __future__ import annotations

import ctypes
import json
import sys
import threading
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable, Optional

from prompt_toolkit.application import Application
from prompt_toolkit.data_structures import Point
from prompt_toolkit.filters import Condition
from prompt_toolkit.history import FileHistory, InMemoryHistory
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.layout import (ConditionalContainer, Float, FloatContainer, FormattedTextControl, HSplit, Layout,
                                   Window)
from prompt_toolkit.layout.dimension import Dimension
from prompt_toolkit.layout.menus import CompletionsMenu
from prompt_toolkit.styles import Style
from prompt_toolkit.widgets import TextArea

from .. import models as mp
from ..config import load_config
from ..sandbox import TTYApprover, deny_all
from ..tools import changed_files, git
from .commands import COMMANDS, HELP, SlashCompleter
from .panels import choice_panel
from .theme import MODE_BADGE, THEMES, styles
from .transcript import Transcript, diff_fragments

STYLE = Style.from_dict(styles('dark'))


def _set_async_exc(thread_id: int, exc) -> None:
    """Raise ``exc`` in another thread at its next bytecode (None clears a pending one)."""
    ctypes.pythonapi.PyThreadState_SetAsyncExc(ctypes.c_ulong(thread_id),
                                               ctypes.py_object(exc) if exc is not None else ctypes.c_void_p(None))


@dataclass
class Modal:
    kind: str                       # approval | confirm | picker | sessions | quit
    title: str
    body: list
    choices: list                   # values
    labels: Callable[[], list] | list
    on_done: Optional[Callable[[Optional[str]], None]] = None
    keys: dict = field(default_factory=dict)   # hotkey -> value
    hint: str = '↑/↓ oder 1–9 wählen · Enter bestätigen · Esc abbrechen'
    selected: int = 0
    state: dict = field(default_factory=dict)
    event: Optional[threading.Event] = None
    result: Optional[str] = None
    shown_at: float = 0.0

    def armed(self) -> bool:
        """Keys typed in the moment a dialog pops up belong to the input, not to the dialog."""
        return time.time() - self.shown_at >= 0.4


class TUIApprover(TTYApprover):
    """The approval model of the terminal (j = once, a = always for this command, N = no) as a
    dialog; the worker waits, the TUI stays usable."""

    def __init__(self, tui: 'KchTUI'):
        super().__init__()
        self.tui = tui

    def ask(self, command: str, reason: str) -> Optional[str]:
        answer = self.tui.ask_modal(Modal(
            'approval', 'Freigabe nötig', [command if command.startswith(('Werkzeug: ', 'Tool: ')) else f'$ {command}', '', reason],
            ['j', 'a', 'p', 'n'],
            ['Ja, einmal', 'Immer (diese Sitzung)', 'Immer in diesem Projekt (dauerhafte Regel)',
             'Nein (Modell arbeitet ohne weiter)'],
            keys={'j': 'j', 'y': 'j', 'a': 'a', 'p': 'p', 'n': 'n'},
            hint='j einmal · a Sitzung · p Projekt · n nein · Esc/Strg-C = nein'))
        return answer or 'n'


class KchTUI:
    def __init__(self, args, *, model_factory: Optional[Callable] = None, health_fn: Optional[Callable] = None,
                 input=None, output=None):
        self.args = args
        self.model_factory = model_factory
        self.health_fn = health_fn or mp.check_health
        self.transcript = Transcript()
        self.lock = threading.RLock()
        self.modal: Optional[Modal] = None
        self.modal_queue: list[Modal] = []
        self.viewer: Optional[tuple[str, list]] = None
        self.viewer_scroll = 0
        self.scroll_back = 0
        self.show_reasoning = False
        self.agent = None
        self.model = None
        self.cfg = None
        self.repo: Optional[Path] = None
        self.health: dict[str, Any] = {}
        self.profiles: list = []
        self.switching = False       # a /model check/switch is under way
        self._lines = 0
        self.busy = ''               # '' idle, else what runs
        self.worker: Optional[threading.Thread] = None
        self.worker_id = 0
        self.phase = ''              # model | tool | '' (what Ctrl+C would interrupt)
        self.interrupt_requested = False
        self.pending: list[str] = []
        self.last_ctrl_c = 0.0
        self.last_result = None
        self.status = ''
        self.branch = ''
        self.ctx_tokens: Optional[int] = None
        self.ctx_measured = False
        self.exiting = False
        self.mode_choice: Optional[str] = None  # chosen with Shift-Tab / /mode; wins over the config's mode
        self.effort_choice: Optional[str] = None  # chosen with /effort; also for the next session (/new, /model)
        self.grant_texts: dict[str, str] = {}   # expanded template -> the part that counts for permissions
        self._build(input, output)

    # ---- layout -------------------------------------------------------------------------------
    def _build(self, input, output) -> None:
        history = InMemoryHistory()
        self.theme = 'dark'
        try:
            base = load_config(getattr(self.args, 'config', None), {'state_dir': getattr(self.args, 'state_dir', None)})
            self.theme = base.theme
            hist_path = base.runs_dir().parent / 'tui-history'
            hist_path.parent.mkdir(parents=True, exist_ok=True)
            history = FileHistory(str(hist_path))
        except (ValueError, OSError):
            pass
        self.input = TextArea(multiline=True, wrap_lines=True, prompt=[('class:prompt', '› ')], history=history,
                              completer=SlashCompleter(self._arg_completions, lambda: str(self.repo or Path.cwd()),
                                                       self._template_commands),
                              complete_while_typing=True, focus_on_click=True,
                              height=lambda: Dimension.exact(min(8, max(1, self.input.document.line_count))))
        self.transcript_control = FormattedTextControl(self._transcript_fragments, focusable=False, show_cursor=False,
                                                       get_cursor_position=self._transcript_cursor)
        # preferred=1: dialogs above the input get their full height first, the conversation the rest
        self.transcript_window = Window(self.transcript_control, wrap_lines=True, always_hide_cursor=True,
                                        height=Dimension(min=1, preferred=1))
        modal_window = ConditionalContainer(Window(FormattedTextControl(self._modal_fragments), dont_extend_height=True),
                                            filter=Condition(lambda: self.modal is not None))
        body = HSplit([
            Window(FormattedTextControl(self._header_fragments), height=1, style='class:header'),
            Window(height=1),
            self.transcript_window,
            modal_window,
            Window(height=1, char='─', style='class:rule'),
            self.input,
            Window(height=1, char='─', style='class:rule'),
            Window(FormattedTextControl(self._status_fragments), height=1),
            Window(FormattedTextControl(self._footer_fragments), height=1, style='class:footer'),
        ])
        root = FloatContainer(body, floats=[Float(xcursor=True, ycursor=True,
                                                  content=CompletionsMenu(max_height=10, scroll_offset=1))])
        self.app = Application(layout=Layout(root, focused_element=self.input), key_bindings=self._bindings(),
                               style=Style.from_dict(styles(self.theme)), full_screen=True, mouse_support=False, input=input, output=output,
                               refresh_interval=0.5)

    def _size(self) -> tuple[int, int]:
        try:
            size = self.app.output.get_size()
            return size.columns, size.rows
        except Exception:
            return 100, 30

    def invalidate(self) -> None:
        try:
            self.app.invalidate()
        except Exception:
            pass

    # ---- fragments ----------------------------------------------------------------------------
    def _profile(self) -> Optional[mp.Profile]:
        return mp.find(self.profiles, self.cfg.profile) if self.cfg is not None else None

    def _header_fragments(self):
        cols, _rows = self._size()
        left = [('class:header-brand', ' kch ')]
        if self.repo is None:
            return left + [('class:header-key', ' kein Projekt gewählt'), ('class:header', ' ' * max(0, cols - 25))]
        shadow = self.agent is not None and self.agent.ws.shadow
        left += [('class:header-value', f' {self.repo.name}'),
                 ('class:header-key', '  ⎇ '), ('class:header-value', 'ohne Git' if shadow else (self.branch or '?'))]
        tail: list = []
        right: list = []
        if self.cfg is not None:
            name = self.cfg.profile or mp.STANDARD
            left += [('class:header-key', '  ◆ '),
                     ('class:header-value', name if self.cfg.profile else f'{name} ({self.cfg.model})')]
            health = self.health.get(name)
            if health is not None:
                if health.checkpoint_ok is False:
                    tail.append(('class:header-bad', f'  ⚠ geladen: {health.checkpoint}'))
                elif not health.reachable:
                    tail.append(('class:header-bad', '  ⚠ nicht erreichbar'))
                elif health.model_present is False:
                    tail.append(('class:header-bad', '  ⚠ Modell fehlt'))
                elif health.checkpoint:
                    tail.append(('class:header-key', f'  [{health.checkpoint}]'))
                elif any('gleicher Dienst' in n for n in health.notes):
                    tail.append(('class:header-warn', '  [gleicher Dienst – Checkpoint unbekannt]'))
            if self.agent is not None and not self.agent.shell.use_bwrap:
                tail.append(('class:header-warn', '  ⚠ ohne Sandbox'))
            window = self.agent.cfg.context_window if self.agent is not None else self.cfg.context_window
            used = self.ctx_tokens or 0
            high = self.agent is not None and used >= self.agent.cfg.trigger_tokens
            filled = min(10, round(10 * used / window)) if window else 0
            right = [('class:header-key', 'ctx '), ('class:ctx-high' if high else 'class:ctx-used', '▰' * filled),
                     ('class:ctx-free', '▱' * (10 - filled)),
                     ('class:header-warn' if high else 'class:header-value',
                      f' {"" if self.ctx_measured else "~"}{mp.k(self.ctx_tokens) if self.ctx_tokens is not None else "0"}'
                      f'/{mp.k(window)} ')]
        width = sum(len(t) for _s, t, *_ in left + tail + right)
        return left + tail + [('class:header', ' ' * max(1, cols - width))] + right

    def _footer_fragments(self):
        keys = [('/help', 'Befehle'), ('Shift-Tab', 'Modus'), ('Strg-O', 'Denken'), ('Strg-J', 'Zeile'),
                ('Strg-C', 'Abbruch'), ('Strg-D', 'Ende')]
        out = [('class:footer', ' ')]
        for i, (key, what) in enumerate(keys):
            out += [('class:footer', ' · ' if i else ''), ('class:footer-key', key), ('class:footer', f' {what}')]
        return out

    def _mode_fragments(self) -> list:
        style, label = MODE_BADGE.get(self.current_mode(), ('mode-auto', self.current_mode()))
        return [(f'class:{style}', f' {label}'), ('class:status', '  (Shift-Tab)')]

    def current_effort(self) -> str:
        if self.agent is not None:
            return self.agent.next_effort
        return self.effort_choice or (self.cfg.reasoning_effort if self.cfg is not None else 'xhigh')

    def _effort_fragments(self) -> list:
        from ..config import effort_note
        agent = self.agent
        level = self.current_effort()
        cfg = agent.cfg if agent is not None else self.cfg
        unsent = effort_note(cfg, level) if cfg is not None else ''
        if agent is not None and agent.effort != level:  # the change waits for the next task
            return [('class:status', f'Denken {agent.effort}→{level}{unsent}  ')]
        return [('class:status', f'Denken {level}{unsent}  ')]

    def set_effort(self, level: str) -> None:
        if self.agent is not None:
            try:
                self.agent.set_effort(level)
            except ValueError as err:
                self._note('warn', str(err))
                return
            level = self.agent.next_effort
            if not self.busy:
                self.agent.effort = level  # between two tasks: the next task starts with it
        else:
            from ..config import effort_levels, Config
            allowed = effort_levels(self.cfg or Config())
            if level not in allowed:
                self._note('warn', f'Denkstufe {level!r} unbekannt; erlaubt: {", ".join(allowed)}')
                return
        self.effort_choice = level
        self._note('info', f'Denkstufe: {level}' + (' – gilt ab dem nächsten Auftrag' if self.busy else ''))

    def _status_fragments(self):
        cols, _rows = self._size()
        if self.busy:
            spin = '⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏'[int(time.time() * 8) % 10]
            text = f' {spin} {self.status or self.busy}'
            if self.pending:
                text += f'  · {len(self.pending)} Eingabe(n) warten'
            left = [('class:status-busy', text)]
        else:
            left = [('class:status', ' ' + (self.status or (self.last_result.status.replace('_', ' ')
                                                            if self.last_result is not None else 'bereit')))]
        right = self._facts_fragments() + self._effort_fragments()
        mode = self._mode_fragments()
        width = sum(len(t) for _s, t, *_ in left + mode + right)
        return left + [('class:status', ' ' * max(1, cols - width - 1))] + right + mode

    def _facts_fragments(self) -> list:
        agent = self.agent
        if agent is None:
            return []
        try:
            procs = sum(1 for p in list(agent.ctx.procs.procs.values()) if p.state().startswith(('läuft', 'running')))
        except Exception:  # the worker changed the table meanwhile: shown on the next frame
            procs = 0
        out = []
        if agent.facts.tests:
            last = agent.facts.tests[-1]
            out.append(('class:tool-ok' if last.exit_code == 0 else 'class:tool-bad',
                        'Tests grün' if last.exit_code == 0 else 'Tests rot'))
            out.append(('class:status', ' · '))
        tokens = f'↑{mp.k(agent.facts.prompt_tokens)} ↓{mp.k(agent.facts.completion_tokens)}'
        out.append(('class:status', tokens))
        cost = agent.cost()
        if cost is not None:
            out.append(('class:status', f' · {cost}'))
        if procs:
            out.append(('class:status', f' · {procs} Prozess{"e" if procs > 1 else ""}'))
        if agent.shell.grants:
            out.append(('class:status', ' · Erlaubnis ' + ', '.join(agent.shell.grants)))
        out.append(('class:status', '  '))
        return out

    def _transcript_fragments(self):
        with self.lock:
            if self.viewer is not None:
                title, frags = self.viewer
                frags = [('class:viewer-title', f' {title}  (Esc schließt, Bild↑/↓ blättert) '), ('', '\n')] + list(frags)
                self._lines = sum(text.count('\n') for _style, text, *_ in frags)
                return frags
            from .transcript import render
            frags = render(self.transcript.blocks, self.show_reasoning, self._size()[0])
            self._lines = sum(text.count('\n') for _style, text, *_ in frags)
            return frags

    def _line_count(self) -> int:
        return self._lines

    def _transcript_cursor(self) -> Point:
        lines = self._line_count()
        if self.viewer is not None:
            return Point(0, max(0, min(self.viewer_scroll, lines)))
        return Point(0, max(0, lines - self.scroll_back))

    def _modal_fragments(self):
        modal = self.modal
        if modal is None:
            return []
        cols, rows = self._size()
        labels = modal.labels() if callable(modal.labels) else modal.labels
        return choice_panel(modal.title, modal.body, labels, modal.selected, modal.hint, modal.state, cols, rows)

    # ---- modals -------------------------------------------------------------------------------
    def show_modal(self, modal: Modal) -> None:
        with self.lock:
            modal.shown_at = time.time()
            if self.modal is None:
                self.modal = modal
            else:
                self.modal_queue.append(modal)
        self.invalidate()

    def ask_modal(self, modal: Modal) -> Optional[str]:
        """From the worker thread: wait for the human's choice; the UI stays live."""
        modal.event = threading.Event()
        self.show_modal(modal)
        while not modal.event.wait(0.1):
            if self.exiting:
                return None
        return modal.result

    def close_modal(self, value: Optional[str]) -> None:
        with self.lock:
            modal, self.modal = self.modal, None
            if self.modal_queue:
                self.modal = self.modal_queue.pop(0)
                self.modal.shown_at = time.time()
        if modal is None:
            return
        modal.result = value
        if modal.event is not None:
            modal.event.set()
        if modal.on_done is not None:
            modal.on_done(value)
        self.invalidate()

    # ---- key bindings -------------------------------------------------------------------------
    def _bindings(self) -> KeyBindings:
        kb = KeyBindings()
        modal = Condition(lambda: self.modal is not None)
        viewer = Condition(lambda: self.viewer is not None and self.modal is None)

        @kb.add('enter', filter=~modal)
        def _enter(event):
            buf = self.input.buffer
            if buf.complete_state and buf.complete_state.current_completion:
                buf.apply_completion(buf.complete_state.current_completion)
                if not buf.text.startswith('/'):
                    return  # an @path: the task text goes on
            text = buf.text
            if text.strip():
                buf.append_to_history()
            buf.reset()
            self.submit(text)

        @kb.add('c-j', filter=~modal)
        @kb.add('escape', 'enter', filter=~modal)
        def _newline(event):
            self.input.buffer.insert_text('\n')

        @kb.add('c-c')
        def _ctrl_c(event):
            self.ctrl_c()

        @kb.add('c-d')
        def _ctrl_d(event):
            if self.modal is not None:
                self.close_modal(None)
            elif not self.input.buffer.text:
                self.request_exit()

        @kb.add('s-tab', filter=~modal)
        def _cycle_mode(event):
            self.cycle_mode()

        @kb.add('c-o')
        def _toggle(event):
            self.show_reasoning = not self.show_reasoning

        @kb.add('pageup')
        def _pgup(event):
            self._scroll(-1)

        @kb.add('pagedown')
        def _pgdn(event):
            self._scroll(1)

        @kb.add('escape', filter=viewer, eager=True)
        def _close_viewer(event):
            self.viewer = None

        @kb.add('up', filter=modal)
        def _up(event):
            self.modal.selected = (self.modal.selected - 1) % max(1, len(self.modal.choices))

        @kb.add('down', filter=modal)
        def _down(event):
            self.modal.selected = (self.modal.selected + 1) % max(1, len(self.modal.choices))

        armed = Condition(lambda: self.modal is not None and self.modal.armed())

        @kb.add('enter', filter=armed)
        def _choose(event):
            self.close_modal(self.modal.choices[self.modal.selected] if self.modal.choices else None)

        @kb.add('escape', filter=modal, eager=True)
        def _cancel(event):
            self.close_modal(None)

        for i in range(10):
            def _digit(event, i=i):
                index = 9 if i == 0 else i - 1
                if index < len(self.modal.choices):
                    self.close_modal(self.modal.choices[index])
            kb.add(str(i), filter=armed)(_digit)

        @kb.add('enter', filter=modal & ~armed)
        @kb.add('<any>', filter=modal)
        def _hotkey(event):
            key = event.data.lower()
            if self.modal.armed() and key in self.modal.keys:
                self.close_modal(self.modal.keys[key])
        return kb

    def _scroll(self, direction: int) -> None:
        _cols, rows = self._size()
        page = max(3, rows - 8)
        lines = self._line_count()
        if self.viewer is not None:
            self.viewer_scroll = max(0, min(lines, self.viewer_scroll + direction * page))
        else:
            self.scroll_back = max(0, min(lines, self.scroll_back - direction * page))

    # ---- permission mode (Shift-Tab, /mode) ----------------------------------------------------
    def current_mode(self) -> str:
        if self.agent is not None:
            return self.agent.permissions.mode
        return self.mode_choice or (self.cfg.mode if self.cfg is not None else 'auto')

    def set_mode(self, mode: str) -> None:
        from ..permissions import LABELS
        if self.agent is not None:
            self.agent.permissions.set_mode(mode)
        self.mode_choice = mode  # also the mode of the next session (/new, /model)
        self._note('info', f'Modus: {LABELS[mode]}' + (' – gilt ab dem nächsten Schritt' if self.busy else ''))

    def cycle_mode(self) -> None:
        from ..permissions import CYCLE
        mode = self.current_mode()
        self.set_mode(CYCLE[(CYCLE.index(mode) + 1) % len(CYCLE)] if mode in CYCLE else 'auto')

    def ctrl_c(self) -> None:
        now = time.time()
        if self.modal is not None:
            self.close_modal(None)  # an open approval counts as "no"
            return
        if self.viewer is not None:
            self.viewer = None
            return
        if self.input.buffer.text:
            self.input.buffer.reset()
            return
        if self.busy:
            if now - self.last_ctrl_c < 2.0:
                self.confirm_exit()
                return
            self.last_ctrl_c = now
            self.interrupt()
            return
        self.confirm_exit()

    def confirm_exit(self) -> None:
        self.show_modal(Modal('quit', 'kch beenden?', ['Laufende Prozesse und der Browser der Sitzung werden beendet; '
                                                        'die Sitzung bleibt gespeichert (/resume, kch resume last).'],
                              ['n', 'j'], ['Nein, weiter', 'Ja, beenden'], keys={'j': 'j', 'y': 'j', 'n': 'n'},
                              on_done=lambda v: self.request_exit(force=True) if v == 'j' else None,
                              hint='j beenden · n/Esc weiter'))

    def request_exit(self, force: bool = False) -> None:
        if self.busy and not force:
            self.confirm_exit()
            return
        self.exiting = True
        if self.busy:
            self.interrupt()
        try:
            self.app.exit()
        except Exception:
            pass

    # ---- interrupt: only the running step ----------------------------------------------------
    def interrupt(self) -> None:
        """Model step: the request in flight is ended (the task stops, a follow-up continues it).
        Tool step: KeyboardInterrupt in the worker – a shell command ends, the task goes on, as with
        Ctrl-C in ``kch chat``; another tool (MCP, browser, web) ends the task once it returns.
        Between steps: delivered at the next step boundary."""
        with self.lock:
            self.interrupt_requested = True
            phase = self.phase
            if phase == 'model' and self.model is not None and hasattr(self.model, 'abort'):
                self.model.abort()
            elif phase == 'tool' and self.worker is not None and self.worker.ident:
                self.interrupt_requested = False
                _set_async_exc(self.worker.ident, KeyboardInterrupt)
        self.status = 'Strg-C: Schritt wird abgebrochen …'
        self._note('info', 'Strg-C: laufender Schritt wird abgebrochen (zweimal schnell: beenden).')

    def _boundary(self, phase: str) -> None:
        """Worker thread, at a step boundary (listener)."""
        with self.lock:
            if self.phase == 'tool' and phase != 'tool' and self.worker is not None:
                _set_async_exc(self.worker.ident, None)  # a Ctrl-C that came too late for the command
            self.phase = phase
            if phase in ('model', 'tool') and self.interrupt_requested:
                self.interrupt_requested = False
                self.phase = ''
                raise KeyboardInterrupt

    # ---- agent events (worker thread) ---------------------------------------------------------
    def _note(self, kind: str, text: str) -> None:
        with self.lock:
            self.transcript.add(kind, text)
        self.invalidate()

    def on_delta(self, kind: str, piece: str) -> None:
        with self.lock:
            if kind in ('reasoning', 'content'):
                self.transcript.stream(kind, piece)
            elif kind == 'tool':
                self.status = f'Modell schreibt Aufruf {piece} …'
        self.invalidate()

    def on_event(self, kind: str, data: dict) -> None:
        if kind == 'model_start':
            self._boundary('model')
            with self.lock:
                self.transcript.start_step()
                self.status = f'Schritt {data.get("step")} · Modell antwortet … (Strg-C bricht ab)'
        elif kind == 'reply':
            self._boundary('')
            with self.lock:
                self.transcript.finish_step(data.get('reasoning') or '', data.get('content') or '')
            self._measure()
        elif kind == 'tool_call':
            self._boundary('tool')
            with self.lock:
                self.transcript.add('tool', name=data.get('name', ''), args=data.get('arguments') or '',
                                    call_id=data.get('id', ''))
                self.status = f'● {data.get("name")} läuft … (Strg-C bricht nur diesen Schritt ab)'
        elif kind == 'tool_result':
            self._boundary('')
            with self.lock:
                block = self.transcript.tool(data.get('id', ''))
                if block is None:
                    block = self.transcript.add('tool', name=data.get('name', ''), call_id=data.get('id', ''))
                block.result = data.get('text') or ''
            self._measure()
        elif kind == 'interrupted':
            self._boundary('')  # Ctrl-C ended the task (also from a non-shell tool): nothing left to interrupt
        elif kind == 'shell_progress':
            minutes, seconds = divmod(int(data.get('seconds') or 0), 60)
            self.status = (f'läuft seit {minutes} min {seconds} s: {str(data.get("command"))[:60]}'
                           + (f' – {data.get("last")}' if data.get('last') else '') + ' (Strg-C beendet nur diesen Befehl)')
        elif kind == 'say':
            text = str(data.get('text') or '')
            if text.startswith('[') and '] ~' in text[:16]:
                return  # the step line of kch chat; the TUI shows the step itself
            if text.startswith(('WARNUNG: Shell läuft ohne Sandbox', 'WARNING: shell runs without the sandbox')):
                return  # the header says it (⚠ ohne Sandbox)
            self._note('warn' if text.startswith(('WARNUNG', 'ACHTUNG', 'WARNING', 'ATTENTION')) else 'info', text.strip())
            return
        self.invalidate()

    def _measure(self) -> None:
        agent = self.agent
        if agent is None:
            return
        try:
            self.ctx_tokens = agent.meter.tokens(agent.messages)
            self.ctx_measured = agent.meter.anchor_tokens is not None
        except Exception:
            pass

    # ---- profiles / health --------------------------------------------------------------------
    def _standard_cfg(self):
        return load_config(getattr(self.args, 'config', None), {'profile': mp.STANDARD},
                           repo=self.repo)

    def refresh_profiles(self) -> None:
        cfg = self.cfg or load_config(getattr(self.args, 'config', None))
        try:
            standard = self._standard_cfg()
        except (ValueError, OSError):
            standard = cfg
        self.profiles = mp.profiles(cfg.models, standard)

    def check(self, name: str, wait: bool = False) -> None:
        prof = mp.find(self.profiles, name)
        if prof is None:
            return

        def run():
            result = self.health_fn(prof, self.profiles)
            self.health[prof.name] = result
            self.invalidate()
        if wait:
            run()
        else:
            threading.Thread(target=run, daemon=True).start()

    # ---- sessions -----------------------------------------------------------------------------
    def _overrides(self, keep_endpoint: bool = True) -> dict:
        from ..cli import _overrides
        out = _overrides(self.args)
        if not keep_endpoint:
            for key in ('base_url', 'model', 'context_window', 'profile'):
                out.pop(key, None)
        return out

    def _make_model(self, cfg):
        if self.model_factory is not None:
            return self.model_factory(cfg, self.on_delta)
        from ..model import OpenAIChatModel
        return OpenAIChatModel(cfg, stream=cfg.stream != 'off', on_delta=self.on_delta)

    def _approver(self, cfg):
        return deny_all if cfg.approval == 'deny' else TUIApprover(self)  # "Alles erlaubt" is a mode, sudo still asks

    def _confirm(self, cfg):
        if cfg.approval == 'yes':
            return lambda _t: True
        if cfg.approval == 'deny':
            return lambda _t: False
        return lambda text: self.ask_modal(Modal('confirm', 'Bestätigung', [text], ['j', 'n'], ['Ja', 'Nein'],
                                                 keys={'j': 'j', 'y': 'j', 'n': 'n'})) == 'j'

    def open_session(self, cfg=None, resume: Optional[Path] = None, label: str = '') -> None:
        """Close the current session, start a new one (or resume one) in the worker thread."""
        with self.lock:  # check and claim at once: two quick /model or /new never start two sessions
            if self.busy:
                self._note('warn', 'Erst den laufenden Auftrag beenden (Strg-C), dann wechseln.')
                return
            self.busy = 'Sitzung wird gestartet …'
        old = self.agent
        self.agent = None
        self.last_result = None
        self.ctx_tokens, self.ctx_measured = None, False

        def work():
            from ..agent import Agent
            if old is not None:
                old.close()
            nonlocal cfg
            if resume is not None:
                stored = json.loads((resume / 'session.json').read_text(encoding='utf-8'))
                self.repo = Path(stored['repo'])
                cfg = load_config(getattr(self.args, 'config', None), self._overrides(keep_endpoint=False),
                                  repo=self.repo, session_profile=stored.get('profile', ''))
            self.cfg = cfg
            self.refresh_profiles()
            name = cfg.profile or mp.STANDARD
            prof = mp.find(self.profiles, name)
            if prof is not None:
                probe = replace(prof, base_url=cfg.base_url, model=cfg.model, context_window=cfg.context_window,
                                api_key=cfg.api_key, headers=dict(cfg.headers))
                self.health[name] = self.health_fn(probe, self.profiles)
                health = self.health[name]
                if not health.reachable or health.model_present is False or health.checkpoint_ok is False:
                    self._note('warn', f'Modell {name}: {mp.describe(prof, health)}'
                               + (f'\n{health.hint}' if health.hint else ''))
                elif health.notes:
                    self._note('warn', f'Modell {name}: ' + ' · '.join(health.notes))
            else:
                health = None
            run_cfg, window_note = mp.served_window(cfg, health)
            self.model = self._make_model(run_cfg)
            kwargs = dict(approver=self._approver(run_cfg), confirm=self._confirm(run_cfg), listener=self.on_event)
            if resume is not None:
                agent = Agent.resume(run_cfg, self.model, resume, **kwargs)
                with self.lock:
                    self._replay(agent)
            else:
                agent = Agent(run_cfg, self.model, self.repo, **kwargs)
            agent.shell.detach_terminal = True  # the TUI owns the terminal (sudo must not read it)
            if self.mode_choice:
                agent.permissions.set_mode(self.mode_choice)
                agent.permissions.changed = False  # the next task message names it
            if self.effort_choice:
                try:
                    agent.set_effort(self.effort_choice)
                    agent.effort = agent.next_effort  # no task runs yet
                except ValueError:
                    self.effort_choice = None  # the new profile does not know it: its own
            if window_note:
                agent.window_note = window_note
                self._note('warn', window_note)
            self.agent = agent
            self._measure()
            self._refresh_branch()
            self._note('rule', (label or ('Sitzung fortgesetzt' if resume else 'Neue Sitzung'))
                       + f' · Profil {name} · {cfg.model} · Lauf {agent.run_dir.name}')
        self._in_worker('Sitzung wird gestartet …', work)

    def _replay(self, agent) -> None:
        """A resumed session shows its stored conversation (user tasks, replies, tool calls)."""
        tasks = list(agent.tasks)
        for msg in agent.messages[1:]:
            role = msg.get('role')
            content = msg.get('content') if isinstance(msg.get('content'), str) else ''
            if role == 'user':
                # only the human's tasks (not kch's own turns: nudges, boundary, correction, notes turn)
                task = next((t for t in tasks if t.strip() and t.strip() in content), None)
                if task is not None:
                    tasks.remove(task)
                    self.transcript.add('user', task)
            elif role == 'assistant':
                if msg.get('reasoning_content'):
                    self.transcript.add('reasoning', msg['reasoning_content'])
                if content.strip():
                    self.transcript.add('assistant', content)
                for call in msg.get('tool_calls') or []:
                    self.transcript.add('tool', name=call['function']['name'], args=call['function']['arguments'],
                                        call_id=call['id'])
            elif role == 'tool':
                block = self.transcript.tool(msg.get('tool_call_id', ''))
                if block is not None:
                    block.result = content

    def _refresh_branch(self) -> None:
        if self.agent is not None:
            self.branch = ('' if self.agent.ws.shadow else
                           git(self.agent.ws, 'rev-parse', '--abbrev-ref', 'HEAD').stdout.strip())

    def _in_worker(self, label: str, work: Callable[[], None]) -> None:
        with self.lock:
            self.busy = label
            self.status = label

        def run():
            try:
                work()
            except KeyboardInterrupt:
                self._note('info', 'Abgebrochen.')
            except Exception as err:  # never a traceback on the screen: the reason, the session stays
                self._note('error', f'{type(err).__name__}: {err}')
            finally:
                with self.lock:
                    if self.phase == 'tool' and self.worker is not None:
                        _set_async_exc(self.worker.ident, None)
                    self.phase = ''
                    self.interrupt_requested = False
                    # a waiting input goes on without a moment of "idle" (no second ask on the same agent)
                    nxt = self.pending.pop(0) if self.pending and not self.exiting and self.agent is not None else None
                    if nxt is None:
                        self.busy = ''
                    self.status = ''
                self.invalidate()
                if nxt is not None:
                    self.start_task(nxt)
        self.worker = threading.Thread(target=run, daemon=True, name='kch-agent')
        self.worker.start()
        self.invalidate()

    def run_task(self, text: str, shown: Optional[str] = None) -> None:
        agent = self.agent
        self.scroll_back = 0
        with self.lock:
            self.transcript.add('user', shown or text)

        def work():
            health = self.fresh_health()
            if health is not None and (health.checkpoint_ok is False or health.model_present is False):
                prof = self._profile()
                self._note('error', f'Auftrag nicht gesendet – {mp.describe(prof, health) if prof else health.summary}. '
                           + (health.hint or 'Anderes Profil wählen (/model).')
                           + ' Der Text bleibt im Verlauf (↑).')
                return
            try:
                result = agent.ask(text, self.grant_texts.pop(text, None))
            finally:
                with self.lock:
                    self.phase = ''
            self.last_result = result
            with self.lock:
                self.transcript.add('report', result.report, data={'status': result.status, 'compact': True})
            self._measure()
            self._refresh_branch()
        self._in_worker('Auftrag läuft …', work)

    # ---- input --------------------------------------------------------------------------------
    def submit(self, text: str) -> None:
        text = text.strip()
        if not text:
            return
        if text.startswith('/'):
            self.command(text)
            self.invalidate()
            return
        if self.agent is None:
            if self.busy:
                self.pending.append(text)
                return
            path = Path(text).expanduser()
            if path.is_dir():
                self.start_in(path)
            else:
                self._note('warn', 'Noch keine Sitzung: Projektordner wählen (Pfad eingeben) oder /resume.')
            return
        self.submit_task(text)

    def submit_task(self, text: str, shown: Optional[str] = None) -> None:
        with self.lock:
            if self.busy:
                self.pending.append(text)
                queued = True
            else:
                queued = False
        if queued:
            self._note('info', 'Eingabe gemerkt – wird nach dem laufenden Auftrag gesendet (Strg-C bricht den Schritt ab).')
            return
        self.start_task(text, shown)

    def start_task(self, text: str, shown: Optional[str] = None) -> None:
        if text.startswith('@') and len(text.split()) == 1:
            try:
                text = Path(text[1:]).expanduser().read_text(encoding='utf-8')
            except OSError as err:
                self._note('error', f'Datei nicht lesbar: {err}')
                with self.lock:
                    self.busy = ''
                return
        self.run_task(text, shown)

    def fresh_health(self):
        """The active profile's endpoint now (one GET): a checkpoint switched since the session began is
        seen before the next task, never sent to under the old name."""
        if self.agent is None or self.cfg is None:
            return None
        prof = self._profile()
        if prof is None:
            return None
        cfg = self.agent.cfg
        probe = replace(prof, base_url=cfg.base_url, model=cfg.model, context_window=self.cfg.context_window,
                        api_key=cfg.api_key, headers=dict(cfg.headers))
        health = self.health_fn(probe, self.profiles)
        self.health[prof.name] = health
        self.invalidate()
        return health

    def start_in(self, path: Path) -> None:
        repo = path.resolve()
        if not repo.is_dir():
            self._note('warn', f'{repo} ist kein Ordner – anderen wählen.')
            return
        if git_toplevel(repo) is None and repo in (Path.home().resolve(), Path('/')):
            self._note('warn', f'{repo} ist das Home-Verzeichnis bzw. / – einen Projektordner wählen.')
            return
        self.repo = git_toplevel(repo) or repo  # without Git: the folder itself (shadow copy)
        try:
            cfg = load_config(getattr(self.args, 'config', None), self._overrides(), repo=self.repo)
        except (ValueError, OSError) as err:
            self._note('error', f'Konfigurationsfehler: {err}')
            return
        self.open_session(cfg)

    def _template_commands(self) -> dict:
        from ..mentions import load_commands
        try:
            return {name: f'{c.description} ({c.source if c.source == "eingebaut" else "Vorlage"})'
                    for name, c in load_commands(self.repo).items()}
        except OSError:
            return {}

    def _arg_completions(self, command: str):
        if command == '/model':
            return [(p.name, p.label) for p in self.profiles]
        if command == '/resume':
            return [(run.name, title) for run, title in recent_sessions(self._runs_dir())[:20]]
        if command == '/effort':
            from ..config import effort_levels, Config
            return [(level, 'Denkstufe') for level in effort_levels(self.cfg or Config())]
        return []

    def _runs_dir(self) -> Path:
        cfg = self.cfg or load_config(getattr(self.args, 'config', None), self._overrides(keep_endpoint=False))
        return cfg.runs_dir()

    def command(self, text: str) -> None:
        name, _, arg = text.partition(' ')
        name, arg = name.lower(), arg.strip()
        agent = self.agent
        if name in ('/exit', '/quit', '/q'):
            self.request_exit()
        elif name == '/help':
            self.view('Hilfe', [('', HELP)])
        elif name == '/model':
            if arg:
                self.choose_profile(arg)
            else:
                self.open_model_picker()
        elif name == '/models':
            self.refresh_profiles()
            self.view('Modellprofile', [('', 'prüfe …\n')])

            def collect():  # health checks never block the UI thread
                for prof in self.profiles:
                    self.check(prof.name, wait=True)
                active = (self.cfg.profile or mp.STANDARD) if self.cfg else ''
                lines = [f'{"*" if active == p.name else " "} {p.name}: {p.label}\n'
                         f'    {p.model} · ctx {mp.k(p.context_window)} · {p.base_url}\n'
                         f'    {mp.describe(p, self.health.get(p.name))}\n' for p in self.profiles]
                with self.lock:
                    if self.viewer is not None and self.viewer[0] == 'Modellprofile':
                        self.viewer = ('Modellprofile', [('', ''.join(lines))])
                self.invalidate()
            threading.Thread(target=collect, daemon=True).start()
        elif name == '/resume':
            self.open_session_picker(arg)
        elif name == '/clear':
            with self.lock:
                self.transcript.blocks.clear()
        elif name == '/mode':
            from ..permissions import LABELS, MODES
            names = {**{m: m for m in MODES}, **{v.lower(): k for k, v in LABELS.items()}, 'fragen': 'ask',
                     'auto-bearbeiten': 'auto', 'alles': 'all', 'alles erlaubt': 'all', 'yolo': 'all'}
            if not arg:
                self._note('info', f'Modus: {LABELS[self.current_mode()]} – Shift-Tab wechselt (Fragen → '
                           'Auto-Bearbeiten → Plan → Alles erlaubt); /mode ask|auto|plan|all')
            elif arg.lower() in names:
                self.set_mode(names[arg.lower()])
            else:
                self._note('warn', f'Modus {arg!r} unbekannt; erlaubt: ask, auto, plan, all')
        elif name == '/effort':
            if not arg:
                from ..config import effort_levels, Config
                self._note('info', f'Denkstufe: {self.current_effort()} – /effort '
                           f'{" | ".join(effort_levels(self.cfg or Config()))} (gilt ab dem nächsten Auftrag; dauerhaft: '
                           'reasoning_effort = "…" im Profil)')
            else:
                self.set_effort(arg.lower())
        elif name == '/theme':
            if arg not in THEMES:
                self._note('info', f'Theme: {self.theme} – /theme {" | ".join(THEMES)} (dauerhaft: theme = "…" in der Konfiguration)')
            else:
                self.theme = arg
                self.app.style = Style.from_dict(styles(arg))
                self._note('info', f'Theme: {arg}')
        elif name == '/permissions':
            if agent is None:
                self._note('info', f'Modus: {self.current_mode()} (noch keine Sitzung)')
            else:
                self.view('Berechtigungen', [('', agent.permissions.describe().replace(' · ', '\n') + '\n\n'
                                              'Regeln: [kch.permissions] allow/ask/deny in ~/.config/kch/config.toml; '
                                              '„p“ in einer Freigabe speichert eine Projektregel '
                                              f'({agent.permissions.store}).\n')])
        elif name == '/reasoning':
            self.show_reasoning = not self.show_reasoning
        elif name in ('/approve', '/deny'):
            if self.modal is not None and self.modal.kind == 'approval':
                self.close_modal('j' if name == '/approve' else 'n')
            else:
                self._note('info', 'Keine offene Freigabe.')
        elif agent is None:
            self._note('warn', f'{name}: noch keine Sitzung (Repository wählen oder /resume).')
        elif name == '/new':
            self.open_session(self.cfg, label='Neue Sitzung')
        elif name == '/fork':
            from ..cli import fork_run
            if self.busy:
                self._note('warn', '/fork geht erst nach dem laufenden Auftrag.')
            else:
                agent.save_session()
                target = fork_run(agent.run_dir, self._runs_dir())
                self.open_session(resume=target, label=f'Verzweigt aus {agent.run_dir.name}')
        elif name == '/diff':
            diff = git(agent.ws, 'diff', '--no-color').stdout
            new = [p for p in changed_files(agent.ws) if git(agent.ws, 'ls-files', '--error-unmatch', p).returncode]
            text = (diff or '(kein Diff versionierter Dateien)\n') + (('\nneu: ' + ', '.join(new) + '\n') if new else '')
            self.view('git diff', diff_fragments(text))
        elif name == '/notes':
            self.view('Notizblock', [('', agent.notepad.render())])
        elif name == '/report':
            self.view('Bericht', diff_fragments(self.last_result.report) if self.last_result else [('', '(noch kein Bericht)')])
        elif name == '/status':
            procs = ', '.join(f'{p.ident} {p.state()}' for p in agent.ctx.procs.procs.values()) or 'keine'
            browser = 'offen' if agent.ctx.browser is not None and agent.ctx.browser.running else 'zu'
            prof = self._profile()
            health = self.health.get(self.cfg.profile or mp.STANDARD)
            lines = [f'Profil: {self.cfg.profile or mp.STANDARD} – {prof.label if prof else ""}',
                     f'Endpoint: {agent.cfg.base_url}, Modell-ID {agent.cfg.model}, Kontext {agent.cfg.context_window} '
                     f'(Schwelle {agent.cfg.trigger_tokens}, Antwort {agent.cfg.reply_tokens})',
                     f'Status: {mp.describe(prof, health) if prof else "?"}',
                     f'Aufträge {len(agent.tasks)}, Modellschritte {agent.facts.step}, Kompaktierungen {agent.facts.compactions}',
                     f'Tests: {agent._last_test_text()}', f'Prozesse: {procs}', f'Browser: {browser} ({agent.browser_note})',
                     f'MCP: {", ".join(t.wire for t in agent.mcp.tools) or "keine"}',
                     f'Sandbox: {"bwrap" if agent.shell.use_bwrap else "aus"}',
                     f'Erlaubnisse: {", ".join(agent.shell.grants) or "keine"}', f'Lauf: {agent.run_dir}']
            self.view('Status', [('', '\n'.join(lines) + '\n')])
        elif name == '/trace':
            self.view('Trace (letzte 60 Ereignisse)', [('', trace_tail(agent.run_dir / 'trace.jsonl'))])
        elif self.busy:
            self._note('warn', f'{name}: geht erst nach dem laufenden Auftrag.')
        elif name == '/undo':
            label, done = agent.undo()
            self._note('info', 'Nichts zurückzunehmen.' if not label else
                       f'Zurückgenommen ({label}): ' + (', '.join(done) or 'keine Dateiänderungen'))
        elif name == '/compact':
            def work():
                if not agent.compact_now():
                    self._note('info', 'Noch nichts zu kompaktieren.')
                self._measure()
            self._in_worker('Kompaktierung (Notes-Turn) …', work)
        else:
            from ..mentions import expand_with_grants, load_commands
            found = expand_with_grants(text, load_commands(self.repo))
            if found is None:
                self._note('warn', f'Unbekannter Befehl {name!r} – /help zeigt alle ({", ".join(COMMANDS)}).')
            else:
                self.grant_texts[found[0]] = found[1]
                self.submit_task(found[0], shown=text)

    def view(self, title: str, fragments: list) -> None:
        with self.lock:
            self.viewer = (title, fragments)
            self.viewer_scroll = 0

    # ---- pickers ------------------------------------------------------------------------------
    def open_model_picker(self) -> None:
        self.refresh_profiles()
        for prof in self.profiles:
            self.check(prof.name)
        active = (self.cfg.profile or mp.STANDARD) if self.cfg else ''

        def labels():
            return [f'{p.name}{" (aktiv)" if p.name == active else ""} – {p.label} · {p.model} · ctx {mp.k(p.context_window)}'
                    f' · {mp.describe(p, self.health.get(p.name))}' for p in self.profiles] + ['Abbrechen']
        names = [p.name for p in self.profiles]
        modal = Modal('picker', 'Modell wählen', ['Ein Wechsel startet eine neue Sitzung (kein Mischen zweier Modelle).'],
                      names + [''], labels, on_done=lambda v: self.choose_profile(v) if v else None)
        if active in names:
            modal.selected = names.index(active)
        self.show_modal(modal)

    def choose_profile(self, name: str) -> None:
        self.refresh_profiles()
        prof = mp.find(self.profiles, name)
        if prof is None:
            self._note('error', f'Profil {name!r} unbekannt; konfiguriert: {", ".join(p.name for p in self.profiles)}')
            return
        if self.cfg is not None and (self.cfg.profile or mp.STANDARD) == prof.name and self.agent is not None:
            self._note('info', f'Profil {prof.name} ist schon aktiv.')
            return
        with self.lock:
            if self.busy or self.switching:
                self._note('warn', 'Erst den laufenden Auftrag bzw. Wechsel abwarten (Strg-C bricht ab), dann wechseln.')
                return
            self.switching = True
        self.status = f'prüfe {prof.name} …'

        def checked():  # always a fresh check (a service may have been switched since the picker opened)
            try:
                self.check(prof.name, wait=True)
                self.status = ''
                health = self.health.get(prof.name)
                if health is not None and not health.usable:
                    self._service_choice(prof, health)
                else:
                    self.switch_to(prof.name)
            finally:
                with self.lock:
                    self.switching = False
            self.invalidate()
        threading.Thread(target=checked, daemon=True).start()

    def _service_choice(self, prof: mp.Profile, health) -> None:
        body = [f'{prof.name}: {mp.describe(prof, health)}']
        if health.hint:
            body.append(health.hint)
        choices, labels = [], []
        if not health.reachable and prof.start:
            choices.append('start'), labels.append(f'Startbefehl ausführen: {prof.start}')
        if health.reachable and prof.switch:
            choices.append('switch'), labels.append(f'Wechselbefehl ausführen: {prof.switch}')
        if not health.reachable:
            choices.append('anyway'), labels.append('Trotzdem wechseln (Modellaufrufe scheitern, bis der Server läuft)')
        choices.append(''), labels.append('Abbrechen')

        def done(value):
            if value == 'anyway':
                self.switch_to(prof.name)
            elif value in ('start', 'switch'):
                command = getattr(prof, value)
                self.show_modal(Modal('confirm', 'Befehl ausführen?', [f'$ {command}', '',
                                                                      'kch startet ihn im Hintergrund (Log im Zustandsordner), '
                                                                      f'prüft bis zu {prof.start_timeout_s} s, ob der Server '
                                                                      'bereit ist, und zeigt Exit-Status und Log.'],
                                      ['n', 'j'], ['Nein', 'Ja, ausführen'], keys={'j': 'j', 'y': 'j', 'n': 'n'},
                                      on_done=lambda v: self._run_service(command, prof) if v == 'j' else None))
        self.show_modal(Modal('confirm', f'{prof.name} nicht bereit', body, choices, labels, on_done=done))

    start_poll_s = 3.0   # health check interval while a confirmed start command comes up

    def _run_service(self, command: str, prof: mp.Profile) -> None:
        """Run the confirmed command, then watch it honestly: exit status, last log lines and the
        server's health until ready, the command failed or the profile's start_timeout_s is up."""
        try:
            log, proc = mp.spawn_service_command(command, self._runs_dir().parent / 'dienste')
        except OSError as err:
            self._note('error', f'Start fehlgeschlagen: Befehl nicht ausführbar: {err}')
            return
        self._note('info', f'Befehl läuft: {command}\nLog: {log} – warte bis zu {prof.start_timeout_s} s auf {prof.name} …')
        stop = threading.Event()

        def progress(waited, health):
            if self.exiting:
                stop.set()
            if not self.busy:  # a running task keeps its own status line
                self.status = f'Start {prof.name}: {waited} s, {health.summary} (Log {log.name})'
                self.invalidate()

        def watch():
            def check():
                health = self.health_fn(prof, self.profiles)
                self.health[prof.name] = health
                return health
            ok, text = mp.follow_start(proc, log, check, timeout_s=prof.start_timeout_s, interval_s=self.start_poll_s,
                                       stop=stop, on_progress=progress)
            if not self.busy:
                self.status = ''
            if self.exiting:
                return
            self._note('info' if ok else 'error', f'{prof.name}: {text}')
            title = f'{prof.name} bereit' if ok else f'{prof.name}: Start fehlgeschlagen'
            choices, labels = ([prof.name, ''], [f'Zu {prof.name} wechseln', 'Schließen']) if ok else ([''], ['Schließen'])
            self.show_modal(Modal('confirm', title, text.splitlines(), choices, labels, state={'keep_tail': True},
                                  on_done=lambda v: self.choose_profile(v) if v else None))
        threading.Thread(target=watch, daemon=True).start()

    def switch_to(self, name: str) -> None:
        if self.repo is None:
            self._note('warn', 'Erst ein Repository wählen.')
            return
        try:
            cfg = load_config(getattr(self.args, 'config', None), {**self._overrides(keep_endpoint=False), 'profile': name},
                              repo=self.repo)
        except (ValueError, OSError) as err:
            self._note('error', f'Konfigurationsfehler: {err}')
            return
        try:
            mp.remember_profile(cfg.runs_dir(), self.repo, name)
        except OSError:
            pass
        self.open_session(cfg, label='Modellwechsel → neue Sitzung')

    def open_session_picker(self, arg: str = '', first: bool = False) -> None:
        runs = recent_sessions(self._runs_dir())
        if arg:
            match = [r for r, _ in runs if arg in r.name]
            if len(match) == 1:
                self.open_session(resume=match[0])
            else:
                self._note('warn', f'Lauf {arg!r} nicht eindeutig: ' + (', '.join(r.name for r in match[:8]) or 'keiner'))
            return
        repos = []
        for run, _ in runs:
            try:
                repo = json.loads((run / 'session.json').read_text(encoding='utf-8'))['repo']
            except (OSError, ValueError, KeyError):
                continue
            if repo not in repos and Path(repo).is_dir():
                repos.append(repo)
        here = Path(getattr(self.args, 'repo', '.') or '.').expanduser().resolve()
        local = [f'repo:{here}'] if first and here not in (Path.home().resolve(), Path('/')) else []
        choices = local + [f'run:{r}' for r, _ in runs[:12]] + [f'repo:{r}' for r in repos[:8]] + ['']
        labels = ([f'Hier arbeiten: {here} (ohne Git – Diff/Undo über die Schattenkopie)'] if local else []) + \
            [f'Sitzung {r.name} – {t}' for r, t in runs[:12]] + [f'Neue Sitzung in {r}' for r in repos[:8]] + \
            ['Abbrechen' + (' (Pfad eines Projektordners eingeben)' if first else '')]
        body = (['Kein Git-Repository im aktuellen Ordner. Hier ohne Git arbeiten, Sitzung fortsetzen, Ordner wählen '
                 'oder einen Pfad eingeben (Enter). /exit beendet.'] if first else ['Gespeicherte Sitzung fortsetzen:'])

        def done(value):
            if not value:
                return
            kind, _, target = value.partition(':')
            if kind == 'run':
                self.open_session(resume=Path(target))
            else:
                self.start_in(Path(target))
        self.show_modal(Modal('sessions', 'Sitzung / Repository', body, choices, labels, on_done=done))


def git_toplevel(path: Path) -> Optional[Path]:
    import subprocess
    try:
        proc = subprocess.run(['git', '-C', str(path), 'rev-parse', '--show-toplevel'], capture_output=True, text=True)
    except OSError:
        return None
    return Path(proc.stdout.strip()) if proc.returncode == 0 and proc.stdout.strip() else None


def recent_sessions(runs_dir: Path) -> list[tuple[Path, str]]:
    found = []
    for run in Path(runs_dir).glob('*'):
        path = run / 'session.json'
        if path.is_file():
            found.append((path.stat().st_mtime, run))
    out = []
    for _mtime, run in sorted(found, reverse=True)[:40]:
        try:
            data = json.loads((run / 'session.json').read_text(encoding='utf-8'))
            task = (data.get('tasks') or [''])[-1].strip().splitlines()
            title = f'{Path(data.get("repo", "?")).name}: {(task[0] if task else "")[:60]}'
            if data.get('profile') is not None:
                title += f' [{data.get("profile") or mp.STANDARD}]'
        except (OSError, ValueError):
            title = '?'
        out.append((run, title))
    return out


def trace_tail(path: Path, count: int = 60) -> str:
    try:
        lines = path.read_text(encoding='utf-8').splitlines()[-count:]
    except OSError:
        return '(kein Trace)\n'
    out = []
    for line in lines:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        rest = {k: v for k, v in event.items() if k not in ('t', 'step', 'kind', 'config')}
        out.append(f'[{event.get("step")}] {event.get("kind")}: {json.dumps(rest, ensure_ascii=False)[:300]}')
    return '\n'.join(out) + '\n'


def prepare(tui: KchTUI, args) -> None:
    """The start of ``kch``: a session in the current Git repository, else the session/repo picker.
    Problems (no repository, a config error) are shown in the TUI, never as a traceback."""
    start = Path(getattr(args, 'repo', '.') or '.').expanduser()
    resume = getattr(args, 'resume', None)
    try:
        tui.refresh_profiles()
    except (ValueError, OSError) as err:
        tui._note('error', f'Konfigurationsfehler: {err}')
    try:
        if resume:
            from ..cli import _find_run
            cfg = load_config(getattr(args, 'config', None), tui._overrides(keep_endpoint=False))
            tui.open_session(resume=_find_run(cfg, resume))
        else:
            top = git_toplevel(start)
            if top is not None:
                tui.start_in(top)
            else:
                tui.open_session_picker(first=True)
    except (ValueError, OSError) as err:
        tui._note('error', str(err))


def run_tui(args, **kwargs) -> int:
    tui = KchTUI(args, **kwargs)
    prepare(tui, args)
    tui.app.run()
    tui.exiting = True
    if tui.worker is not None and tui.worker.is_alive():
        tui.worker.join(30)
    if tui.agent is not None and (tui.worker is None or not tui.worker.is_alive()):
        tui.agent.close()
        print(f'Sitzung gespeichert: {tui.agent.run_dir} (kch resume last)')
    elif tui.worker is not None and tui.worker.is_alive():
        print('Warnung: der laufende Schritt endete nicht in 30 s; Hintergrundprozesse/Browser der Sitzung ggf. von '
              'Hand beenden. Sitzung: kch resume last', file=sys.stderr)
    return 0
