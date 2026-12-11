"""Slash commands of the TUI and their autocomplete.

The completer follows Hermes-Agent's ``hermes_cli/commands_completion.py`` (MIT, © 2025 Nous
Research): ``/``-prefix completion of the command names with their description as meta text,
picker commands without a trailing space, argument completion for the first word after a command
(here: profile names for ``/model``, stored runs for ``/resume``) and ``@datei`` paths.
"""
from __future__ import annotations

import os
from typing import Callable, Iterable

from prompt_toolkit.completion import Completer, Completion

COMMANDS: dict[str, str] = {
    '/help': 'Befehle und Tasten',
    '/model': 'Modellprofil wählen (startet eine neue Sitzung)',
    '/models': 'Profile mit Status anzeigen',
    '/diff': 'git diff des Arbeitsbaums',
    '/undo': 'Dateiänderungen des letzten Auftrags zurücknehmen',
    '/notes': 'Notizblock des Modells',
    '/status': 'Sitzung: Schritte, Tests, Prozesse, Erlaubnisse',
    '/report': 'letzten Bericht vollständig zeigen',
    '/resume': 'gespeicherte Sitzung fortsetzen',
    '/new': 'neue Sitzung (gleiches Profil)',
    '/fork': 'Sitzung verzweigen (Kopie fortsetzen; die alte bleibt)',
    '/clear': 'Anzeige leeren (Sitzung bleibt)',
    '/compact': 'Kontext jetzt kompaktieren (Notes-Turn des Modells)',
    '/mode': 'Berechtigungsmodus: ask | auto | plan | all (Shift-Tab wechselt)',
    '/permissions': 'Modus und Regeln (allow/ask/deny) anzeigen',
    '/effort': 'Denkstufe des Modells: off | low | medium | high | xhigh (ab dem nächsten Auftrag)',
    '/theme': 'Farbschema: dark | light | mono',
    '/approve': 'offene Freigabe einmal erlauben',
    '/deny': 'offene Freigabe ablehnen',
    '/trace': 'letzte Trace-Ereignisse',
    '/reasoning': 'Denken ein-/ausklappen (Strg-O)',
    '/exit': 'beenden (auch Strg-D)',
    '/quit': 'beenden',
}
PICKER_COMMANDS = frozenset({'/model', '/resume'})

HELP = """Eingabe
  Enter            senden            Strg-J / Alt-Enter  neue Zeile
  ↑ / ↓            Verlauf           Tab                 Befehl ergänzen
  Shift-Tab        Berechtigungsmodus wechseln: Fragen → Auto-Bearbeiten → Plan → Alles erlaubt
  @datei           Auftrag aus einer Datei; @pfad im Text hängt die Datei an (Bilder mit vision)
  /commit /pr /review /init  Auftragsvorlagen; eigene: .kch/commands/<name>.md, ~/.config/kch/commands/
Während ein Auftrag läuft
  Strg-C           nur den laufenden Schritt abbrechen (Modellantwort oder Befehl);
                   zweimal schnell: beenden nach Rückfrage
  Eingabe + Enter  wird nach dem laufenden Auftrag gesendet
Anzeige
  Bild↑ / Bild↓    Verlauf blättern   Strg-O   Denken ein-/ausklappen   Esc  Ansicht schließen
Beenden: /exit oder Strg-D (Prozesse und Browser der Sitzung werden beendet)

Befehle
""" + '\n'.join(f'  {name:<11} {desc}' for name, desc in COMMANDS.items())


class SlashCompleter(Completer):
    def __init__(self, arguments: Callable[[str], Iterable[tuple[str, str]]] | None = None, cwd: Callable[[], str] | None = None,
                 extra: Callable[[], dict] | None = None):
        self.arguments = arguments or (lambda _cmd: [])
        self.cwd = cwd or os.getcwd
        self.extra = extra or (lambda: {})  # template commands (/commit, /review, project .kch/commands)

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
