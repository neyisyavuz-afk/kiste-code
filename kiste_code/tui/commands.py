"""Slash commands of the TUI and their autocomplete.

The completer follows Hermes-Agent's ``hermes_cli/commands_completion.py`` (MIT, © 2025 Nous
Research): ``/``-prefix completion of the command names with their description as meta text,
picker commands without a trailing space, argument completion for the first word after a command
(here: profile names for ``/model``, stored runs for ``/resume``) and ``@file`` paths.
"""
from __future__ import annotations

import os
from typing import Callable, Iterable

from prompt_toolkit.completion import Completer, Completion

COMMANDS: dict[str, str] = {
    '/help': 'commands and keys',
    '/model': 'choose a model profile (starts a new session)',
    '/models': 'profiles with their status',
    '/diff': 'git diff of the working tree',
    '/undo': "take back the last task's file changes",
    '/notes': "the model's notepad",
    '/status': 'session: steps, tests, processes, permissions',
    '/report': 'show the last report in full',
    '/resume': 'continue a stored session',
    '/new': 'new session (same profile)',
    '/fork': 'branch the session (continue a copy; the old one stays)',
    '/clear': 'clear the view (the session stays)',
    '/compact': "compact the context now (the model's notes turn)",
    '/mode': 'permission mode: ask | auto | plan | all (Shift-Tab cycles the first three)',
    '/permissions': 'show mode and rules (allow/ask/deny)',
    '/effort': 'reasoning effort of the model: off | low | medium | high | xhigh (from the next task)',
    '/theme': 'colour scheme: dark | light | mono',
    '/approve': 'allow the open approval once',
    '/deny': 'refuse the open approval',
    '/trace': 'last trace events',
    '/reasoning': 'show everything: full reasoning, commands and results (Ctrl-O)',
    '/exit': 'quit (also Ctrl-D)',
    '/quit': 'quit',
}

HELP = """Input
  Enter            send              Ctrl-J / Alt-Enter  new line
  ↑ / ↓            history           Tab                 complete a command
  Shift-Tab        cycle permission mode: Ask → Auto-edit → Plan; Allow all: /mode all
  @file            task from a file; @path in the text attaches that file (images with vision)
  /commit /pr /review /init  task templates; your own: .kcode/commands/<name>.md, ~/.config/kcode/commands/
While a task runs
  Ctrl-C           abort only the running step (model reply or command);
                   twice quickly: quit after asking
  input + Enter    is sent after the running task
Display
  PgUp / PgDn      scroll             Ctrl-O   everything (full reasoning, commands, results) or the short view;
                                      in a question: all of its text
  Esc              close this view
Quit: /exit or Ctrl-D (processes and the session's browser are ended)

Commands
""" + '\n'.join(f'  {name:<11} {desc}' for name, desc in COMMANDS.items())


class SlashCompleter(Completer):
    def __init__(self, arguments: Callable[[str], Iterable[tuple[str, str]]] | None = None, cwd: Callable[[], str] | None = None,
                 extra: Callable[[], dict] | None = None):
        self.arguments = arguments or (lambda _cmd: [])
        self.cwd = cwd or os.getcwd
        self.extra = extra or (lambda: {})  # template commands (/commit, /review, project .kcode/commands)

    def get_completions(self, document, complete_event):
        text = document.text_before_cursor
        if not text.startswith('/'):
            word = text.split()[-1] if text.split() and not text.endswith(' ') else ''
            if word.startswith('@'):
                yield from self._paths(word[1:])
            return
        parts = text.split(maxsplit=1)
        base = parts[0].lower()
        if len(parts) > 1 or text.endswith(' '):
            sub = parts[1] if len(parts) > 1 else ''
            if ' ' in sub:
                return
            for value, meta in self.arguments(base):
                if value.startswith(sub):
                    yield Completion(value, start_position=-len(sub), display=value, display_meta=meta)
            return
        word = text[1:]
        for name, desc in {**COMMANDS, **{f'/{k}': v for k, v in self.extra().items() if f'/{k}' not in COMMANDS}}.items():
            if name[1:].startswith(word):
                yield Completion(name[1:], start_position=-len(word), display=name, display_meta=desc)

    def _paths(self, word: str, limit: int = 30):
        base = os.path.join(self.cwd(), os.path.dirname(word))
        prefix = os.path.basename(word)
        try:
            names = sorted(n for n in os.listdir(base) if n.startswith(prefix) and not n.startswith('.git'))
        except OSError:
            return
        for name in names[:limit]:
            full = os.path.join(base, name)
            shown = name + ('/' if os.path.isdir(full) else '')
            yield Completion(shown, start_position=-len(prefix), display=shown)
