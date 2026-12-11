"""The notepad the model keeps itself: one freely written Markdown working state.

Taken over in spirit from the KIste job notepad: the working model writes its own state; no helper
model and no system summary writes on its behalf. ``notes_write(text)`` replaces the whole text (the
model's own words, any structure it likes: goal, plan, done/open, next step, findings as file:line).
Nothing is refused for its shape and there is no size limit; the answer of ``notes_write`` puts the
system facts next to it (what changed, the test facts), so the model compares its notes with them.

The text crosses every compaction verbatim and is part of the report. Sessions of kcode up to 0.3 kept a
JSON notepad (sections + entries); it is read once and turned into this text (``notepad.json`` stays).
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

LARGE_CHARS = 12000  # a visible note only (never a limit): the notepad is part of every prompt after a boundary
EMPTY_CALL_HINT = 'Nothing passed – the notepad stays as it is.'
_OLD_TITLES = {'ziel': 'Goal', 'plan': 'Plan', 'aufgaben': 'Tasks', 'annahmen': 'Assumptions',
               'offene_punkte': 'Open points', 'geaenderte_dateien': 'Changed files'}
# The German headings older kcode versions wrote: an old-style call still finds and replaces them.
_GERMAN_TITLES = {'ziel': 'Ziel', 'aufgaben': 'Aufgaben', 'annahmen': 'Annahmen', 'offene_punkte': 'Offene Punkte',
                  'geaenderte_dateien': 'Geänderte Dateien'}


def _text(value: Any) -> str:
    """Any value a model passes as notes, as text (a list becomes a Markdown list)."""
    if value is None:
        return ''
    if isinstance(value, (list, tuple)):
        return '\n'.join(f'- {_text(v)}' if not str(v).startswith('- ') else _text(v) for v in value)
    if isinstance(value, dict):
        return '\n'.join(f'## {k}\n{_text(v)}' for k, v in value.items())
    return str(value)


def migrate_old(data: dict) -> str:
    """The JSON notepad of kcode ≤ 0.3 (six sections + entries with ids) as Markdown text: sections in their
    order as headings, active entries as a list (retired ones are done and left out)."""
    state = data.get('state') or {}
    keys = [k for k in _OLD_TITLES if k in state] + [k for k in state if k not in _OLD_TITLES]
    parts = [f'## {_OLD_TITLES.get(k, k)}\n{state[k]}' for k in keys if str(state[k]).strip()]
    active = [e for e in data.get('entries') or [] if e.get('aktiv', True)]
    if active:
        parts.append('## Notes\n' + '\n'.join(
            f'- {e.get("notiz", "")}' + (f' [{e["ref"]}]' if e.get('ref') else '') for e in active))
    return '\n\n'.join(parts)


class OldSections(dict):
    """An old-style call ``notes_write(state={…}, add=[…])`` of kcode ≤ 0.3: its sections go into the text (each
    replaced or added), ``add`` into "## Notes"; the rest of the text stays."""

    def __init__(self, sections: dict, add: list):
        super().__init__(sections)
        self.add = list(add)


def _merge(text: str, sections: dict, add: list) -> str:
    for key, value in sections.items():
        title = _OLD_TITLES.get(str(key).lower(), str(key))
        body = _text(value).strip()
        names = '|'.join(re.escape(n) for n in dict.fromkeys(
            [title, _GERMAN_TITLES.get(str(key).lower(), title), str(key)]))
        pattern = re.compile(rf'^## (?:{names})[ \t]*\n.*?(?=^## |\Z)', re.M | re.S | re.I)
        section = f'## {title}\n{body}\n\n'
        if pattern.search(text):
            text = pattern.sub(lambda _m: section, text, count=1)
        else:
            text = text.rstrip() + ('\n\n' if text.strip() else '') + section
    if add:
        lines = '\n'.join(a if a.startswith('- ') else f'- {a}' for a in add)
        notes = re.compile(r'^## (?:Notes|Notizen)[ \t]*\n.*?(?=^## |\Z)', re.M | re.S)
        found = notes.search(text)
        if found:
            text = text[:found.end()].rstrip() + '\n' + lines + '\n\n' + text[found.end():]
        else:
            text = text.rstrip() + ('\n\n' if text.strip() else '') + '## Notes\n' + lines
    return text.strip()


class Notepad:
    def __init__(self, path: Path | None = None):
        """``path``: the Markdown file (run directory: notepad.md); the JSON notepad of an older session
        is the file of the same name with .json."""
        self.path = Path(path).with_suffix('.md') if path else None
        self.text = ''
        self.revision = 0
        self.migrated = False  # read from the JSON notepad of kcode ≤ 0.3 in this start
        if self.path is None:
            return
        path, old = self.path, self.path.with_suffix('.json')
        if path.is_file():
            self.text = path.read_text(encoding='utf-8')
            self.revision = 1 if self.text else 0
        elif old.is_file():  # a session of kcode ≤ 0.3: its notes go on as text
            try:
                data = json.loads(old.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                data = {}
            self.text = migrate_old(data) if isinstance(data, dict) else ''
            self.revision = int(data.get('revision') or 0) if isinstance(data, dict) else 0
            self.migrated = True
            self.save()

    def write(self, text: Any) -> str:
        """Replace the working state; returns the confirmation (the caller adds the system facts)."""
        if isinstance(text, OldSections):
            text = _merge(self.text, text, text.add)
        text = _text(text).strip()
        if not text:
            return EMPTY_CALL_HINT
        self.text = text
        self.revision += 1
        self.save()
        note = (f' Note: it is large ({len(text)} characters) and is in the prompt after every context boundary – '
                'summarize what is done.' if len(text) > LARGE_CHARS else '')
        return f'Notepad saved (revision {self.revision}, {len(text)} characters).{note}'

    def save(self) -> None:
        if self.path:
            self.path.write_text(self.text, encoding='utf-8')

    def render(self) -> str:
        return self.text if self.text.strip() else '(notepad empty)'
