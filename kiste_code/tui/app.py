"""The kcode TUI: full-screen prompt_toolkit application around the same ``Agent`` as ``kcode chat``.

Stack and interaction rules follow Hermes-Agent's interactive CLI (``hermes_cli/cli_tui_mixin.py``,
``cli_tui_runtime_mixin.py``, ``cli_model_switch_mixin.py``; MIT, © 2025 Nous Research):
prompt_toolkit, a multiline TextArea with history and slash completion, Enter submits and
Ctrl+J / Alt+Enter insert a newline, overlays as bordered panels above the input (approval,
model picker, confirmations) with ↑/↓, 1–9, Enter and Esc, and the Ctrl+C priority
(close overlay → clear a draft → interrupt the running step → second press quits after asking).
kcode keeps its own core: the agent runs in a worker thread and reports through a display-only
listener; the messages it sends are the same as headless, so prompts stay byte-identical.
"""
from __future__ import annotations

import ctypes
import difflib
import json
import queue
import sys
import threading
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable, Optional

from prompt_toolkit.application import Application
from prompt_toolkit.filters import Condition
from prompt_toolkit.history import FileHistory, InMemoryHistory
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.layout import (ConditionalContainer, Float, FloatContainer, FormattedTextControl, HSplit, Layout,
                                   Window)
from prompt_toolkit.layout.dimension import Dimension
from prompt_toolkit.layout.menus import CompletionsMenu
from prompt_toolkit.styles import Style
from prompt_toolkit.utils import get_cwidth
from prompt_toolkit.widgets import TextArea

from .. import models as mp
from ..cli import _find_run, on_end_signals
from ..config import endpoint_problem, load_config
from ..gitguard import own_git
from ..sandbox import TTYApprover, deny_all, printable
from ..tools import git, uncommitted
from .commands import COMMANDS, HELP, SlashCompleter
from .panels import choice_panel
from .theme import MODE_BADGE, THEMES, styles
from .transcript import Transcript, diff_fragments, render_block
from .view import ScrollView, wrap_rows

NOT_SENT = 'Not sent – the text is in the history (↑): send it again once this is fixed.'


def _cells(fragments: list) -> int:
    return sum(get_cwidth(text) for _style, text, *_ in fragments)


def _cut(text: str, longest: int) -> str:
    return text if len(text) <= longest else text[:max(1, longest - 1)] + '…'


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
    hint: str = '↑/↓ or 1–9 to choose · Enter to confirm · Esc to cancel'
    selected: int = 0
    state: dict = field(default_factory=dict)
    event: Optional[threading.Event] = None
    result: Optional[str] = None
    shown_at: float = 0.0

    def armed(self) -> bool:
        """Keys typed in the moment a dialog pops up belong to the input, not to the dialog: it listens after a short
        pause in typing (``shown_at`` moves on with every key that came too early)."""
        return time.time() - self.shown_at >= 0.4


class Worker(threading.Thread):
    """The one thread all work of the program runs on, one job after the other. Not a thread per task: a sandboxed
    background process (bwrap --die-with-parent) ends with the *thread* that started it, so a dev server would not
    survive the end of its task."""

    def __init__(self):
        super().__init__(daemon=True, name='kcode-agent')
        self.jobs: queue.SimpleQueue = queue.SimpleQueue()

    def run(self) -> None:
        while True:
            try:
                job = self.jobs.get()
                if job is None:
                    return
                job()
            except KeyboardInterrupt:  # a Ctrl-C that came too late for its step
                continue

    def finish(self, last_job: Callable[[], None], timeout: float) -> bool:
        """Run ``last_job`` after what is running now, then end the thread; False when it did not end in time."""
        self.jobs.put(last_job)
        self.jobs.put(None)
        self.join(timeout)
        return not self.is_alive()


# A question to the human: its first line (the reason) is never cut, and Ctrl-O shows all of it above the dialog.
WHOLE = {'head': 1, 'full': 'Ctrl-O shows all of it'}


class TUIApprover(TTYApprover):
    """The approval model of the terminal (y = once, a = always for this command, N = no) as a
    dialog; the worker waits, the TUI stays usable."""

    def __init__(self, tui: 'KchTUI'):
        super().__init__()
        self.tui = tui

    def ask(self, command: str, reason: str, detail: str = '') -> Optional[str]:
        what = f'{command}\n{detail}' if detail else '$ ' + command.replace('\n', '\n  ')
        answer = self.tui.ask_modal(Modal(
            'approval', 'Approval needed', [printable(reason).replace('\n', ' '), '', printable(what)],
            ['y', 'a', 'p', 'n'],
            ['Yes, once', 'Always (this session)', 'Always in this project (permanent rule)',
             'No (the model goes on without it)'],
            keys={'y': 'y', 'j': 'y', 'a': 'a', 'p': 'p', 'n': 'n'},
            hint='y once · a session · p project · n no · Esc/Ctrl-C = no', state=dict(WHOLE)))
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
        self.viewer_rows: tuple = (0, None, [])  # (width, viewer, rows) as last drawn
        self.show_details = False    # Ctrl-O: reasoning, commands and tool results in full
        self.agent = None
        self.model = None
        self.cfg = None
        self.repo: Optional[Path] = None
        self.health: dict[str, Any] = {}
        self.profiles: list = []
        self.switching = False       # a /model check/switch is under way
        self.chosen: Optional[str] = None  # the profile chosen with /model (wins over --profile and the endpoint flags)
        self.busy = ''               # '' idle, else what runs
        self.step_started = 0.0      # when the running model reply / tool began (seconds in the status line)
        self.worker = Worker()
        self.worker.start()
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
                              height=lambda: Dimension.exact(min(8, self._input_rows())))
        self.conversation = ScrollView(self._conversation_rows, follow=lambda: True)
        self.viewer_view = ScrollView(self._viewer_rows, follow=lambda: False)

        def scrolling(view: ScrollView) -> Window:
            # preferred=1: dialogs above the input get their full height first, the conversation the rest
            return Window(view, always_hide_cursor=True, get_vertical_scroll=lambda _w: view.current_top(),
                          height=Dimension(min=1, preferred=1))
        viewing = Condition(lambda: self.viewer is not None)
        self.transcript_window = HSplit([
            ConditionalContainer(scrolling(self.conversation), filter=~viewing),
            ConditionalContainer(Window(FormattedTextControl(lambda: [('class:viewer-title', f' {self.viewer[0] if self.viewer else ""}  '
                                                                       f'({"Ctrl-O" if self.modal else "Esc"} closes, PgUp/PgDn scrolls) ')]), height=1), filter=viewing),
            ConditionalContainer(scrolling(self.viewer_view), filter=viewing)])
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
                               refresh_interval=0.5, min_redraw_interval=0.04)
        # Alt+key arrives in one piece. With prompt_toolkit's 0.5 and 1 s, Esc and then "/model" was read as Alt-/ and lost its "/".
        self.app.ttimeoutlen = self.app.timeoutlen = 0.05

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

    def _input_rows(self) -> int:
        """Screen rows of the draft: wrapped lines count too, else a long line shows only its end."""
        cols = max(1, self._size()[0])
        lines = self.input.document.lines
        cells = [get_cwidth(line) for line in lines]
        cells[0] += 2   # the prompt
        cells[-1] += 1  # the cursor behind the last character
        return sum(max(1, -(-n // cols)) for n in cells)

    def _header_fragments(self):
        cols, _rows = self._size()
        brand = [('class:header-brand', ' kcode ')]
        if self.repo is None:
            return brand + [('class:header-key', ' no project selected'), ('class:header', ' ' * max(0, cols - 25))]
        for level in range(6):  # too narrow: first the bar goes, then long names, the branch, the model – never the numbers
            left, right = self._header_parts(level)
            brand = brand if level < 5 else []
            free = cols - _cells(brand + left + right)
            if free >= 1:
                break
        return brand + left + [('class:header', ' ' * max(1, free))] + right

    def _header_parts(self, level: int) -> tuple[list, list]:
        longest = (200, 200, 24, 14, 14, 8)[level]
        shadow = self.agent is not None and self.agent.ws.shadow
        left = [('class:header-value', f' {_cut(self.repo.name, longest)}')]
        if level < 4 and (shadow or self.branch):
            left += [('class:header-key', '  ⎇ '),
                     ('class:header-value', 'no Git' if shadow else _cut(self.branch, longest))]
        if self.cfg is None:
            return left, []
        name = self.cfg.profile or mp.STANDARD
        shown = name if self.cfg.profile else f'{name} ({self.cfg.model or "no model set"})'
        if level < 5:
            left += [('class:header-key', '  ◆ '), ('class:header-value', _cut(shown, longest))]
        health = self.health.get(name)
        if health is not None:
            if health.checkpoint_ok is False:
                left.append(('class:header-bad', f'  ⚠ loaded: {_cut(health.checkpoint, longest)}'))
            elif not health.reachable:
                left.append(('class:header-bad', '  ⚠ unreachable'))
            elif health.model_present is False:
                left.append(('class:header-bad', '  ⚠ model missing'))
            elif health.checkpoint and level < 2:
                left.append(('class:header-key', f'  [{health.checkpoint}]'))
            elif any('same service' in n for n in health.notes) and level < 2:
                left.append(('class:header-warn', '  [same service – checkpoint unknown]'))
        if self.agent is not None and not self.agent.shell.use_bwrap:
            left.append(('class:header-warn', '  ⚠ without sandbox' if level < 3 else '  ⚠ no sandbox'))
        window = self.agent.cfg.context_window if self.agent is not None else self.cfg.context_window
        used = self.ctx_tokens or 0
        high = self.agent is not None and used >= self.agent.cfg.trigger_tokens
        right = [('class:header-key', 'ctx ')]
        if level < 1:
            filled = min(10, round(10 * used / window)) if window else 0
            right += [('class:ctx-high' if high else 'class:ctx-used', '▰' * filled), ('class:ctx-free', '▱' * (10 - filled)),
                      ('class:header', ' ')]
        right.append(('class:header-warn' if high else 'class:header-value',
                      f'{"" if self.ctx_measured else "~"}{mp.k(self.ctx_tokens) if self.ctx_tokens is not None else "0"}'
                      f'/{mp.k(window)} '))
        return left, right

    def _footer_fragments(self):
        if self.viewer is None and self.conversation.top is not None:
            return [('class:footer-key', f' ↓ {self.conversation.below()} more rows below'),
                    ('class:footer', ' · PgDn scrolls down')]
        keys = [('/help', 'commands'), ('Ctrl-C', 'abort'), ('Shift-Tab', 'mode'), ('Ctrl-O', 'details'), ('Ctrl-D', 'quit'),
                ('Ctrl-J', 'newline')]  # the most needed first: a narrow window shows as many as fit
        out, room = [('class:footer', ' ')], self._size()[0] - 1
        for i, (key, what) in enumerate(keys):
            item = [('class:footer', ' · ' if i else ''), ('class:footer-key', key), ('class:footer', f' {what}')]
            room -= _cells(item)
            if room < 0:
                break
            out += item
        return out

    def _mode_fragments(self) -> list:
        style, label = MODE_BADGE.get(self.current_mode(), ('mode-auto', self.current_mode()))
        return [(f'class:{style}', f' {label}')]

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
            return [('class:status', f'effort {agent.effort}→{level}{unsent}  ')]
        return [('class:status', f'effort {level}{unsent}  ')]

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
                self._note('warn', f'effort {level!r} unknown; allowed: {", ".join(allowed)}')
                return
        self.effort_choice = level
        self._note('info', f'effort: {level}' + (' – applies from the next task' if self.busy else ''))

    def _status_fragments(self):
        cols, _rows = self._size()
        if self.busy:
            spin = '⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏'[int(time.time() * 8) % 10]
            seconds = int(time.time() - self.step_started) if self.phase else 0
            took = '' if seconds < 3 else f'{seconds} s · ' if seconds < 60 else f'{seconds // 60} min {seconds % 60} s · '
            asking = self.modal is not None and self.modal.event is not None  # the worker waits for this dialog
            text = ' ❯ waiting for your answer' if asking else f' {spin} {took}{self.status or self.busy}'
            if self.pending:
                text += f'  · {len(self.pending)} input{"s" if len(self.pending) > 1 else ""} waiting'
            style = 'class:status-busy'
        else:
            text = self.status or ''
            if not text and self.last_result is not None:
                text = self.last_result.status.replace('_', ' ')
            text, style = ' ' + (text or 'ready'), 'class:status'
        # The permission mode is always visible; too narrow: the hint goes first, then numbers, then the text is cut.
        mode = self._mode_fragments()
        for right in (self._facts_fragments() + self._effort_fragments() + mode + [('class:status', '  (Shift-Tab)')],
                      self._facts_fragments() + self._effort_fragments() + mode,
                      self._facts_fragments(numbers=False) + mode, mode):
            free = cols - 1 - _cells(right) - get_cwidth(text)
            if free >= 1:
                break
        else:
            text, free = _cut(text, cols - 2 - _cells(mode)), 1
        return [(style, text), ('class:status', ' ' * free)] + right

    def _facts_fragments(self, numbers: bool = True) -> list:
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
            out.append([('class:tool-ok' if last.exit_code == 0 else 'class:tool-bad',
                         'tests passed' if last.exit_code == 0 else 'tests failed')])
        if numbers:
            tokens = f'↑{mp.k(agent.facts.prompt_tokens)} ↓{mp.k(agent.facts.completion_tokens)}'
            out.append([('class:status', tokens)])
            cost = agent.cost()
            if cost is not None:
                out.append([('class:status', cost)])
        if procs:
            out.append([('class:status', f'{procs} process' + ('es' if procs > 1 else ''))])
        if agent.shell.grants:
            out.append([('class:status', 'permission ' + ', '.join(agent.shell.grants))])
        joined = [f for i, part in enumerate(out) for f in ([('class:status', ' · ')] if i else []) + part]
        return joined + [('class:status', '  ')]

    def _conversation_rows(self, width: int) -> list:
        """The conversation as screen rows; a block is drawn again only when it, the width or the view changed."""
        with self.lock:
            blocks = list(self.transcript.blocks)
        rows: list = []
        for block in blocks:
            key = (width, self.show_details, block.text, block.name, block.args, block.result, block.live)
            if block.rows is None or block.rows[0] != key:
                block.rows = (key, wrap_rows(render_block(block, self.show_details, width), width))
            rows += block.rows[1]
        return rows

    def _viewer_rows(self, width: int) -> list:
        viewer = self.viewer
        if viewer is None:
            return []
        if self.viewer_rows[0] != width or self.viewer_rows[1] is not viewer:
            self.viewer_rows = (width, viewer, wrap_rows(viewer[1], width))
        return self.viewer_rows[2]

    def _modal_fragments(self):
        modal = self.modal
        if modal is None:
            return []
        cols, rows = self._size()
        labels = modal.labels() if callable(modal.labels) else modal.labels
        used = 7 + min(8, self._input_rows())  # header, blank row, a row of the conversation, two rules, status, footer
        body = modal.body[:1] if 'before' in modal.state else modal.body  # the rest is shown above
        return choice_panel(modal.title, body, labels, modal.selected, modal.hint, modal.state, cols, rows - used)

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

    def show_whole(self, modal: Modal, on: Optional[bool] = None) -> None:
        """Ctrl-O in a question: all of its text above the dialog; again (or an answer): what was there before."""
        if 'before' in modal.state:
            self.viewer = modal.state.pop('before')
        elif on is not False:
            modal.state['before'] = self.viewer
            self.view(modal.title, [('', '\n'.join(modal.body))])

    def close_modal(self, value: Optional[str]) -> None:
        with self.lock:
            modal, self.modal = self.modal, None
            if modal is not None:
                self.show_whole(modal, on=False)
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
            if self.modal is None or 'full' not in self.modal.state:
                self.show_details = not self.show_details
            else:
                self.show_whole(self.modal)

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
            if not self.modal.armed():
                self.modal.shown_at = time.time()
            elif key in self.modal.keys:
                self.close_modal(self.modal.keys[key])
        return kb

    def _scroll(self, direction: int) -> None:
        (self.conversation if self.viewer is None else self.viewer_view).scroll(direction)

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
        self._note('info', f'mode: {LABELS[mode]}' + (' – applies from the next step' if self.busy else ''))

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
        self.show_modal(Modal('quit', 'quit kcode?', [('The running task is aborted. ' if self.busy else '')
                                                     + 'Running processes and the browser of the session are ended; '
                                                     'the session stays stored (/resume, kcode --resume last).'],
                              ['n', 'y'], ['No, keep going', 'Yes, quit'], keys={'y': 'y', 'j': 'y', 'n': 'n'},
                              on_done=lambda v: self.request_exit(force=True) if v == 'y' else None,
                              hint='y quit · n/Esc keep going'))

    def request_exit(self, force: bool = False) -> None:
        if self.busy and not force:
            self.confirm_exit()
            return
        self.exiting = True
        try:
            self.app.exit()  # what is still running ends in shutdown()
        except Exception:
            pass

    # ---- interrupt: only the running step ----------------------------------------------------
    def interrupt(self) -> None:
        """Model step: the request in flight is ended (the task stops, a follow-up continues it).
        Tool step: KeyboardInterrupt in the worker – a shell command ends, the task goes on (in ``kcode chat``
        it ends too); another tool (MCP, browser, web) ends the task once it returns.
        Between steps: delivered at the next step boundary."""
        with self.lock:
            self.interrupt_requested = True
            phase = self.phase
            if phase == 'model' and self.model is not None and hasattr(self.model, 'abort'):
                self.model.abort()
            elif phase == 'tool' and self.worker.ident:
                self.interrupt_requested = False
                _set_async_exc(self.worker.ident, KeyboardInterrupt)
        self.status = 'Ctrl-C: aborting the step …'
        self._note('info', 'Ctrl-C: aborting the running step (twice quickly: quit).')

    def _boundary(self, phase: str) -> None:
        """Worker thread, at a step boundary (listener). Once the program ends, no further step starts."""
        with self.lock:
            if self.phase == 'tool' and phase != 'tool':
                _set_async_exc(self.worker.ident, None)  # a Ctrl-C that came too late for the command
            self.phase = phase
            if phase in ('model', 'tool') and (self.interrupt_requested or self.exiting):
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
                self.status = f'model is writing tool call {piece} …'
        self.invalidate()

    def on_event(self, kind: str, data: dict) -> None:
        if kind == 'model_start':
            self._boundary('model')
            with self.lock:
                self.transcript.start_step()
                self.status = f'step {data.get("step")} · model replies … (Ctrl-C aborts)'
                self.step_started = time.time()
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
                self.status = f'{data.get("name")} running … (Ctrl-C aborts only this step)'
                self.step_started = time.time()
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
            self.status = (_cut(str(data.get('command')), 60) + (f' – {data.get("last")}' if data.get('last') else '')
                           + ' (Ctrl-C ends only this command)')
        elif kind == 'say':
            text = str(data.get('text') or '')
            if text.startswith('[') and '] ~' in text[:16]:
                return  # the step line of kcode chat; the TUI shows the step itself
            if text.startswith('WARNING: shell runs without the sandbox'):
                return  # the header says it (⚠ without sandbox)
            self._note('warn' if text.startswith(('WARNING', 'ATTENTION')) else 'info', text.strip())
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
        self.profiles = mp.listed(mp.profiles(cfg.models, standard))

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
        return deny_all if cfg.approval == 'deny' else TUIApprover(self)  # "allow everything" is a mode, sudo still asks

    def _confirm(self, cfg):
        if cfg.approval == 'yes':
            return lambda _t: True
        if cfg.approval == 'deny':
            return lambda _t: False
        return lambda text: self.ask_modal(Modal('confirm', 'Confirm', [printable(text)], ['y', 'n'], ['Yes', 'No'],
                                                 keys={'y': 'y', 'j': 'y', 'n': 'n'}, state=dict(WHOLE))) == 'y'

    def open_session(self, cfg=None, resume: Optional[Path] = None, label: str = '') -> None:
        """Close the current session, start a new one (or resume one) in the worker thread."""
        with self.lock:  # check and claim at once: two quick /model or /new never start two sessions
            if self.busy:
                self._note('warn', 'End the running task first (Ctrl-C), then switch.')
                return
            self.busy = 'starting session …'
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
            prof, others = mp.active(cfg)
            health = self.health[name] = self.health_fn(prof, others)
            run_cfg, window_note = mp.served_window(cfg, health)
            if not health.usable or (health.notes and not window_note):
                self._note('warn', mp.problem_text(prof, health))
            self.model = self._make_model(run_cfg)
            kwargs = dict(approver=self._approver(run_cfg), confirm=self._confirm(run_cfg), listener=self.on_event)
            if resume is not None:
                agent = Agent.resume(run_cfg, self.model, resume, **kwargs)
                with self.lock:
                    self._replay(agent)
            else:
                agent = Agent(run_cfg, self.model, self.repo, **kwargs)
            agent.shell.detach_terminal = True  # the TUI owns the terminal (sudo must not read it)
            agent.shell.interrupt_ends_task = False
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
            self._note('rule', (label or ('session resumed' if resume else 'new session'))
                       + f' · profile {name} · {cfg.model} · run {agent.run_dir.name}')
        self._in_worker('starting session …', work)

    def _replay(self, agent) -> None:
        """A resumed session shows its stored conversation (user tasks, replies, tool calls)."""
        tasks = list(agent.tasks)
        for msg in agent.messages[1:]:
            role = msg.get('role')
            content = msg.get('content') if isinstance(msg.get('content'), str) else ''
            if role == 'user':
                # only the human's tasks (not kcode's own turns: nudges, boundary, correction, notes turn)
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
                self._note('info', 'Aborted.')
            except Exception as err:  # never a traceback on the screen: the reason, the session stays
                self._note('error', f'{type(err).__name__}: {err}')
            finally:
                with self.lock:
                    if self.phase == 'tool':
                        _set_async_exc(self.worker.ident, None)
                    self.phase = ''
                    self.interrupt_requested = False
                    # a waiting input goes on without a moment of "idle" (no second ask on the same agent)
                    nxt = self.pending.pop(0) if self.pending and not self.exiting and self.agent is not None else None
                    unsent = self.agent is None and bool(self.pending)
                    if unsent:  # no session came up: nothing may wait for a later one unseen
                        self.pending.clear()
                    if nxt is None:
                        self.busy = ''
                    self.status = ''
                self.invalidate()
                if unsent:
                    self._note('warn', NOT_SENT)
                if nxt is not None:
                    self.start_task(nxt)
        self.worker.jobs.put(run)
        self.invalidate()

    def shutdown(self, timeout: float = 30) -> bool:
        """Interrupt the running step and end the session – on the worker, so that its processes are stopped in order
        and not by the end of their thread. False: the step did not end in time. Every way out comes here."""
        self.exiting = True
        if self.busy:
            self.interrupt()
        return self.worker.finish(lambda: self.agent.close() if self.agent is not None else None, timeout)

    def run_task(self, text: str, shown: Optional[str] = None) -> None:
        agent = self.agent
        self.conversation.top = None
        with self.lock:
            self.transcript.add('user', shown or text)

        def work():
            prof, health = self.fresh_health()
            if mp.blocks_task(prof, health):
                self._note('error', f'{mp.problem_text(prof, health)}\n{NOT_SENT}')
                return
            try:
                result = agent.ask(text, self.grant_texts.pop(text, None))
            finally:
                with self.lock:
                    self.phase = ''
            self.last_result = result
            with self.lock:
                answer = next((b.text for b in reversed(self.transcript.blocks) if b.kind in ('assistant', 'user')), '')
                self.transcript.add('report', result.report, data={'status': result.status, 'compact': True, 'answer': answer})
            self._measure()
            self._refresh_branch()
        self._in_worker('task running …', work)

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
            elif self.repo is not None:  # the start failed on the configuration: it may be right by now
                self.pending.append(text)
                if not self.start_in(self.repo):
                    self.pending.clear()
                    self._note('warn', NOT_SENT)
            else:
                self._note('warn', 'No session yet: choose a project folder (enter a path) or /resume.')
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
            self._note('info', 'Input queued – sent after the running task (Ctrl-C aborts the step).')
            return
        self.start_task(text, shown)

    def start_task(self, text: str, shown: Optional[str] = None) -> None:
        if text.startswith('@') and len(text.split()) == 1:
            try:
                text = Path(text[1:]).expanduser().read_text(encoding='utf-8')
            except OSError as err:
                self._note('error', f'file not readable: {err}')
                with self.lock:
                    self.busy = ''
                return
        self.run_task(text, shown)

    def fresh_health(self) -> tuple:
        """The active endpoint now (one GET): a checkpoint switched or a server stopped since the session began is
        seen before the next task."""
        prof, others = mp.active(self.agent.cfg)
        health = self.health[prof.name] = self.health_fn(replace(prof, context_window=self.cfg.context_window), others)
        self.invalidate()
        return prof, health

    def start_in(self, path: Path) -> bool:
        """A session in this folder; False (with the reason on the screen) when none can start."""
        repo = path.resolve()
        if not repo.is_dir():
            self._note('warn', f'{repo} is not a folder – choose another.')
            return False
        if git_toplevel(repo) is None and repo in (Path.home().resolve(), Path('/')):
            self._note('warn', f'{repo} is the home directory or / – choose a project folder.')
            return False
        self.repo = git_toplevel(repo) or repo  # without Git: the folder itself (shadow copy)
        cfg = self._current_cfg()
        if cfg is None:
            return False
        self.open_session(cfg)
        return True

    def _current_cfg(self):
        """The configuration as the files say it now, with the model chosen in this program; None (with the reason on
        the screen) when it cannot run a session."""
        overrides = self._overrides(keep_endpoint=self.chosen is None)
        if self.chosen is not None:
            overrides['profile'] = self.chosen
        try:
            cfg = load_config(getattr(self.args, 'config', None), overrides, repo=self.repo)
        except (ValueError, OSError) as err:
            self._note('error', f'config error: {err}')
            return None
        problem = endpoint_problem(cfg)
        if problem:
            self._note('error', problem)
            return None
        return cfg

    def _template_commands(self) -> dict:
        from ..mentions import load_commands
        try:
            return {name: f'{c.description} ({"built-in" if c.source == "built-in" else "template"})'
                    for name, c in load_commands(self.repo).items()}
        except OSError:
            return {}

    def _arg_completions(self, command: str):
        if command == '/model':
            return [(p.name, p.label or p.model) for p in self.profiles]
        if command == '/resume':
            return [(run.name, title) for run, title in recent_sessions(self._runs_dir())[:20]]
        if command == '/effort':
            from ..config import effort_levels, Config
            return [(level, 'effort') for level in effort_levels(self.cfg or Config())]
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
            self.view('Help', [('', HELP)])
        elif name == '/model':
            if arg:
                self.choose_profile(arg)
            else:
                self.open_model_picker()
        elif name == '/models':
            self.refresh_profiles()
            self.view('model profiles', [('', 'checking …\n')])

            def collect():  # health checks never block the UI thread
                for prof in self.profiles:
                    self.check(prof.name, wait=True)
                active = (self.cfg.profile or mp.STANDARD) if self.cfg else ''
                lines = [f'{"*" if active == p.name else " "} {p.title}\n'
                         f'    {p.model} · ctx {mp.k(p.context_window)} · {p.base_url}\n'
                         f'    {mp.describe(p, self.health.get(p.name))}\n' for p in self.profiles]
                with self.lock:
                    if self.viewer is not None and self.viewer[0] == 'model profiles':
                        self.viewer = ('model profiles', [('', ''.join(lines))])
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
                     'auto-bearbeiten': 'auto', 'alles': 'all', 'alles erlaubt': 'all', 'yolo': 'all',
                     'auto-edit': 'auto', 'allow-all': 'all', 'allow all': 'all'}
            if not arg:
                self._note('info', f'mode: {LABELS[self.current_mode()]} – Shift-Tab cycles (ask → '
                           'auto → plan); /mode ask|auto|plan|all')
            elif arg.lower() in names:
                self.set_mode(names[arg.lower()])
            else:
                self._note('warn', f'mode {arg!r} unknown; allowed: ask, auto, plan, all')
        elif name == '/effort':
            if not arg:
                from ..config import effort_hint, effort_levels, Config
                cfg = self.cfg or Config()
                self._note('info', f'effort: {self.current_effort()} – /effort {" | ".join(effort_levels(cfg))} (applies from '
                           'the next task; permanent: reasoning_effort = "…" in the profile)' + effort_hint(cfg))
            else:
                self.set_effort(arg.lower())
        elif name == '/theme':
            if arg not in THEMES:
                self._note('info', f'Theme: {self.theme} – /theme {" | ".join(THEMES)} (permanent: theme = "…" in the configuration)')
            else:
                self.theme = arg
                self.app.style = Style.from_dict(styles(arg))
                self._note('info', f'Theme: {arg}')
        elif name == '/permissions':
            if agent is None:
                self._note('info', f'mode: {self.current_mode()} (no session yet)')
            else:
                self.view('permissions', [('', agent.permissions.describe().replace(' · ', '\n') + '\n\n'
                                              'rules: [kcode.permissions] allow/ask/deny in ~/.config/kcode/config.toml; '
                                              '"p" in an approval stores a project rule '
                                              f'({agent.permissions.store}).\n')])
        elif name == '/reasoning':
            self.show_details = not self.show_details
        elif name in ('/approve', '/deny'):
            if self.modal is not None and self.modal.kind == 'approval':
                self.close_modal('y' if name == '/approve' else 'n')
            else:
                self._note('info', 'No open approval.')
        elif agent is None:
            self._note('warn', f'{name}: no session yet (choose a repository or /resume).')
        elif name == '/new':
            cfg = self._current_cfg()  # read again: a corrected address counts without a restart
            if cfg is not None:
                self.open_session(cfg, label='new session')
        elif name == '/fork':
            from ..cli import fork_run
            if self.busy:
                self._note('warn', '/fork only after the running task.')
            else:
                agent.save_session()
                target = fork_run(agent.run_dir, self._runs_dir())
                self.open_session(resume=target, label=f'branched from {agent.run_dir.name}')
        elif name == '/diff':
            diff, new = uncommitted(agent.ws)
            for path in new:  # as a diff against nothing: what a task wrote is often a new file
                diff += git(agent.ws, 'diff', '--no-color', '--no-index', '--', '/dev/null', path).stdout or f'new: {path}\n'
            self.view('git diff', diff_fragments(diff or '(no changes)\n'))
        elif name == '/notes':
            self.view('notepad', [('', agent.notepad.render())])
        elif name == '/report':
            self.view('report', diff_fragments(self.last_result.report) if self.last_result else [('', '(no report yet)')])
        elif name == '/status':
            procs = ', '.join(f'{p.ident} {p.state()}' for p in agent.ctx.procs.procs.values()) or 'none'
            browser = 'open' if agent.ctx.browser is not None and agent.ctx.browser.running else 'closed'
            prof = self._profile()
            health = self.health.get(self.cfg.profile or mp.STANDARD)
            lines = [f'profile: {prof.title if prof else self.cfg.profile or mp.STANDARD}',
                     f'endpoint: {agent.cfg.base_url}, model id {agent.cfg.model}, context {agent.cfg.context_window} '
                     f'(trigger {agent.cfg.trigger_tokens}, reply {agent.cfg.reply_tokens})',
                     f'status: {mp.describe(prof, health) if prof else "?"}',
                     f'tasks {len(agent.tasks)}, model steps {agent.facts.step}, compactions {agent.facts.compactions}',
                     f'tests: {agent._last_test_text()}', f'processes: {procs}', f'browser: {browser} ({agent.browser_note})',
                     f'MCP: {", ".join(t.wire for t in agent.mcp.tools) or "none"}',
                     f'sandbox: {"bwrap" if agent.shell.use_bwrap else "off"}',
                     f'permissions: {", ".join(agent.shell.grants) or "none"}', f'run: {agent.run_dir}']
            self.view('Status', [('', '\n'.join(lines) + '\n')])
        elif name == '/trace':
            self.view('Trace (last 60 events)', [('', trace_tail(agent.run_dir / 'trace.jsonl'))])
        elif self.busy:
            self._note('warn', f'{name}: only after the running task.')
        elif name == '/undo':
            plan = agent.undo_plan()
            if not plan:
                self._note('info', agent.nothing_to_undo())
                return
            self.show_modal(Modal('confirm', 'take back the last changes?', plan.splitlines(), ['n', 'y'], ['No', 'Yes, take back'],
                                  keys={'y': 'y', 'j': 'y', 'n': 'n'},
                                  on_done=lambda v: self._note('info', agent.undo().text()) if v == 'y' else None))
        elif name == '/compact':
            def work():
                if not agent.compact_now():
                    self._note('info', 'Nothing to compact yet.')
                self._measure()
            self._in_worker('compaction (notes turn) …', work)
        else:
            from ..mentions import expand_with_grants, load_commands
            found = expand_with_grants(text, load_commands(self.repo))
            if found is None:
                near = difflib.get_close_matches(name, COMMANDS, 1)
                self._note('warn', f'unknown command {name!r}{f" – did you mean {near[0]}?" if near else ""} (/help lists all)')
            else:
                self.grant_texts[found[0]] = found[1]
                self.submit_task(found[0], shown=text)

    def view(self, title: str, fragments: list) -> None:
        with self.lock:
            self.viewer = (title, fragments)
            self.viewer_view.top = None

    # ---- pickers ------------------------------------------------------------------------------
    def open_model_picker(self) -> None:
        self.refresh_profiles()
        for prof in self.profiles:
            self.check(prof.name)
        active = (self.cfg.profile or mp.STANDARD) if self.cfg else ''

        def labels():
            return [f'{p.title}{" (active)" if p.name == active else ""} · {p.model} · ctx {mp.k(p.context_window)}'
                    f' · {mp.describe(p, self.health.get(p.name))}' for p in self.profiles] + ['Cancel']
        names = [p.name for p in self.profiles]
        modal = Modal('picker', 'choose model', ['A switch starts a new session (no mixing of two models).'],
                      names + [''], labels, on_done=lambda v: self.choose_profile(v) if v else None)
        if active in names:
            modal.selected = names.index(active)
        self.show_modal(modal)

    def choose_profile(self, name: str) -> None:
        self.refresh_profiles()
        prof = mp.find(self.profiles, name)
        if prof is None:
            self._note('error', f'profile {name!r} unknown; configured: {", ".join(p.name for p in self.profiles)}')
            return
        if self.cfg is not None and (self.cfg.profile or mp.STANDARD) == prof.name and self.agent is not None:
            self._note('info', f'profile {prof.name} is active already.')
            return
        with self.lock:
            if self.busy or self.switching:
                self._note('warn', 'Wait for the running task or switch to end (Ctrl-C aborts), then switch.')
                return
            self.switching = True
        self.status = f'checking {prof.name} …'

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
            choices.append('start'), labels.append(f'run the start command: {prof.start}')
        if health.reachable and prof.switch:
            choices.append('switch'), labels.append(f'run the switch command: {prof.switch}')
        if not health.reachable:
            choices.append('anyway'), labels.append('switch anyway (model calls fail until the server runs)')
        choices.append(''), labels.append('Cancel')

        def done(value):
            if value == 'anyway':
                self.switch_to(prof.name)
            elif value in ('start', 'switch'):
                command = getattr(prof, value)
                self.show_modal(Modal('confirm', 'run command?', [f'$ {command}', '',
                                                                  'kcode starts it in the background (log in the state folder), '
                                                                  f'checks for up to {prof.start_timeout_s} s whether the server '
                                                                  'is ready, and shows the exit status and the log.'],
                                      ['n', 'y'], ['No', 'Yes, run it'], keys={'y': 'y', 'j': 'y', 'n': 'n'},
                                      on_done=lambda v: self._run_service(command, prof) if v == 'y' else None))
        self.show_modal(Modal('confirm', f'{prof.name} not ready', body, choices, labels, on_done=done))

    start_poll_s = 3.0   # health check interval while a confirmed start command comes up

    def _run_service(self, command: str, prof: mp.Profile) -> None:
        """Run the confirmed command, then watch it honestly: exit status, last log lines and the
        server's health until ready, the command failed or the profile's start_timeout_s is up."""
        try:
            log, proc = mp.spawn_service_command(command, self._runs_dir().parent / 'services')
        except OSError as err:
            self._note('error', f'start failed: command not runnable: {err}')
            return
        self._note('info', f'command running: {command}\nlog: {log} – waiting up to {prof.start_timeout_s} s for {prof.name} …')
        stop = threading.Event()

        def progress(waited, health):
            if self.exiting:
                stop.set()
            if not self.busy:  # a running task keeps its own status line
                self.status = f'start {prof.name}: {waited} s, {health.summary} (log {log.name})'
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
            title = f'{prof.name} ready' if ok else f'{prof.name}: start failed'
            choices, labels = ([prof.name, ''], [f'switch to {prof.name}', 'Close']) if ok else ([''], ['Close'])
            self.show_modal(Modal('confirm', title, text.splitlines(), choices, labels, state={'keep_tail': True},
                                  on_done=lambda v: self.choose_profile(v) if v else None))
        threading.Thread(target=watch, daemon=True).start()

    def switch_to(self, name: str) -> None:
        if self.repo is None:
            self._note('warn', 'Choose a repository first.')
            return
        before, self.chosen = self.chosen, name
        cfg = self._current_cfg()
        if cfg is None:
            self.chosen = before
            return
        try:
            mp.remember_profile(cfg.runs_dir(), self.repo, name)
        except OSError:
            pass
        self.open_session(cfg, label='model switch → new session')

    def open_session_picker(self, arg: str = '', first: bool = False) -> None:
        runs = recent_sessions(self._runs_dir())
        if arg:
            match = [r for r, _ in runs if arg in r.name]
            if len(match) == 1:
                self.open_session(resume=match[0])
            else:
                self._note('warn', f'run {arg!r} not unique: ' + (', '.join(r.name for r in match[:8]) or 'none'))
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
        labels = ([f'work here: {here} (no Git – diff/undo via the shadow copy)'] if local else []) + \
            [f'session {r.name} – {t}' for r, t in runs[:12]] + [f'new session in {r}' for r in repos[:8]] + \
            ['Cancel' + (' (enter the path of a project folder)' if first else '')]
        body = (['No Git repository in the current folder. Work here without Git, continue a session, choose a folder '
                 'or enter a path (Enter). /exit quits.'] if first else ['Continue a stored session:'])

        def done(value):
            if not value:
                return
            kind, _, target = value.partition(':')
            if kind == 'run':
                self.open_session(resume=Path(target))
            else:
                self.start_in(Path(target))
        self.show_modal(Modal('sessions', 'session / repository', body, choices, labels, on_done=done))


def git_toplevel(path: Path) -> Optional[Path]:
    try:
        proc = own_git(['rev-parse', '--show-toplevel'], path, text=True)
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
        return '(no trace)\n'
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
    """The start of ``kcode``: a session in the current Git repository, else the session/repo picker.
    Problems (no repository, a config error) are shown in the TUI, never as a traceback."""
    start = Path(getattr(args, 'repo', '.') or '.').expanduser()
    resume = getattr(args, 'resume', None)
    try:
        tui.refresh_profiles()
    except (ValueError, OSError):
        pass  # named below, once
    try:
        if resume:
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
    ended: list[int] = []

    def end(signum, _frame) -> None:  # the terminal window was closed, or kill: like /exit, nothing stays running
        ended.append(signum)
        if tui.app.loop is None:  # not on the screen yet
            raise SystemExit(128 + signum)
        tui.app.loop.call_soon_threadsafe(tui.request_exit, True)
    on_end_signals(end)
    try:
        prepare(tui, args)
        tui.app.run()
    except (EOFError, OSError):
        if not ended:
            raise
    finally:
        closed = tui.shutdown()
    try:
        if not closed:
            print('warning: the running step did not end within 30 s; end the session\'s background processes/browser by '
                  'hand if needed.', file=sys.stderr)
        if tui.agent is not None:
            print(f'session stored: {tui.agent.run_dir}\ncontinue: kcode --resume {tui.agent.run_dir.name}')
    except OSError:
        pass  # the terminal is gone
    return 128 + ended[0] if ended else 0
