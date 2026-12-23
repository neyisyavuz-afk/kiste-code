"""Project instructions read at the start, plus directory hints on first touch.

Taken over from Hermes-Agent ``agent/prompt_builder.py`` / ``agent/subdirectory_hints.py`` (MIT):
* At the start exactly one kind of project file is loaded, the first that exists in the repo
  root: ``.kcode.md``/``KCODE.md``, then ``AGENTS.md`` (``AGENTS.override.md`` wins), then
  ``CLAUDE.md``, then ``.cursorrules``. Additionally the user's own
  ``~/.config/kcode/instructions.md`` (personal preferences for every project). Both go into the
  system prompt once – it stays byte-identical for the whole run (prefix cache).
* A file larger than ``instructions_chars`` keeps 70 % head and 20 % tail with a ``read_file``
  pointer to the middle; nothing disappears silently.
* Subdirectory files (``AGENTS.md``/``CLAUDE.md``/``.kcode.md`` below the root) are not put into
  the system prompt; the first time a tool touches that directory, the file is appended to that
  tool result, once per directory.
"""
from __future__ import annotations

from pathlib import Path
from typing import Iterable, Optional

ROOT_KINDS = (('.kcode.md', 'KCODE.md', '.kch.md', 'KCH.md'), ('AGENTS.override.md', 'AGENTS.md', 'agents.md'), ('CLAUDE.md', 'claude.md'),
              ('.cursorrules',))
SUBDIR_NAMES = ('.kcode.md', '.kch.md', 'AGENTS.override.md', 'AGENTS.md', 'CLAUDE.md')


def user_instructions_path() -> Path:
    from .config import config_dir
    return config_dir() / 'instructions.md'


def _fit(text: str, limit: int, where: str, store=None) -> str:
    """70 % head and 20 % tail in whole lines; the middle is named with the call that shows it: the text as shown
    (front matter removed) in the output store (``read_output``), so the line numbers fit and a file outside the
    workspace (the personal instructions) needs no path permission; without a store ``read_file`` (repository)."""
    if len(text) <= limit:
        return text
    lines = text.split('\n')
    head_n, used = 0, 0
    while head_n < len(lines) and used + len(lines[head_n]) + 1 <= limit * 7 // 10:
        used += len(lines[head_n]) + 1
        head_n += 1
    tail_n, used = 0, 0
    while tail_n < len(lines) - head_n and used + len(lines[-1 - tail_n]) + 1 <= limit * 2 // 10:
        used += len(lines[-1 - tail_n]) + 1
        tail_n += 1
    head_n = max(head_n, 1)
    head, tail = '\n'.join(lines[:head_n]), '\n'.join(lines[len(lines) - tail_n:]) if tail_n else ''
    cut_line = len(head) > limit * 7 // 10
    if cut_line:  # one very long first line: its start, said as cut
        head = head[:limit * 7 // 10] + '…'
    skipped = len(lines) - head_n - tail_n
    if store is not None:
        ident = store.keep(text, f'Instructions {where}')
        call = f"read_output(id='{ident}', offset={1 if cut_line else head_n + 1})"
    else:
        call = f'read_file(path={where!r}, offset={1 if cut_line else head_n + 1})'
    if cut_line:
        middle = f'first line cut at {limit * 7 // 10} chars' + (f'; {skipped} lines skipped' if skipped else '')
    else:
        middle = f'{skipped} lines skipped'
    return f'{head}\n…[{middle} – read with {call}]…\n{tail}'


def in_project(path: Path, repo: Path) -> bool:
    """A file of the project, not a link that leads out of it or into a hidden store: what kcode reads by itself goes to
    the model without a question."""
    from .sandbox import hidden_paths
    real = path.resolve()
    return real.is_relative_to(repo.resolve()) and not any(real.is_relative_to(root) for root in hidden_paths())


def _filled(path: Path) -> bool:
    return path.is_file() and path.stat().st_size > 0


def _strip_frontmatter(text: str) -> str:
    if text.startswith('---\n'):
        end = text.find('\n---', 4)
        if end > 0:
            return text[end + 4:].lstrip('\n')
    return text


def project_instructions(repo: Path, limit: int, store=None) -> tuple[str, list[str]]:
    """(text for the system prompt, file names used)."""
    parts: list[str] = []
    used: list[str] = []
    user = user_instructions_path()
    if user.is_file():
        text = user.read_text(encoding='utf-8', errors='replace').strip()
        if text:
            parts.append(f'## Personal instructions ({user})\n{_fit(text, limit, str(user), store)}')
            used.append(str(user))
    for kind in ROOT_KINDS:
        files = [repo / n for n in kind if _filled(repo / n)]
        used += [f'{f.name} (not read: a link out of the project)' for f in files if not in_project(f, repo)]
        found = next((f for f in files if in_project(f, repo)), None)
        if found:
            text = _strip_frontmatter(found.read_text(encoding='utf-8', errors='replace')).strip()
            parts.append(f'## Project instructions ({found.name})\n{_fit(text, limit, found.name, store)}')
            used.append(found.name)
            break
    return '\n\n'.join(parts), used


class DirectoryHints:
    """Instruction files of subdirectories, appended once to the first tool result touching them."""

    def __init__(self, repo: Path, limit: int, enabled: bool = True, store=None):
        self.repo = Path(repo).resolve()
        self.limit = limit
        self.store = store
        self.enabled = enabled
        self.seen: set[Path] = {self.repo}

    def reset(self) -> None:
        self.seen = {self.repo}

    def for_paths(self, paths: Iterable[str]) -> str:
        if not self.enabled:
            return ''
        out: list[str] = []
        for raw in paths:
            if not isinstance(raw, str) or not raw.strip():
                continue
            full = (self.repo / raw).resolve() if not Path(raw).is_absolute() else Path(raw).resolve()
            if self.repo not in full.parents and full != self.repo:
                continue
            folder = full if full.is_dir() else full.parent
            chain: list[Path] = []
            while folder != self.repo and self.repo in folder.parents:
                chain.append(folder)
                folder = folder.parent
            for directory in reversed(chain):
                if directory in self.seen:
                    continue
                self.seen.add(directory)
                hint = self._hint(directory)
                if hint:
                    out.append(hint)
        return '\n\n'.join(out)

    def _hint(self, directory: Path) -> Optional[str]:
        for name in SUBDIR_NAMES:
            path = directory / name
            if _filled(path) and in_project(path, self.repo):
                rel = str(path.relative_to(self.repo))
                text = _strip_frontmatter(path.read_text(encoding='utf-8', errors='replace')).strip()
                return f'[Instructions for {directory.relative_to(self.repo)}/ from {rel} – apply to work in this directory]\n' \
                       + _fit(text, self.limit, rel, self.store)
        return None
