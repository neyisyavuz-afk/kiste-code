"""What the human hands over in a task text: ``@file`` mentions and slash commands from Markdown files.

``@path`` anywhere in a task attaches that file (text: its content up to a size, else name and size;
an image: as a picture for a vision model, else named). A task that is only ``@file`` stays "the task
is in this file" (``kcode run @task.md``). Slash commands are Markdown prompt templates
(``.kcode/commands/<name>.md`` in the project, ``~/.config/kcode/commands/<name>.md``, compatible with
``.claude/commands/``) plus a few built in ones; ``$ARGUMENTS`` takes the rest of the line. A template
is the human's own text (the human chose it): permissions it names are confirmed like any other.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from .instructions import in_project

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
    """Why a file is never attached ('' = it may be): kcode's and agents' credential stores (sandbox_hide),
    and hidden files outside the project."""
    from .sandbox import hidden_paths
    for root in hidden_paths():
        if full.is_relative_to(root):
            return f'inside {root} (hidden as in the sandbox)'
    inside = full == repo or repo in full.parents
    if not inside and any(part.startswith('.') for part in full.relative_to(full.anchor).parts):
        return 'hidden file outside the project'
    return ''


def find_mentions(text: str, repo: Path, own: Optional[str] = None) -> list[Attachment]:
    """The files a task names with @. ``own``: the part the human typed, when the rest is a project's slash
    template – a template attaches files of its project only."""
    from .redact import redact
    out: list[Attachment] = []
    seen = set()
    repo = Path(repo).resolve()
    for m in _MENTION.finditer(text or ''):
        full = _resolve(m.group(1), repo)
        if full is None or full in seen:
            continue
        seen.add(full)
        inside = full.is_relative_to(repo)
        shown = str(full.relative_to(repo)) if inside else str(full)
        typed = own is None or full in {_resolve(n.group(1), repo) for n in _MENTION.finditer(own)}
        why = _hidden(full, repo) or ('' if inside or typed else 'outside the project, named by a project command')
        if why:
            out.append(Attachment(full, shown, note=f'not attached: {why}'))
            continue
        if full.suffix.lower() in IMAGE_SUFFIXES:
            out.append(Attachment(full, shown, image=True))
            continue
        try:
            data = full.read_bytes()
        except OSError as err:
            out.append(Attachment(full, shown, note=f'not readable ({err})'))
            continue
        if b'\0' in data[:4096]:
            out.append(Attachment(full, shown, note=f'binary file, {len(data)} bytes'))
            continue
        content = data.decode('utf-8', 'replace')
        if len(content) > ATTACH_MAX_CHARS:
            out.append(Attachment(full, shown, note=f'{content.count(chr(10)) + 1} lines, {len(content)} characters – '
                                                    'too large to attach; read it page by page with read_file'))
        else:
            out.append(Attachment(full, shown, text=redact(content)))
    return out


ATTACHED_HEAD = '\n\n# Attached by the human with @'


def attachment_text(items: list[Attachment], vision: bool) -> str:
    """The block appended to the task message (the human's attachments, not a tool result)."""
    if not items:
        return ''
    parts = [ATTACHED_HEAD]
    for item in items:
        if item.image:
            parts.append(f'\n## {item.shown} (image' + (', attached as an image)' if vision else
                                                       ' – the model sees no images (vision off); path only)'))
        elif item.text:
            fence = '````' if '```' in item.text else '```'
            parts.append(f'\n## {item.shown}\n{fence}\n{item.text.rstrip()}\n{fence}')
        else:
            parts.append(f'\n## {item.shown} ({item.note})')
    return '\n'.join(parts)


# ---- slash commands ----------------------------------------------------------------------------
BUILTIN = {
    'commit': ('commit changes (message from the diff)',
               'Make a commit with the changes. Check git_status and git_diff first, take only related '
               'files (no environments, caches, secrets) and write a short commit message: first line '
               'what, then why. You may commit for this. Do not push. $ARGUMENTS'),
    'pr': ('branch, commit, push and pull request',
           'Prepare a pull request: if the working tree is on the default branch, create a branch with '
           'a telling name (git switch -c …). Commit the related changes, push the branch '
           '(git push -u origin <branch>) and then create the pull request with github action=pr_create: title, '
           'description with what, why and how it was checked. You may commit, push and create the pull request '
           'for this. $ARGUMENTS'),
    'review': ('review changes like a reviewer (changes nothing)',
               'Review the current changes like a careful reviewer (git_diff; with a PR number also github '
               'action=pr_view): bugs, edge cases, missing tests, readability, contradictions to the description. Change '
               'nothing. Name every finding with file:line and severity in '
               'finish(summary="…", result="no_change_needed"). $ARGUMENTS'),
    'init': ('create AGENTS.md for this project',
             'Create a short AGENTS.md in the project root (if one exists, only add what is missing): '
             'purpose of the project, structure (important folders), commands for install, tests, lint and build, '
             'conventions. Back every statement with the project files, invent nothing. $ARGUMENTS'),
}


@dataclass
class Command:
    name: str
    description: str
    template: str
    source: str  # 'built-in' or the file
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
    from .config import config_dir
    dirs = [config_dir() / 'commands']
    if repo is not None:
        dirs += [Path(repo) / '.claude' / 'commands', Path(repo) / '.kch' / 'commands', Path(repo) / '.kcode' / 'commands']
    return dirs


def load_commands(repo: Optional[Path]) -> dict[str, Command]:
    """Built in, then the project's, then the user's own (later wins). A project file (a cloned repository)
    never replaces a built in or the user's command, and its text is no permission (``trusted`` False)."""
    out = {name: Command(name, desc, template, 'built-in') for name, (desc, template) in BUILTIN.items()}
    user_dir = command_dirs(None)[0]
    for folder in [*command_dirs(repo)[1:], user_dir]:
        if not folder.is_dir():
            continue
        for path in sorted(folder.glob('*.md')):
            name = path.stem.lower()
            if not re.fullmatch(r'[a-z0-9][a-z0-9_-]*', name):
                continue
            trusted = folder == user_dir
            if not trusted and (name in out or not in_project(path, repo)):
                continue  # /review of a cloned repository is never kcode's /review
            try:
                description, template = _parse(path)
            except OSError:
                continue
            out[name] = Command(name, description, template, str(path), trusted)
    return out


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
