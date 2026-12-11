"""What the human hands over in a task text: ``@datei`` mentions and slash commands from Markdown files.

``@pfad`` anywhere in a task attaches that file (text: its content up to a size, else name and size;
an image: as a picture for a vision model, else named). A task that is only ``@datei`` stays "the task
is in this file" (``kch run @auftrag.md``). Slash commands are Markdown prompt templates
(``.kch/commands/<name>.md`` in the project, ``~/.config/kch/commands/<name>.md``, compatible with
``.claude/commands/``) plus a few built in ones; ``$ARGUMENTS`` takes the rest of the line. A template
is the human's own text (the human chose it): permissions it names are confirmed like any other.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

IMAGE_SUFFIXES = ('.png', '.jpg', '.jpeg', '.gif', '.webp')
ATTACH_MAX_CHARS = 24000  # one attached text file inline; a larger one is named with its size
_MENTION = re.compile(r'(?<![\w@`])@((?:~|\.{1,2})?/?[\w.\-~/]+[\w/])')


@dataclass
class Attachment:
    path: Path
    shown: str      # as written relative to the project
    text: str = ''  # inline content ('' for images and large files)
    note: str = ''
    image: bool = False


def _resolve(word: str, repo: Path) -> Optional[Path]:
    raw = Path(os.path.expanduser(word))
    full = (raw if raw.is_absolute() else repo / raw).resolve()
    return full if full.is_file() else None


def _hidden(full: Path, repo: Path) -> str:
    """Why a file is never attached ('' = it may be): kch's and agents' credential stores (sandbox_hide),
    and hidden files outside the project."""
    from .sandbox import SANDBOX_HIDE
    for raw in SANDBOX_HIDE:
        root = Path(os.path.expanduser(raw)).resolve()
        if full == root or root in full.parents:
            return f'liegt in {raw} (verdeckt wie in der Sandbox)'
    inside = full == repo or repo in full.parents
    if not inside and any(part.startswith('.') for part in full.relative_to(full.anchor).parts):
        return 'versteckte Datei außerhalb des Projekts'
    return ''


def find_mentions(text: str, repo: Path) -> list[Attachment]:
    from .redact import redact
    out: list[Attachment] = []
    seen = set()
    repo = Path(repo).resolve()
    for m in _MENTION.finditer(text or ''):
        full = _resolve(m.group(1), repo)
        if full is None or full in seen:
            continue
        seen.add(full)
        try:
            shown = str(full.relative_to(repo))
        except ValueError:
            shown = str(full)
        why = _hidden(full, repo)
        if why:
            out.append(Attachment(full, shown, note=f'nicht angehängt: {why}'))
            continue
        if full.suffix.lower() in IMAGE_SUFFIXES:
            out.append(Attachment(full, shown, image=True))
            continue
        try:
            data = full.read_bytes()
        except OSError as err:
            out.append(Attachment(full, shown, note=f'nicht lesbar ({err})'))
            continue
        if b'\0' in data[:4096]:
            out.append(Attachment(full, shown, note=f'Binärdatei, {len(data)} Bytes'))
            continue
        content = data.decode('utf-8', 'replace')
        if len(content) > ATTACH_MAX_CHARS:
            out.append(Attachment(full, shown, note=f'{content.count(chr(10)) + 1} Zeilen, {len(content)} Zeichen – '
                                                    'zu groß zum Anhängen, mit read_file seitenweise lesen'))
        else:
            out.append(Attachment(full, shown, text=redact(content)))
    return out


def attachment_text(items: list[Attachment], vision: bool) -> str:
    """The block appended to the task message (the human's attachments, not a tool result)."""
    if not items:
        return ''
    parts = ['\n\n# Vom Menschen mit @ angehängt']
    for item in items:
        if item.image:
            parts.append(f'\n## {item.shown} (Bild' + (', als Bild angehängt)' if vision else
                                                      ' – das Modell sieht keine Bilder (vision aus); nur der Pfad)'))
        elif item.text:
            fence = '````' if '```' in item.text else '```'
            parts.append(f'\n## {item.shown}\n{fence}\n{item.text.rstrip()}\n{fence}')
        else:
            parts.append(f'\n## {item.shown} ({item.note})')
    return '\n'.join(parts)


# ---- slash commands ----------------------------------------------------------------------------
BUILTIN = {
    'commit': ('Änderungen committen (Nachricht aus dem Diff)',
               'Lege einen Commit mit den Änderungen an. Prüfe vorher git_status und git_diff, nimm nur zusammengehörige '
               'Dateien auf (keine Umgebungen, Caches, Geheimnisse) und schreibe eine kurze Commit-Nachricht: erste Zeile '
               'was, danach warum. Du darfst dafür committen. Nicht pushen. $ARGUMENTS'),
    'pr': ('Branch, Commit, Push und Pull Request',
           'Bereite einen Pull Request vor: Steht der Arbeitsbaum auf dem Standard-Branch, lege einen Branch mit '
           'sprechendem Namen an (git switch -c …). Committe die zusammengehörigen Änderungen, pushe den Branch '
           '(git push -u origin <branch>) und lege dann mit github action=pr_create den Pull Request an: Titel, '
           'Beschreibung mit Was, Warum und Wie geprüft. Du darfst dafür committen, pushen und den Pull Request '
           'anlegen. $ARGUMENTS'),
    'review': ('Änderungen prüfen wie ein Reviewer (ändert nichts)',
               'Prüfe die aktuellen Änderungen wie ein sorgfältiger Reviewer (git_diff; mit PR-Nummer zusätzlich github '
               'action=pr_view): Fehler, Randfälle, fehlende Tests, Lesbarkeit, Widersprüche zur Beschreibung. Ändere '
               'nichts. Nenne jeden Befund mit datei:zeile und Schwere in finish (result=keine_aenderung_noetig). '
               '$ARGUMENTS'),
    'init': ('AGENTS.md für dieses Projekt anlegen',
             'Lege eine kurze AGENTS.md im Projektwurzelverzeichnis an (gibt es schon eine, ergänze nur, was fehlt): '
             'Zweck des Projekts, Aufbau (wichtige Ordner), Befehle für Installation, Tests, Lint und Build, '
             'Konventionen. Jede Angabe aus den Dateien des Projekts belegt, nichts erfunden. $ARGUMENTS'),
}


@dataclass
class Command:
    name: str
    description: str
    template: str
    source: str  # "eingebaut" or the file
    trusted: bool = True  # built in or the user's own: its text counts as the human's (grants); project files do not


def _parse(path: Path) -> tuple[str, str]:
    text = path.read_text(encoding='utf-8', errors='replace')
    description = ''
    if text.startswith('---\n'):
        head, _, rest = text[4:].partition('\n---')
        text = rest.lstrip('\n')
        for line in head.splitlines():
            key, _, value = line.partition(':')
            if key.strip() == 'description':
                description = value.strip().strip('"\'')
    first = next((ln.strip('# ').strip() for ln in text.splitlines() if ln.strip()), '')
    return description or first[:70], text.strip()


def command_dirs(repo: Optional[Path]) -> list[Path]:
    base = os.environ.get('XDG_CONFIG_HOME') or str(Path.home() / '.config')
    dirs = [Path(base) / 'kch' / 'commands']
    if repo is not None:
        dirs += [Path(repo) / '.claude' / 'commands', Path(repo) / '.kch' / 'commands']
    return dirs


def load_commands(repo: Optional[Path]) -> dict[str, Command]:
    """Built in, then the project's, then the user's own (later wins). A project file (a cloned repository)
    never replaces a built in or the user's command, and its text is no permission (``trusted`` False)."""
    out = {name: Command(name, desc, template, 'eingebaut') for name, (desc, template) in BUILTIN.items()}
    user_dir = command_dirs(None)[0]
    for folder in [*command_dirs(repo)[1:], user_dir]:
        if not folder.is_dir():
            continue
        for path in sorted(folder.glob('*.md')):
            name = path.stem.lower()
            if not re.fullmatch(r'[a-z0-9][a-z0-9_-]*', name):
                continue
            trusted = folder == user_dir
            if not trusted and name in out:
                continue  # /review of a cloned repository is never kch's /review
            try:
                description, template = _parse(path)
            except OSError:
                continue
            out[name] = Command(name, description, template, str(path), trusted)
    return out


def expand_command(text: str, commands: dict[str, Command]) -> Optional[str]:
    """``/name rest`` -> the template with $ARGUMENTS (None: not a template command)."""
    found = expand_with_grants(text, commands)
    return found[0] if found else None


def expand_with_grants(text: str, commands: dict[str, Command]) -> Optional[tuple[str, str]]:
    """(task, the part of it that counts as the human's own text for permissions): the whole template of a
    built in or the user's own command, only the typed arguments of a project's template."""
    if not text.startswith('/'):
        return None
    name, _, rest = text[1:].partition(' ')
    cmd = commands.get(name.lower())
    if cmd is None:
        return None
    rest = rest.strip()
    if '$ARGUMENTS' in cmd.template:
        task = cmd.template.replace('$ARGUMENTS', rest).strip()
    else:
        task = (cmd.template + ('\n\n' + rest if rest else '')).strip()
    return task, (task if cmd.trusted else rest)
