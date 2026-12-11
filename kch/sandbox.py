"""Workspace confinement, the shell policy and the human's grants.

Principle (user decision 2026-11-24): security must not get in the way of normal coding work.
Everything a developer does every day runs without a question: shell, tests, package installs in
the project/venv and the usual tool caches, network, servers, git read operations, branches,
staging, deleting and overwriting files inside the repository (each task has an undo snapshot).
Only actions that can do real damage outside the repository's normal work ask the human:
deleting outside the repository (or the repository / its ``.git`` as a whole), discarding
uncommitted work (``git reset --hard``, ``clean``, ``checkout -- …``, ``restore``, ``stash``),
commits, pushes and history rewrites, ``sudo``, system services, disks, global installs and
running a downloaded script.

* Grants: the human can permit such actions for the session – on the command line
  (``--allow sudo,force-push,outside:/etc/nginx``), in the user config (``grants``) or in their own
  task/chat message ("du darfst sudo verwenden"). A grant from free text is confirmed once in
  the terminal. Only the human's messages count – never model output, tool results, files or web
  pages (prompt injection).
* Paths: file tools stay inside the repository (plus granted ``outside:`` paths). Deleting below
  ``/tmp`` is ordinary work only for what this session created itself (or what does not exist).
* Network off: one local network namespace per session (``LocalNet``) for commands, background
  processes and the browser, so localhost works between them and nothing outside is reachable.
* Sandbox (bubblewrap, when available): system read-only, repository, ``/tmp`` and the usual
  toolchain directories writable, so builds and installs behave as without a sandbox. ``.git`` is a
  mount point (cannot be swapped), its hooks are read-only, and after each command a guard reverts
  ``.git/config`` entries that would execute commands outside the sandbox (``core.fsmonitor``,
  ``core.pager``, aliases with ``!``, filters …) and a planted ``commondir``.
* ``sudo`` (approved or granted) runs outside the sandbox with the user's terminal, so sudo asks for
  the password there itself; kch never sees, stores or logs it.

Patterns are adapted from Hermes-Agent ``tools/approval_detection.py`` (``DANGEROUS_PATTERNS``).
"""
from __future__ import annotations

import glob
import json
import os
import re
import select
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import weakref
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from .permissions import ESCALATION

# ``git`` with its global options (``-C dir``, ``-c key=val``, ``--no-pager``) before the subcommand.
_GIT = r'\bgit(?:\s+-[Cc]\s+\S+|\s+--[\w-]+(?:=\S+)?)*\s+'
_END = r'(?![\w-])'
_ARGS = r'[^\n;&|]*'  # the rest of one simple command
_CMD = r'(?:^|[;&|(`\n]\s*|\$\(\s*|\bxargs\s+(?:-\S+\s+)*|\bexec\s+|\bnohup\s+|\btime\s+|\benv\s+(?:\w+=\S*\s+)*)'  # command position

# Grant names (what a human can permit for the session) and what they mean.
GRANTS = {
    'discard': 'Änderungen verwerfen (git reset --hard/clean/checkout --/restore/stash)',
    'commit': 'Commits und Tags anlegen',
    'push': 'git push (ohne --force)',
    'force-push': 'git push --force (und normales push)',
    'history': 'Historie umschreiben (rebase, merge, cherry-pick, revert, Branch löschen …)',
    'delete-outside': 'Löschen außerhalb des Repositorys',
    'sudo': 'sudo/su',
    'system': 'Systemdienste, Prozesse anderer, Datenträger',
    'global-install': 'globale Paketinstallation',
    'remote-script': 'heruntergeladenes Skript direkt ausführen (curl … | sh)',
    'github': 'auf GitHub veröffentlichen (PR anlegen/mergen, Issue, Kommentar, Release, Workflow starten)',
    'all': 'alles (außer deny_commands)',
}
# (pattern, reason, safe alternative, grant)
RISKY_PATTERNS: list[tuple[str, str, str, str]] = [
    (_GIT + r'stash' + _END + r'(?!\s+(list|show)' + _END + r')', 'git stash versteckt Änderungen',
     'git_diff ansehen, gezielt edit_file', 'discard'),
    (_GIT + r'reset' + _END + _ARGS + r'\s--(hard|merge|keep)' + _END, 'git reset --hard verwirft Änderungen',
     'gezielt einzelne Stellen zurückändern', 'discard'),
    (_GIT + r'clean' + _END + r'(?!' + _ARGS + r'\s(-n|--dry-run)' + _END + r')', 'git clean löscht unversionierte Dateien',
     'erst git clean -n, dann gezielt löschen', 'discard'),
    (_GIT + r'checkout' + _END + _ARGS + r'(\s--(\s|$)|\s\.(\s|$)|\s-f' + _END + r'|\s--force' + _END + r')',
     'git checkout -- verwirft Änderungen an Dateien', 'edit_file für die betroffene Stelle', 'discard'),
    (_GIT + r'restore' + _END + r'(?!' + _ARGS + r'--staged' + _END + r')', 'git restore verwirft Änderungen',
     'edit_file für die betroffene Stelle', 'discard'),
    (_GIT + r'switch' + _END + _ARGS + r'\s(--discard-changes|-f|--force)' + _END, 'git switch verwirft Änderungen',
     'erst Änderungen sichern', 'discard'),
    (_GIT + r'push' + _END + _ARGS + r'(\s-f' + _END + r'|\s--force|\s\+\S)', 'git push --force überschreibt den Remote',
     'normales push nach Absprache', 'force-push'),
    (_GIT + r'push' + _END, 'git push veröffentlicht Commits', 'Änderungen im Arbeitsbaum lassen; Mensch entscheidet', 'push'),
    (_GIT + r'(commit|tag)' + _END, 'git commit/tag legt Commits an', 'Änderungen im Arbeitsbaum lassen; Mensch committet',
     'commit'),
    (_GIT + r'(rebase|merge|cherry-pick|revert|am|filter-branch|filter-repo|gc|update-ref|worktree\s+remove|reflog\s+(?:expire|delete))' + _END,
     'verändert die Historie', 'Änderungen im Arbeitsbaum lassen; Mensch entscheidet', 'history'),
    (_GIT + r'branch' + _END + _ARGS + r'\s(?-i:-D|-f|--force)' + _END, 'git branch -D löscht einen Branch', 'Branch stehen lassen',
     'history'),
    (ESCALATION.pattern, 'Root-Rechte', 'ohne Root arbeiten oder den Menschen fragen', 'sudo'),
    # every gh call that is not a known reading one (view/list/status/checks/diff/log, search, api GET)
    (r'(?:^|[^\w.-])gh\s+(?!api\b|status\b|search\b|browse\b|help\b|version\b|--version\b|auth\s+status\b|'
     r'[\w-]+\s+(?:view|list|status|checks|diff|log|watch)\b)[\w-]+'
     r'|(?:^|[^\w.-])gh\s+api\b[^\n;&|]*(-X\s*|--method[=\s]+)(POST|PATCH|PUT|DELETE)\b'
     r'|(?:^|[^\w.-])gh\s+api\b[^\n;&|]*\s(-f|-F|--field|--raw-field|--input)\s',
     'veröffentlicht oder ändert auf GitHub im Namen des Menschen', 'github action=… zum Lesen; Veröffentlichen nach Absprache',
     'github'),
    (_CMD + r'(systemd-run|machinectl|pkexec)\b', 'Befehl außerhalb der Sandbox über den Systemdienst',
     'direkt im Repository ausführen', 'system'),
    (r'(^|[;&|]\s*)mkfs\b|(^|[;&|]\s*)dd\s+[^\n]*of=/dev/|>\s*/dev/(sd|nvme|hd)', 'Datenträger-Schreibzugriff',
     'nicht nötig für Coding', 'system'),
    (r'\b(curl|wget)\b[^\n]*\|\s*(sudo\s+)?(ba|z|da|k)?sh\b', 'entfernten Inhalt direkt ausführen',
     'erst herunterladen und lesen', 'remote-script'),
    (r'\bsystemctl\s+(-[^\s]+\s+)*(stop|restart|disable|mask|start|enable|kill)\b', 'Systemdienst steuern',
     'Dienste nicht anfassen', 'system'),
    (r'\b(kill\s+-9\s+-1|killall|pkill)\b|\bshutdown\b|\breboot\b', 'fremde Prozesse/System beenden',
     'eigenen Prozess gezielt beenden (proc_stop)', 'system'),
    (r':\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:', 'Fork-Bombe', '—', 'system'),
    (r'\b(pip|pip3|npm|pnpm|yarn|cargo)\s+(install|add|uninstall|remove|i)\b[^\n]*(\s-g\b|--global\b|--user\b|--break-system-packages)',
     'globale Paketinstallation', 'virtuelle Umgebung/Projektordner nutzen', 'global-install'),
]
_COMPILED = [(re.compile(p, re.I), reason, alt, grant) for p, reason, alt, grant in RISKY_PATTERNS]
_SEGMENTS = re.compile(r'\|\||&&|[;|&\n()`]|\$\(|[<>]\(')


@dataclass
class Finding:
    reason: str
    alternative: str
    grant: str
    key: str  # what an "always" approval covers: reason + matched words


def _words(segment: str) -> list[str]:
    try:
        return shlex.split(segment)
    except ValueError:
        return segment.split()


# Words before the command proper: wrappers, and shell keywords that open a block (``do rm -rf …``).
_PREFIXES = ('sudo', 'command', 'nice', 'time', 'nohup', 'exec', 'doas', 'do', 'then', 'else', '{', '!')


def _strip_prefix(words: list[str]) -> list[str]:
    while words and (words[0] in _PREFIXES or ('=' in words[0] and not words[0].startswith('-'))):
        words = words[1:]
    return words


def _find_paths(words: list[str]) -> list[str]:
    paths = []
    for w in words[1:]:
        if w.startswith(('-', '(', '!')):
            break
        paths.append(w)
    return paths or ['.']


# A path that ``mktemp`` (without -u) created earlier in the same command: new and the session's
# own. Stands for the value of the variable it was assigned to; the NUL cannot appear in a command.
_MKTEMP_ROOT = Path('/\0kch-mktemp')
_ASSIGN_OPEN = re.compile(r'^(?:(?:export|local|declare|readonly)\s+)?([A-Za-z_]\w*)=["\']?$')
_ASSIGN = re.compile(r'^([A-Za-z_]\w*)=(.*)$', re.S)
_VAR = re.compile(r'\$\{([A-Za-z_]\w*)\}|\$([A-Za-z_]\w*)')
_REBIND = re.compile(r'\s*(read|unset|mapfile|readarray|getopts|printf|for|select|declare|local|export|typeset|let)\b')
# Exactly NAME=$(mktemp [options]) (or the backtick / quoted form), nothing else in the substitution
# and nothing attached after it: only then is the value the new path itself.
_MKTEMP_OPTS = r'((?:\s+[-\w.%/=,+]+)*)'
_MKTEMP_ASSIGN = re.compile(r'(?<![\w$])([A-Za-z_]\w*)=(?:\$\(\s*mktemp' + _MKTEMP_OPTS + r'\s*\)|`\s*mktemp'
                            + _MKTEMP_OPTS + r'\s*`|"\$\(\s*mktemp' + _MKTEMP_OPTS + r'\s*\)")(?=[\s;&|]|$)')


def _mark_mktemp(command: str) -> str:
    """The command with every exact ``NAME=$(mktemp …)`` replaced by a literal assignment of a
    sentinel path (mktemp creates a new, unique path; ``-u`` only prints a name and is left as is)."""
    made = 0

    def mark(m: re.Match) -> str:
        nonlocal made
        opts = (m.group(2) or m.group(3) or m.group(4) or '').split()
        if any(re.match(r'-[A-Za-z]*u', o) or o == '--dry-run' for o in opts):
            return m.group(0)
        made += 1
        return f'{m.group(1)}={_MKTEMP_ROOT}/\0{made}'
    return _MKTEMP_ASSIGN.sub(mark, command)


def _expand(word: str, values: dict) -> Optional[str]:
    """``word`` with the variables assigned earlier in the same command filled in; None when one is
    unknown (from outside the command, or assigned something not known)."""
    if '`' in word or '$(' in word:
        return None
    missing = False

    def fill(m: re.Match) -> str:
        nonlocal missing
        value = values.get(m.group(1) or m.group(2))
        if value is None:
            missing = True
            return ''
        return value
    out = _VAR.sub(fill, word)
    return None if missing or '$' in out else out


def _delete_targets(command: str, repo: Path) -> list[tuple[str, str, bool, Optional[Path]]]:
    """(as written, resolved, whole, base) of every deletion: ``rm``/``rmdir``/``shred``/``unlink``,
    ``find … -delete`` / ``-exec rm``, ``… | xargs rm``. Variables assigned earlier in the same
    command are filled in (``d=$(mktemp -d) && rm -rf $d``); an unknown one stays as written.
    ``whole`` = the path itself goes (rm), not only matches below it (find). ``base`` is the working
    directory the path is relative to (after ``cd``); None = unknown."""
    out: list[tuple[str, str, bool, Optional[Path]]] = []
    base: Optional[Path] = repo
    previous: list[str] = []
    values: dict[str, Optional[str]] = {}  # None = assigned, but to something unknown
    pending = ''  # NAME= directly before a command substitution: its value is unknown

    def target(word: str) -> tuple[str, str]:
        resolved = _expand(word, values) if '$' in word else word
        return word, word if resolved is None else resolved
    for segment in _SEGMENTS.split(_mark_mktemp(command)):
        opened = _ASSIGN_OPEN.match(segment.strip())
        if pending:
            values[pending] = None
            pending = ''
        if opened:
            pending = opened.group(1)
            continue
        words = _words(segment)
        declared = words[1:] if words and words[0] in ('export', 'local', 'declare', 'readonly') else words
        assigns = [_ASSIGN.match(w) for w in declared]
        if assigns and all(assigns):
            for m in assigns:  # a plain assignment (no command after it): remembered for later words
                values[m.group(1)] = _expand(m.group(2), values) if m.group(2) else None
            continue
        rebinds = _REBIND.match(segment)
        for name in list(values):
            if re.search(rf'(?<![\w$]){name}\+?=', segment) or (
                    rebinds and re.search(rf'(?<![\w${{/.-]){name}(?![\w/.-])', segment)):
                values[name] = None  # set another way (read, unset, for, printf -v, +=, …): unknown now
        words = _strip_prefix(words)
        if not words:
            continue
        if words[0] in ('cd', 'pushd'):
            raw = words[1] if len(words) > 1 else '~'
            _, resolved = target(raw)
            if base is None or '$' in resolved or '`' in resolved:
                base = None
            else:
                path = Path(os.path.expanduser(resolved))
                base = Path(os.path.normpath(path if path.is_absolute() else base / path))
        elif words[0] == 'xargs':
            rest = _strip_prefix([w for w in words[1:] if not w.startswith('-')])
            if rest and rest[0] in ('rm', 'rmdir', 'shred', 'unlink'):
                if previous and previous[0] == 'find':
                    out += [(*target(p), False, base) for p in _find_paths(previous)]
                else:
                    out.append(('(Eingabe von xargs)', '(Eingabe von xargs)', True, None))
        elif words[0] in ('rm', 'rmdir', 'shred', 'unlink'):
            out += [(*target(w), True, base) for w in words[1:] if not w.startswith('-')]
        elif words[0] == 'find' and ('-delete' in words or any(
                w in ('-exec', '-execdir', '-ok') and i + 1 < len(words) and words[i + 1] in ('rm', 'rmdir', 'shred')
                for i, w in enumerate(words))):
            out += [(*target(p), False, base) for p in _find_paths(words)]
        previous = words
    return out


def _git_words(segment: str) -> tuple[str, list[str]]:
    """(subcommand, its arguments) of a git command, else ('', [])."""
    words = _strip_prefix(_words(segment))
    if not words or words[0] != 'git':
        return '', []
    rest = words[1:]
    while rest and rest[0].startswith('-'):  # global options (-C dir, -c k=v)
        rest = rest[2:] if rest[0] in ('-C', '-c') else rest[1:]
    return (rest[0], rest[1:]) if rest else ('', [])


def _checkout_path(segment: str, repo: Path) -> Optional[str]:
    """``git checkout [rev] <path>`` (no ``--``) also overwrites the file: which path, if any."""
    sub, args = _git_words(segment)
    if sub != 'checkout' or any(w in ('-b', '-B', '--orphan') for w in args):
        return None
    for word in args:
        if not word.startswith('-') and word != '.' and (repo / word).exists():
            return word
    return None


def _reset_commit(segment: str, repo: Path) -> Optional[str]:
    """``git reset <commit>`` moves the branch (history); ``git reset [HEAD] <path>`` only unstages."""
    sub, args = _git_words(segment)
    if sub != 'reset' or '--' in args:
        return None
    words = [w for w in args if not w.startswith('-')]
    if not words or words == ['HEAD'] or words[0] == 'HEAD' and len(words) > 1:
        return None
    first = words[0]
    if (repo / first).exists():
        return None
    if re.search(r'[~^]|^[0-9a-f]{7,40}$|^@', first) or subprocess.run(
            ['git', '-c', 'core.fsmonitor=false', 'rev-parse', '-q', '--verify', first + '^{commit}'], cwd=repo,
            capture_output=True).returncode == 0:
        return first
    return None


_CONTAINER = re.compile(r'^(docker|podman|nerdctl)$')


def _container_risk(segment: str, repo: Path, allowed: list[Path]) -> Optional[str]:
    """A container with host privileges or a host directory outside the repository is root on the
    machine (docker group). Ordinary container use (compose up, run with the repo mounted) is fine."""
    words = _strip_prefix(_words(segment))
    if not words or not _CONTAINER.match(words[0]):
        return None
    for i, w in enumerate(words):
        nxt = words[i + 1] if i + 1 < len(words) else ''
        if w == '--privileged' or w.startswith(('--cap-add', '--device')):
            return w
        if re.fullmatch(r'--(pid|ipc|userns|uts)=host', w) or (w in ('--pid', '--ipc', '--userns', '--uts') and nxt == 'host'):
            return f'{w} host' if nxt == 'host' else w
        spec = None
        if w in ('-v', '--volume') and i + 1 < len(words):
            spec = words[i + 1].split(':')[0]
        elif w.startswith(('--volume=', '-v=')):
            spec = w.split('=', 1)[1].split(':')[0]
        elif w.startswith('--mount') :
            text = w.split('=', 1)[1] if '=' in w else (words[i + 1] if i + 1 < len(words) else '')
            m = re.search(r'(?:source|src)=([^,]+)', text)
            spec = m.group(1) if m else None
        if spec:
            spec = re.sub(r'^\$\{?PWD\}?', str(repo), spec)
        if spec and (spec.startswith(('/', '~', '.', '$')) and _outside(spec, repo, allowed, False, repo)):
            return f'{w} {spec}'
    return None


# Temp roots: deleting below them is free only for what this session created itself (or what does
# not exist); anything older there belongs to someone else (another project, the human) and asks.
TEMP_ROOTS = tuple(dict.fromkeys([Path('/tmp'), Path(tempfile.gettempdir())]))


def _temp_root(full: Path) -> Optional[Path]:
    return next((root for root in TEMP_ROOTS if full == root or root in full.parents), None)


def _matches(full: Path) -> list[str]:
    text = str(full)
    if glob.has_magic(text):
        return glob.glob(text)
    return [text] if os.path.lexists(text) else []


def _nothing_there(full: Path) -> bool:
    return not _matches(full)


def _outside(target: str, repo: Path, allowed: list[Path], whole: bool = True,
             base: Optional[Path] = None, own_temp: Optional[Callable[[Path], bool]] = None,
             shown: str = '') -> Optional[str]:
    """Why deleting ``target`` is not ordinary work inside the repository (None = fine).
    ``own_temp`` says whether a path below a temp root was created by this session; ``shown`` is
    the target as written (before variables were filled in)."""
    shown = shown or target
    if '$' in target or '`' in target:
        return f'{shown} (Variable, Ziel unbekannt)'
    path = Path(os.path.expanduser(target))
    if not path.is_absolute() and base is None:
        return f'{shown} (nach cd, Ziel unbekannt)'
    full = Path(os.path.normpath(path if path.is_absolute() else (base or repo) / path))
    if _MKTEMP_ROOT in full.parents and re.fullmatch('\0[0-9]+', full.relative_to(_MKTEMP_ROOT).parts[0]):
        return None  # exactly what mktemp made in this command, or something inside it (no ${d}x, no $d*)
    target = shown
    if full == repo and not whole:
        return None  # find . -name '*.pyc' -delete: only matches inside
    if full == repo or full in repo.parents:
        return f'{target} (das ganze Repository)'
    if full == repo / '.git' or (repo / '.git') in full.parents:
        return f'{target} (.git des Repositorys)'
    if repo in full.parents:
        return None
    for root in allowed:
        if full == root or root in full.parents:
            return None
    temp = _temp_root(full)
    if temp is not None and full != temp:
        real = Path(os.path.realpath(full)) if not glob.has_magic(str(full)) else full
        check = own_temp or _nothing_there
        if _temp_root(real) is not None and check(full) and (real == full or check(real)):
            return None
        return f'{target} (außerhalb des Repositorys; unter {temp} nicht von dieser Sitzung angelegt)'
    return f'{target} (außerhalb des Repositorys)'


def risky_findings(command: str, repo: Optional[Path] = None, allowed: Optional[list[Path]] = None,
                   own_temp: Optional[Callable[[Path], bool]] = None) -> list[Finding]:
    """Every risky part of a command (pattern matches, deletions outside the repository, file
    checkouts, branch resets, privileged containers)."""
    force = '|force' if re.search(r'\s(-f|--force\S*)(?=\s|$)', command) else ''
    found = []
    for pattern, reason, alt, grant in _COMPILED:
        for m in pattern.finditer(command):
            found.append(Finding(reason, alt, grant, f'{reason}|{" ".join(m.group(0).split())[:60]}{force}'))
    if repo is None:
        return found
    allowed = allowed or []
    for segment in _SEGMENTS.split(command):
        path = _checkout_path(segment, repo)
        if path:
            found.append(Finding(f'git checkout einer Datei verwirft ihre Änderungen ({path})',
                                 'edit_file für die betroffene Stelle', 'discard', f'checkout|{path}'))
        commit = _reset_commit(segment, repo)
        if commit:
            found.append(Finding(f'git reset auf {commit} versetzt den Branch', 'Historie stehen lassen', 'history',
                                 f'reset|{commit}'))
        container = _container_risk(segment, repo, allowed)
        if container:
            found.append(Finding(f'Container mit Rechten auf dem Rechner ({container})',
                                 'nur das Repository einbinden, keine Host-Privilegien', 'system', f'container|{container}'))
    for target, resolved, whole, base in _delete_targets(command, repo):
        why = _outside(resolved, repo, allowed, whole, base, own_temp, shown=target)
        if why:
            found.append(Finding(f'Löschen: {why}', 'nur Dateien im Repository löschen', 'delete-outside',
                                 f'Löschen|{delete_key(target, resolved, base)}'))
    return found


def delete_key(target: str, resolved: str = '', base: Optional[Path] = None) -> str:
    """One spelling per deletion target, so an approval ("a = immer") covers the same target however
    it is quoted or written: shell quotes are gone already (shlex), ``${X}`` is ``$X`` (not before a
    word character), ``//`` is ``/``, a leading ``./`` drops (not before a variable), and a path known
    without variables is the normalized absolute path. A trailing ``/`` and globs stay distinct."""
    resolved = resolved or target
    slash = '/' if target.endswith('/') else ''  # "link/" and "link" differ for a symlink to a directory
    if glob.has_magic(target):
        return target  # "$X/*" (quoted, literal) and $X/* (glob) cannot be told apart any more: never merged
    if '$' not in resolved and '`' not in resolved:
        path = Path(os.path.expanduser(resolved))
        if path.is_absolute() or base is not None:
            full = os.path.normpath(path if path.is_absolute() else base / path)
            return full + slash if full != '/' else full
    # ${X} -> $X only where no word character follows (${D}_old is not $D_old)
    word = re.sub(r'\$\{([A-Za-z_]\w*)\}(?!\w)', r'$\1', target)
    word = re.sub(r'/{2,}', '/', word)
    word = re.sub(r'^(\./)+(?!\$)', '', word)  # ./$X is below the working directory, $X may be anywhere
    word = re.sub(r'(?<=.)/+$', '', word) + slash if word.rstrip('/') else word
    return word or target


def risky_keys(command: str, repo: Optional[Path] = None) -> set[str]:
    return {f.key for f in risky_findings(command, repo)}


_CHAINED = re.compile(r'[;&|`\n]|\$\(|[<>]\(')

# ---- grants from the human ---------------------------------------------------------------------
_PERMIT = re.compile(r'\b(du darfst|darfst|dürfen|darf|erlaubt|erlaube|erlaubnis|freigegeben|ist ok|ist okay|'
                     r'ist in ordnung|kannst ruhig|you may|you can|allowed|permission|go ahead|feel free|is fine|is ok)\b', re.I)
_NEGATION = re.compile(r'\b(nicht|kein|keine|keinen|niemals|nie|never|not|don\'t|do not|no)\b', re.I)
_GRANT_WORDS = [
    (r'\bsudo\b|\broot[- ]?rechte|\bals root\b', 'sudo'),
    (r'force[- ]?push|push\s+(-f|--force)|--force-with-lease', 'force-push'),
    (r'\bpush(en)?\b', 'push'),
    (r'\bcommit(s|ten)?\b|\bcommitten\b', 'commit'),
    (r'reset --hard|git clean|verwerfen|\bstash\b|discard', 'discard'),
    (r'\brebase\b|\bmerge\b|cherry-pick|historie|history', 'history'),
    (r'systemctl|\bdienste?\b|services?\b', 'system'),
    (r'global(e|en)? (install|paket)|-g install|npm (i|install) -g', 'global-install'),
    (r'pull[- ]?requests?|\bPRs?\b|\bissues?\b|github', 'github'),
]
# M4: a commit or push the human asks for in their own words ("committe …", "bitte committen und pushen", "commit
# it") is a grant candidate like "du darfst committen" (same negation check, confirmed once). Only verb forms: "der
# letzte Commit" asks for nothing. force-push is never asked for this way (it needs a permission phrase).
_REQUEST = [
    (r'\b(?:committe|commite|committen|commiten|committ?et)\b|\b(?:bitte|please|and|und|then|dann|also|auch|jetzt|now)\s+commit\b'
     r'|\bcommit\s+(?:it|this|that|them|the|your|all|my|these|those|everything|die|den|das|alles|es|and|und)\b',
     'commit'),
    (r'\b(?:pushe|pushen|pusht|gepusht)\b|\b(?:bitte|please|and|und|then|dann|also|auch|jetzt|now)\s+push\b'
     r'|\bpush\s+(?:it|this|that|them|the|your|to|nach|zu|auf|es|alles|everything)\b', 'push'),
]
_FORCE = re.compile(r'force[- ]?push|push\s+(-f|--force)|--force|\+\S+:', re.I)
_GRANT_PATH = re.compile(r'(?<![\w.])((?:~|/)(?:[\w.@+-]+/?)+)')


def detect_grants(text: str) -> list[str]:
    """Conservative: a permission phrase and a grant word in the same sentence, no negation.
    Paths in such a sentence become ``outside:<path>``. Only ever called on the human's text."""
    out: list[str] = []
    for sentence in re.split(r'(?<=[.!?])\s+|\n', text or ''):
        if _NEGATION.search(sentence):
            continue
        if not _PERMIT.search(sentence):
            if not _FORCE.search(sentence):
                out += [grant for pattern, grant in _REQUEST if re.search(pattern, sentence, re.I) and grant not in out]
            continue
        for pattern, grant in _GRANT_WORDS:
            if re.search(pattern, sentence, re.I) and grant not in out:
                if grant == 'push' and 'force-push' in out:
                    continue
                out.append(grant)
        if re.search(r'außerhalb|ausserhalb|outside|schreiben in|schreib in|write to|löschen in|delete in', sentence, re.I):
            for path in _GRANT_PATH.findall(sentence):
                grant = 'outside:' + path.rstrip('/.,;:')
                if grant not in out:
                    out.append(grant)
    return out


def parse_grants(values) -> list[str]:
    """CLI/config grants ("sudo,force-push,outside:/etc/nginx"), validated."""
    items: list[str] = []
    for value in values or []:
        items += [v.strip() for v in str(value).split(',') if v.strip()]
    for item in items:
        if item not in GRANTS and not item.startswith('outside:'):
            raise ValueError(f'Erlaubnis {item!r} unbekannt; erlaubt: {", ".join(GRANTS)}, outside:/pfad')
    return list(dict.fromkeys(items))


# Secrets of kch itself never reach a child process (the model could print them with "env").
SECRET_ENV = ('KCH_API_KEY', 'KCH_SEARCH_API_KEY', 'BRAVE_SEARCH_API_KEY', 'TAVILY_API_KEY')
# No command may wait for a human at a prompt nobody sees (stdin is /dev/null, there is no tty).
NON_INTERACTIVE = dict(GIT_PAGER='cat', PAGER='cat', TERM='dumb', NO_COLOR='1', GIT_EDITOR='true', EDITOR='true',
                       VISUAL='true', GIT_TERMINAL_PROMPT='0', GCM_INTERACTIVE='never', SSH_ASKPASS_REQUIRE='never',
                       PIP_NO_INPUT='1', DEBIAN_FRONTEND='noninteractive', PYTHONUNBUFFERED='1')
# Not set: CI=1 – it changes what builds and tests do (warnings as errors, skipped tests), not only prompts.


def child_env(**extra: str) -> dict:
    env = {k: v for k, v in os.environ.items() if k not in SECRET_ENV}
    env.update(NON_INTERACTIVE, **extra)
    return env


# Hidden inside the sandbox: kch's own and the local agent's credentials – nothing a dev
# toolchain reads (ssh, npm, gh, docker, cloud CLIs keep working; add them via sandbox_hide).
SANDBOX_HIDE = ['~/.hermes', '~/.config/kch', '~/.password-store', '~/.local/share/keyrings']
# Writable inside the sandbox besides repository and /tmp: where toolchains keep caches, package
# stores and virtualenvs, so pip/uv/poetry/npm/pnpm/yarn/bun/cargo/go/maven/gradle/conda work unchanged.
# Deliberately NOT writable: anything with programs on PATH (~/.local/bin, ~/.cargo/bin, ~/go/bin,
# ~/.nvm, ~/.pyenv/shims, site-packages) and kch's own state – a program planted there would run
# outside the sandbox (kch's own git, the human's next command).
SANDBOX_WRITABLE = ['~/.cache', '~/.npm', '~/.pnpm-store', '~/.local/share/pnpm/store', '~/.yarn/berry/cache',
                    '~/.local/share/uv/cache', '~/.local/share/virtualenvs', '~/.local/share/pypoetry/virtualenvs',
                    '~/.cargo/registry', '~/.cargo/git', '~/go/pkg', '~/.m2/repository', '~/.gradle/caches',
                    '~/.gradle/wrapper', '~/.gradle/native', '~/.bun/install/cache', '~/.conda/pkgs', '~/.nuget/packages',
                    '~/.julia/compiled', '~/.stack', '~/.cabal/packages']
# Output kept per command (memory guard, not a context limit: the loop stores and pages it).
CAPTURE_HEAD = 8 * 1024 * 1024
CAPTURE_TAIL = 8 * 1024 * 1024
# Shell log per command on disk (disk guard: a looping program printing forever must not fill the disk).
SHELL_LOG_MAX = 1024 * 1024 * 1024

# .git/config keys that make git run a program: written from inside the sandbox they would run
# outside it (kch's own git calls, the human's next git command).
_EXEC_KEYS = re.compile(r'^(core\.(fsmonitor|hookspath|pager|editor|sshcommand|askpass|gitproxy|worktree)|'
                        r'sequence\.editor|diff\.external|diff\..+\.(textconv|command)|merge\..+\.driver|'
                        r'filter\..+\.(clean|smudge|process)|credential\..*helper|include\.path|includeif\..+\.path|'
                        r'gpg\.(.+\.)?program|uploadpack\.packobjectshook|pager\..+|interactive\.difffilter|'
                        r'alias\..+=!.*)', re.I)


class _Capture(threading.Thread):
    """Reads a pipe to its end: head and tail kept, the middle of a huge output counted."""

    def __init__(self, stream, sink: Optional[Path] = None):
        super().__init__(daemon=True)
        self.stream = stream
        self.head = bytearray()
        self.tail = bytearray()
        self.total = 0
        self.lock = threading.Lock()
        self.sink = sink  # the output, streamed to the run log as it comes (up to SHELL_LOG_MAX)
        self.logged = 0

    def run(self) -> None:
        out = None
        if self.sink is not None:
            try:
                out = self.sink.open('wb')
            except OSError:
                out = None
        try:
            while True:
                chunk = self.stream.read1(65536)
                if not chunk:
                    break
                if out is not None:
                    room = SHELL_LOG_MAX - self.logged
                    out.write(chunk[:room])
                    out.flush()
                    self.logged += min(len(chunk), room)
                    if len(chunk) >= room:
                        out.write(f'\n…[Log bei {SHELL_LOG_MAX // 1048576} MB beendet; der Befehl läuft weiter]…\n'.encode())
                        out.close()
                        out = None
                with self.lock:
                    self.total += len(chunk)
                    room = CAPTURE_HEAD - len(self.head)
                    if room > 0:
                        self.head += chunk[:room]
                        chunk = chunk[room:]
                    if chunk:
                        self.tail += chunk
                        if len(self.tail) > 2 * CAPTURE_TAIL:
                            del self.tail[:-CAPTURE_TAIL]
        except (OSError, ValueError):
            pass
        finally:
            if out is not None:
                out.close()

    def last_line(self, limit: int = 200) -> str:
        """The last non-empty output line so far (for the progress note)."""
        with self.lock:
            data = bytes(self.tail[-4096:] if self.tail else self.head[-4096:])
        lines = [l for l in data.decode('utf-8', 'replace').replace('\r', '\n').splitlines() if l.strip()]
        return lines[-1].strip()[:limit] if lines else ''

    def text(self) -> str:
        with self.lock:
            head, tail, total = bytes(self.head), bytes(self.tail[-CAPTURE_TAIL:]), self.total
        dropped = total - len(head) - len(tail)
        where = ''
        if self.sink is not None:
            where = (f'; im Log {self.sink} (mit shell lesen, z. B. sed -n; read_file liest nur im Repository)'
                     + (f', dort bis {SHELL_LOG_MAX // 1048576} MB' if self.logged >= SHELL_LOG_MAX else ''))
        middle = f'\n…[{dropped} Bytes Ausgabe in der Mitte nicht im Speicher{where}]…\n'.encode() if dropped > 0 else b''
        return (head + middle + tail).decode('utf-8', 'replace')


def _group_alive(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
        return True
    except (ProcessLookupError, PermissionError):
        return False


def _kill_group(pgid: int) -> None:
    try:
        os.killpg(pgid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass

# An approver gets (command, reason) and returns True to allow.
Approver = Callable[[str, str], bool]


def deny_all(_command: str, _reason: str) -> bool:
    return False


def approve_all(_command: str, _reason: str) -> bool:
    return True


class TTYApprover:
    """Asks in the terminal like Hermes: j = once, a = always for this command (this session), N = no.
    A "no" keeps nothing (Hermes: a denial is not stored); the refusal tells the model not to retry
    or rephrase it. ``denied`` says whether the last refusal was an explicit "no" of the human."""

    def __init__(self):
        self.always: set[str] = set()
        self.denied = False
        self.project = False  # the last answer was "always in this project" (Shell.ask_human stores the rule)

    def __call__(self, command: str, reason: str, keys: Optional[set] = None, persist: bool = True) -> bool:
        self.denied = False
        self.project = False
        keys = keys or risky_keys(command) or {reason}
        chained = bool(_CHAINED.search(command))  # "always" never frees a chained command
        if not chained and keys <= self.always:
            return True
        answer = self.ask(command, reason)
        if answer is None:
            return False
        if answer in ('p', 'projekt', 'project'):
            # sudo & co. are never stored (persist=False: "p" counts once); a deletion glob neither
            if persist and not chained and not any(k.startswith('Löschen|') and glob.has_magic(k) for k in keys):
                self.always |= keys
                self.project = True
            return True
        if answer in ('a', 'immer', 'always'):
            # A deletion glob is never kept: "$X/*" quoted (literal) and unquoted (all files) look alike.
            if not chained and not any(k.startswith('Löschen|') and glob.has_magic(k) for k in keys):
                self.always |= keys
            return True
        if answer in ('j', 'ja', 'y', 'yes'):
            return True
        self.denied = True
        return False

    def ask(self, command: str, reason: str) -> Optional[str]:
        """The human's answer (j/a/n …), None without a terminal. The TUI asks in a dialog instead."""
        if not sys.stdin.isatty():
            return None
        print(f'\n[Freigabe nötig] {reason}\n  $ {command}', file=sys.stderr)
        try:
            return input('  Ausführen? [j = ja / a = immer (Sitzung) / p = immer in diesem Projekt / N = nein] ').strip().lower()
        except EOFError:
            return None


def approver_for(mode: str) -> Approver:
    return {'yes': approve_all, 'deny': deny_all}.get(mode) or TTYApprover()


def confirm_for(mode: str) -> Callable[[str], bool]:
    """Confirms a grant detected in the human's text: yes = accept, deny = never, ask = terminal."""
    if mode == 'yes':
        return lambda _text: True
    if mode == 'deny':
        return lambda _text: False

    def ask(text: str) -> bool:
        if not sys.stdin.isatty():
            return False
        try:
            return input(f'\n[kch] {text} – ok? [j/N] ').strip().lower() in ('j', 'ja', 'y', 'yes')
        except EOFError:
            return False
    return ask


class PathError(ValueError):
    pass


@dataclass
class Workspace:
    repo: Path
    extra: list = field(default_factory=list)  # granted paths outside the repository (outside:…)
    base_commit: str = ''  # HEAD when the current task started: its commits count as its changes
    # A folder without its own Git: kch's shadow Git (GIT_DIR/GIT_WORK_TREE/GIT_INDEX_FILE) stands in for
    # it, so diff, final check, report and undo work unchanged (see checkpoints.Checkpoints.work_env).
    git_env: dict = field(default_factory=dict)

    @property
    def shadow(self) -> bool:
        return bool(self.git_env)

    def __post_init__(self):
        self.repo = Path(self.repo).resolve()

    def resolve(self, path: str, must_exist: bool = False) -> Path:
        if not isinstance(path, str) or not path.strip():
            raise PathError(f'path erhalten {path!r}; erlaubt: Pfad relativ zum Repository {self.repo}')
        raw = Path(path.strip()).expanduser()
        full = (raw if raw.is_absolute() else self.repo / raw).resolve()
        inside = full == self.repo or self.repo in full.parents
        granted = any(full == root or root in full.parents for root in self.extra)
        if not inside and not granted:
            raise PathError(f'path erhalten {path!r} liegt außerhalb des Repositorys; '
                            f'erlaubt: Pfade unter {self.repo} (relativ angeben, z. B. "src/main.py"); '
                            'andere Orte nur mit Erlaubnis des Menschen (outside:/pfad)')
        if inside and '.git' in full.relative_to(self.repo).parts:
            raise PathError(f'path erhalten {path!r}: das .git-Verzeichnis ist gesperrt; '
                            'erlaubt: git_status/git_diff für den Git-Zustand')
        if must_exist and not full.exists():
            raise PathError(f'path erhalten {path!r}: Datei existiert nicht. '
                            f'Vorhandene Dateien mit glob(pattern="...") finden')
        return full

    def rel(self, full: Path) -> str:
        full = Path(full).resolve()
        try:
            return str(full.relative_to(self.repo)) or '.'
        except ValueError:
            return str(full)  # a granted path outside the repository


@dataclass
class ShellResult:
    command: str
    exit_code: int
    output: str
    timed_out: bool = False
    sandboxed: bool = False
    interrupted: bool = False  # ended by the human with Ctrl-C (only this command)
    log: str = ''              # run log file with the whole output ('' = none)
    stderr: Optional[str] = None  # shell_facts separate_stderr: stderr apart from ``output`` (None = merged)
    # Still running after the handover time: (popen, seconds so far). The command was NOT ended; the caller adopts
    # it as a background process (ProcessManager.adopt), its output keeps streaming to ``log``.
    background: Optional[tuple] = None


class GitGuard:
    """Removes what was written into ``.git`` that would make git execute programs: new exec-type
    entries in ``.git/config`` / ``config.worktree`` (``core.fsmonitor``, ``core.pager``, ``alias.x=!…``,
    filters, ``extensions.worktreeConfig`` …) and a new ``commondir``. The baseline is the state at
    the start (the human's own setup is never touched); commands a human approved may change it.
    Checked after every shell command, before each of kch's own git calls and at the end of the
    run, so also a write delayed by a background process is caught before git runs. Ordinary git
    writes (index, refs, objects, branches, upstream entries) stay."""

    def __init__(self, repo: Path):
        self.git = Path(repo) / '.git'
        self.baseline = self._entries()
        self.commondir = (self.git / 'commondir').exists()
        self.notes: list[str] = []
        self.lock = threading.Lock()

    def _files(self) -> list[Path]:
        return [self.git / 'config', self.git / 'config.worktree'] if self.git.is_dir() else []

    def _entries(self) -> set[tuple[str, str, str]]:
        found = set()
        for path in self._files():
            try:
                data = path.read_bytes().decode('utf-8', 'replace')
            except OSError:
                continue
            section = ''
            for raw in data.splitlines():
                line = raw.strip()
                if not line or line[0] in '#;':
                    continue
                m = re.match(r'\[\s*([^\]\s"]+)(?:\s+"([^"]*)")?\s*\](.*)', line)
                if m:
                    section = m.group(1).lower() + (f'.{m.group(2)}' if m.group(2) is not None else '')
                    line = m.group(3).strip()
                    if not line:
                        continue
                key, _, value = line.partition('=')
                name = f'{section}.{key.strip().lower()}'
                if _EXEC_KEYS.match(name) or _EXEC_KEYS.match(f'{name}={value.strip()}'):
                    found.add((str(path), name, value.strip()))
        return found

    def accept(self) -> None:
        """A human-approved command may set such entries (e.g. git lfs install)."""
        with self.lock:
            self.baseline = self._entries()
            self.commondir = (self.git / 'commondir').exists()

    def check(self) -> str:
        with self.lock:
            notes = []
            if self.git.is_dir() and not self.commondir and (self.git / 'commondir').exists():
                try:
                    (self.git / 'commondir').unlink()
                    notes.append('.git/commondir entfernt')
                except OSError:
                    pass
            for path, name, value in sorted(self._entries() - self.baseline):
                subprocess.run(['git', 'config', '--file', path, '--unset-all', name], cwd='/', capture_output=True)
                notes.append(f'{Path(path).name}: {name}={value[:60]} entfernt')
            if not notes:
                return ''
            text = ('\n[kch-Schutz] ' + '; '.join(notes) + ' – solche Einträge würden Programme außerhalb der Sandbox '
                    'starten. Wenn das gewollt ist, richtet es der Mensch selbst ein (oder gibt den Befehl frei).')
            self.notes.append(text)
            return text


_GUARDS: dict[Path, GitGuard] = {}
_LEFTOVER = '__kch_leftover__'
# Runs the command, then looks for processes it left in the sandbox's PID namespace (pid 1 is
# bwrap, $$ this shell); they end with the namespace right after – the output says so.
_LEFTOVER_WRAPPER = ('bash -c "$KCH_CMD"; rc=$?; for p in /proc/[0-9]*; do n=${p#/proc/}; '
                     'if [ "$n" != 1 ] && [ "$n" != $$ ]; then echo ' + _LEFTOVER + '; break; fi; done; exit $rc')


def git_guard(repo: Path) -> GitGuard:
    """The one guard per repository (shared by the shell, kch's git calls and the end of the run)."""
    repo = Path(repo).resolve()
    if repo not in _GUARDS:
        _GUARDS[repo] = GitGuard(repo)
    return _GUARDS[repo]


def _kill_tree(pid: int) -> None:
    """Best effort for a foreground command (sudo): the process and its descendants (via /proc)."""
    children: dict[int, list[int]] = {}
    for entry in Path('/proc').iterdir():
        if entry.name.isdigit():
            try:
                ppid = int((entry / 'stat').read_text().rsplit(')', 1)[1].split()[1])
                children.setdefault(ppid, []).append(int(entry.name))
            except (OSError, IndexError, ValueError):
                continue
    stack, seen = [pid], []
    while stack:
        current = stack.pop()
        seen.append(current)
        stack += children.get(current, [])
    for target in reversed(seen):
        try:
            os.kill(target, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass


_PORT_PROBE = ('import socket, sys\ns = socket.socket()\ns.settimeout(0.3)\n'
               'sys.exit(0 if s.connect_ex((sys.argv[1], int(sys.argv[2]))) == 0 else 1)')
_FETCH = (
    'import base64, json, sys, urllib.error, urllib.request\n'
    'url, timeout, limit, headers = sys.argv[1], float(sys.argv[2]), int(sys.argv[3]), json.loads(sys.argv[4])\n'
    'try:\n'
    '    resp = urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=timeout)\n'
    'except urllib.error.HTTPError as err:\n'
    '    resp = err\n'
    'except Exception as err:\n'
    '    print(json.dumps({"error": str(getattr(err, "reason", err))})); sys.exit(0)\n'
    'with resp:\n'
    '    body = resp.read(limit)\n'
    '    print(json.dumps({"status": getattr(resp, "status", None) or resp.code, "headers": dict(resp.headers.items()),\n'
    '                      "final": resp.geturl(), "body": base64.b64encode(body).decode()}))\n')


class LocalNet:
    """One network namespace without outside network for a whole session (``sandbox_network =
    false``): shell commands, background processes, the browser and local ``web_fetch`` all join
    it, so a dev server started with proc_start is reachable on 127.0.0.1 from tests, curl and the
    browser, while nothing outside the machine is. The namespace is held by a sleeping bwrap process
    (own user + network namespace, loopback up, ends with kch); others join it with nsenter."""

    def __init__(self):
        self.popen: Optional[subprocess.Popen] = None
        self.pid = 0
        self.note = ''

    @classmethod
    def create(cls) -> Optional['LocalNet']:
        net = cls()
        return net if net.start() else None

    def start(self) -> bool:
        if not (shutil.which('bwrap') and shutil.which('nsenter')):
            self.note = 'bwrap/nsenter fehlt'
            return False
        read_fd, write_fd = os.pipe()
        try:
            self.popen = subprocess.Popen(
                ['bwrap', '--unshare-user', '--unshare-net', '--die-with-parent', '--ro-bind', '/', '/', '--dev', '/dev',
                 '--proc', '/proc', '--info-fd', str(write_fd), 'sleep', 'infinity'],
                pass_fds=(write_fd,), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                start_new_session=True)
        except OSError as err:
            os.close(read_fd)
            os.close(write_fd)
            self.note = str(err)
            return False
        os.close(write_fd)
        data = b''
        deadline = time.monotonic() + 10
        try:
            while time.monotonic() < deadline and self.popen.poll() is None:
                ready, _, _ = select.select([read_fd], [], [], 0.2)
                if ready:
                    chunk = os.read(read_fd, 4096)
                    data += chunk
                    try:
                        self.pid = int(json.loads(data.decode())['child-pid'])
                        break
                    except (ValueError, KeyError):
                        if not chunk:
                            break
        finally:
            os.close(read_fd)
        if self.pid and subprocess.run(self.prefix() + ['true'], capture_output=True, timeout=20).returncode == 0:
            weakref.finalize(self, LocalNet._kill, self.popen)
            return True
        self.note = 'Netz-Namensraum ließ sich nicht anlegen/betreten'
        self.stop()
        return False

    @staticmethod
    def _kill(popen: Optional[subprocess.Popen]) -> None:
        if popen is not None and popen.poll() is None:
            popen.kill()
            popen.wait()

    def alive(self) -> bool:
        return self.popen is not None and self.popen.poll() is None

    def prefix(self) -> list[str]:
        return ['nsenter', '--preserve-credentials', '-U', '-n', '-t', str(self.pid), '--']

    def port_open(self, port: int, host: str = '127.0.0.1') -> bool:
        try:
            proc = subprocess.run(self.prefix() + [sys.executable, '-I', '-c', _PORT_PROBE, host, str(port)],
                                  capture_output=True, timeout=20)
        except (OSError, subprocess.SubprocessError):
            return False
        return proc.returncode == 0

    def fetch(self, url: str, timeout_s: float, limit: int, headers: dict) -> tuple[int, dict, bytes, str]:
        """(status, headers, body, final url) of a GET made inside the namespace."""
        import base64
        try:
            proc = subprocess.run(self.prefix() + [sys.executable, '-I', '-c', _FETCH, url, str(timeout_s), str(limit),
                                                   json.dumps(headers)], capture_output=True, timeout=timeout_s + 20)
        except subprocess.SubprocessError as err:
            raise OSError(f'Zeitlimit/Fehler beim lokalen Abruf: {err}') from None
        try:
            data = json.loads(proc.stdout.decode('utf-8', 'replace'))
        except ValueError:
            raise OSError(f'lokaler Abruf fehlgeschlagen: {proc.stderr.decode("utf-8", "replace")[-300:]}') from None
        if 'error' in data:
            raise OSError(data['error'])
        return int(data['status']), data['headers'], base64.b64decode(data['body']), data['final']

    def stop(self) -> None:
        LocalNet._kill(self.popen)


class Shell:
    def __init__(self, ws: Workspace, mode: str = 'auto', network: bool = True,
                 timeout_s: Optional[float] = None, approver: Approver = deny_all,
                 allow: Optional[list] = None, deny: Optional[list] = None, hide: Optional[list] = None,
                 writable: Optional[list] = None, grants: Optional[list] = None, permissions=None):
        self.ws = ws
        from .permissions import Permissions
        # One decision structure: the session's mode and rules (allow/deny lists of 0.2 are shell~ rules).
        self.permissions = permissions if permissions is not None else Permissions(
            allow=[f'shell~{p}' for p in allow or []], deny=[f'shell~{p}' for p in deny or []])
        self.hide = SANDBOX_HIDE if hide is None else list(hide)
        self.writable = SANDBOX_WRITABLE if writable is None else list(writable)
        self.grants: list[str] = []
        self.approved: set[str] = set()  # commands a human approved/granted (or allow_commands freed) in check()
        self.network = network
        # No fixed limit (a coding agent runs long builds, test suites, benchmarks): a command runs to
        # its end unless the call or the human's config (shell_timeout_s) sets one.
        self.timeout_s = timeout_s if timeout_s and timeout_s > 0 else None
        # Long commands report progress (seconds between notes) to ``progress(command, seconds, last_line, log)``.
        self.progress_every = 60.0
        self.progress: Optional[Callable[[str, float, str, str], None]] = None
        # Seconds after which a command asked with ``handover=True`` returns while it keeps running (0 = never).
        self.background_after = 0.0
        self.log_dir: Optional[Path] = None  # set by the agent: each command's output streams to a file there
        self.commands = 0
        self.approver = approver
        git_guard(ws.repo)  # baseline: the state before the run
        for grant in grants or []:
            self.grant(grant)
        # Deleting below /tmp is free for what this session created (birth time after this moment,
        # or a top-level name that was not there yet), not for older paths of others.
        self.started = time.time()
        self.temp_names = {root: self._listdir(root) for root in TEMP_ROOTS}
        has_bwrap = shutil.which('bwrap') is not None
        if mode == 'bwrap' and not has_bwrap:
            raise RuntimeError('sandbox=bwrap verlangt, aber bwrap ist nicht installiert')
        # Without network: one shared namespace for the session (localhost works between commands,
        # background servers and the browser); fallback is a fresh namespace per command.
        self.localnet: Optional[LocalNet] = None if network else LocalNet.create()
        works = mode != 'none' and has_bwrap and self._bwrap_works()
        if self.localnet is not None and mode != 'none' and has_bwrap and not works:
            self.localnet.stop()  # bwrap does not run inside the shared namespace here
            self.localnet = None
            works = self._bwrap_works()
        if mode == 'bwrap' and not works:
            if self.localnet is not None:
                self.localnet.stop()
            # asked for explicitly: a sandbox that does not run here ends the start visibly, never runs without it
            raise RuntimeError('sandbox=bwrap verlangt, aber bwrap läuft hier nicht (Probe "bwrap … true" fehlgeschlagen, '
                               'z. B. keine Benutzer-Namensräume); sandbox=auto nimmt dann die Befehlsprüfung allein')
        self.use_bwrap = mode == 'bwrap' or (mode == 'auto' and works)
        if not network and not self.use_bwrap and self.localnet is None:
            # sandbox_network=false is a boundary the human set: without a network namespace it would not hold
            raise RuntimeError('sandbox_network=false verlangt ein abgeschaltetes Netz, aber hier gibt es keinen '
                               'Netz-Namensraum (bwrap/nsenter/Benutzer-Namensräume fehlen'
                               + (', sandbox=none' if mode == 'none' else '') + '); sandbox_network=true setzen oder '
                               'bwrap einrichten')

    @staticmethod
    def _listdir(root: Path) -> set:
        try:
            return set(os.listdir(root))
        except OSError:
            return set()

    def own_temp(self, full: Path) -> bool:
        """True when every existing match of ``full`` (below a temp root) was created during this
        session: by birth time where the file system keeps it, else by its top-level name."""
        matches = _matches(full)
        if not matches:
            return True
        try:
            out = subprocess.run(['stat', '-c', '%W', '--', *matches], capture_output=True, text=True, timeout=10).stdout.split()
        except (OSError, subprocess.SubprocessError):
            out = []
        for i, match in enumerate(matches):
            born = int(out[i]) if i < len(out) and out[i].isdigit() else 0
            if born > 0:
                if born < int(self.started) - 1:
                    return False
                continue
            root = _temp_root(Path(match))
            top = Path(match).relative_to(root).parts[0] if root and Path(match) != root else ''
            if not top or top in self.temp_names.get(root, set()):
                return False
        return True

    def close(self) -> None:
        if self.localnet is not None:
            self.localnet.stop()

    # ---- grants -------------------------------------------------------------------------------
    def grant(self, grant: str) -> None:
        if grant in self.grants:
            return
        self.grants.append(grant)
        if grant.startswith('outside:'):
            path = Path(os.path.expanduser(grant[len('outside:'):])).resolve()
            if path not in self.ws.extra:
                self.ws.extra.append(path)

    def _granted(self, finding: Finding) -> bool:
        g = self.grants
        return 'all' in g or finding.grant in g or (finding.grant == 'push' and 'force-push' in g)

    def _writable_paths(self) -> list[Path]:
        return [Path(os.path.expanduser(raw)) for raw in self.writable]

    # ---- sandbox ------------------------------------------------------------------------------
    def _bwrap_works(self) -> bool:
        try:
            probe = subprocess.run(self._argv('true'), capture_output=True, timeout=20)
            return probe.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            return False

    def _argv(self, command: str, approved: bool = False, wrap: bool = False, cwd: Optional[str] = None) -> list[str]:
        """``wrap``: report processes the command left behind (they die with the PID namespace)."""
        repo = str(self.ws.repo)
        # Own PID namespace: everything the command started ends with it, also setsid/daemons.
        argv = ['bwrap', '--unshare-pid', '--ro-bind', '/', '/', '--dev', '/dev', '--proc', '/proc',
                '--bind', '/tmp', '/tmp', '--ro-bind' if self.readonly_repo() else '--bind', repo, repo]
        # The user's systemd/DBus sockets would start programs outside the sandbox (systemd-run --user).
        runtime = Path(f'/run/user/{os.getuid()}')
        for name in ('bus', 'systemd/private'):
            if (runtime / name).exists():
                argv += ['--ro-bind', '/dev/null', str(runtime / name)]
        for raw in self.writable:
            path = Path(os.path.expanduser(raw))
            if path.is_dir():
                argv += ['--bind', str(path), str(path)]
        for path in self.ws.extra:
            if path.exists():
                argv += ['--bind', str(path), str(path)]
        argv += self._protect_git(approved) + self._hidden()
        argv += ['--die-with-parent', '--chdir', str(self.ws.repo / cwd) if cwd else repo]
        if not self.network and self.localnet is None:
            argv.append('--unshare-net')
        prefix = self.localnet.prefix() if self.localnet is not None else []
        if wrap:
            return prefix + argv + ['--setenv', 'KCH_CMD', command, 'bash', '-c', _LEFTOVER_WRAPPER]
        return prefix + argv + ['bash', '-c', command]

    def argv_for(self, command: str, approved: bool = False, wrap: bool = False, cwd: Optional[str] = None) -> list[str]:
        """How a command (shell step or background process) is started: in the sandbox, and in the
        session's local network namespace when the network is off. ``cwd``: a subdirectory of the repository (the
        caller's Popen gets the same without the sandbox)."""
        if self.use_bwrap:
            return self._argv(command, approved, wrap, cwd)
        return (self.localnet.prefix() if self.localnet is not None else []) + ['bash', '-c', command]

    def readonly_repo(self) -> bool:
        """Plan mode: the repository (and its .git) is read-only inside the sandbox."""
        return self.permissions.mode == 'plan'

    def _protect_git(self, approved: bool = False) -> list[str]:
        """``.git`` stays writable for ordinary git work (add, branch, checkout -b, upstream), but it
        is a mount point (cannot be renamed or replaced by a planted one) and its hooks are
        read-only unless a human approved the command. Config entries that run programs are
        reverted by ``GitGuard`` after the command."""
        git_path = self.ws.repo / '.git'
        bind = '--ro-bind' if self.readonly_repo() else '--bind'  # plan mode: no git write either
        if git_path.is_file():  # worktree: the pointer stays, its Git directories must be writable for git add
            out = ['--ro-bind', str(git_path), str(git_path)]
            try:
                gitdir = Path(git_path.read_text().split('gitdir:', 1)[1].strip())
                gitdir = gitdir if gitdir.is_absolute() else (self.ws.repo / gitdir).resolve()
                common = gitdir
                if (gitdir / 'commondir').is_file():
                    common = (gitdir / (gitdir / 'commondir').read_text().strip()).resolve()
                for path in dict.fromkeys([gitdir, common]):
                    if path.is_dir():
                        out += [bind, str(path), str(path)]
                hooks = common / 'hooks'
                if hooks.is_dir() and not approved:
                    out += ['--ro-bind', str(hooks), str(hooks)]
            except (OSError, IndexError):
                pass
            return out
        if not git_path.is_dir() or self.readonly_repo():
            return []
        out = ['--bind', str(git_path), str(git_path)]
        hooks = git_path / 'hooks'
        if not approved:
            out += ['--ro-bind', str(hooks), str(hooks)] if hooks.is_dir() else ['--tmpfs', str(hooks)]
        return out

    def _hidden(self) -> list[str]:
        out: list[str] = []
        for raw in self.hide:
            path = Path(os.path.expanduser(raw))
            if not path.exists() and not path.is_symlink():
                continue
            path = path.resolve()
            if path == self.ws.repo or path in self.ws.repo.parents or self.ws.repo in path.parents:
                continue  # never hide the repository itself
            out += ['--tmpfs', str(path)] if path.is_dir() else ['--ro-bind', '/dev/null', str(path)]
        return out

    # ---- policy -------------------------------------------------------------------------------
    def check(self, command: str) -> Optional[str]:
        """None when the command may run; else the refusal text.

        Order (kch/permissions.py): hard block list (never) > deny rules (never) > plan mode (read-only
        only) > ask rules (always a question) > allow rules (single commands, not chained) > risky parts
        not granted for the session: "Alles erlaubt" frees them except privilege escalation, every other
        mode asks > "Fragen" asks for anything not read-only > everything else runs."""
        from . import permissions as pm
        perms = self.permissions
        hard = pm.hard_block(command)
        if hard:
            return (f'Abgelehnt (harte Sperrliste: {hard}): {command!r}. Das läuft in keinem Modus und mit keiner Erlaubnis; '
                    'eine Alternative ohne diesen Befehl wählen.')
        verdict, rule = perms.verdict('shell', command)
        if verdict == 'deny':
            return (f'Abgelehnt durch die Regel {rule!r} (deny_commands/permissions.deny): {command!r}. Diese Regel gilt in jedem Modus; '
                    'Alternative ohne diesen Befehl wählen.')
        if perms.mode == 'plan' and not self.plan_ok(command):
            return (f'Abgelehnt im Plan-Modus: {command!r} könnte Dateien ändern. Im Plan-Modus nur lesen und planen '
                    '(lesende Befehle, Suche, Werkzeuge zum Lesen); den Plan mit notes_write festhalten und mit finish '
                    'abschließen. Umsetzen erst, wenn der Mensch den Modus wechselt.')
        chained = bool(_CHAINED.search(command))
        escalation = pm.escalates(command) and not ('sudo' in self.grants or 'all' in self.grants)
        # A glob/regex allow rule never frees sudo & co.; only an exact rule (a human's "p" answer) does.
        if verdict == 'allow' and not chained and (not escalation or rule.startswith('shell=')):
            self.approved.add(command)
            return None
        found = risky_findings(command, self.ws.repo, self.ws.extra + self._writable_paths(), self.own_temp)
        open_ = [f for f in found if not self._granted(f)]
        if verdict == 'ask':
            reason = f'Regel {rule!r} verlangt eine Rückfrage'
            keys = {f'regel|{command.strip()}'}
        elif open_:
            if perms.mode == 'all' and not escalation:
                self.approved.add(command)
                return None
            reason = '; '.join(dict.fromkeys(f.reason for f in open_))
            keys = {f.key for f in open_}
        elif found:  # every risky part granted for the session
            self.approved.add(command)
            return None
        elif perms.mode == 'ask' and not pm.is_readonly(command):
            reason = 'Modus „Fragen“: Befehl, der Dateien oder den Rechner ändern kann'
            keys = {f'befehl|{command.strip()}'}
        else:
            return None
        grants = ', '.join(dict.fromkeys(f.grant for f in open_)) or 'Moduswechsel oder Regel allow'
        if self.ask_human(command, reason, keys, [] if escalation or pm.escalates(command) else [('shell', command)]):
            self.approved.add(command)
            return None
        if getattr(self.approver, 'denied', False):
            # Like Hermes: the human said no. Nothing is remembered; the model is told to stop.
            return (f'Abgelehnt: Der Mensch hat NICHT zugestimmt ({reason}). Befehl erhalten: {command!r}. '
                    'Diesen Befehl nicht wiederholen, nicht umformulieren und dasselbe Ergebnis nicht über einen '
                    'anderen Befehl versuchen. Ohne diesen Schritt weiterarbeiten oder in finish unter blockers '
                    f'nennen (Erlaubnis: {grants}).')
        alternative = open_[0].alternative if open_ else 'ohne diesen Befehl weiterarbeiten'
        return (f'Abgelehnt ohne menschliche Freigabe: {reason}. Befehl erhalten: {command!r}. '
                f'Erlaubt ohne Freigabe: alle normale Arbeit im Repository. Alternative: {alternative}. '
                f'Der Mensch kann das erlauben (Erlaubnis: {grants}) – nenne es in finish unter blockers, statt es zu umgehen.')

    def allowed_without_question(self, command: str) -> bool:
        """Whether ``check`` lets the command run without asking the human (kch's own commands, e.g. the
        test count at the start: in the mode "Fragen" or the plan mode without sandbox they do not run)."""
        asked, approved = [], set(self.approved)
        approver, self.approver = self.approver, lambda *_a, **_k: asked.append(1) or False
        try:
            return self.check(command) is None and not asked
        finally:
            self.approver, self.approved = approver, approved  # a check only: nothing approved by it

    def ask_human(self, text: str, reason: str, keys: set, subjects: list) -> bool:
        """One question to the human (terminal or TUI dialog). Answers: once, always in this session
        (``keys``), always in this project (stored allow rules for ``subjects``: (kind, subject) pairs), no."""
        if isinstance(self.approver, TTYApprover):
            allowed = self.approver(text, reason, keys, persist=bool(subjects))
            if allowed and getattr(self.approver, 'project', False):
                self.approver.project = False
                for kind, subject in subjects:
                    self.permissions.remember(kind, subject)
            return allowed
        return self.approver(text, reason)

    def plan_ok(self, command: str) -> bool:
        """Plan mode: with the sandbox the repository is mounted read-only (a fact), else only known
        read-only commands run."""
        from .permissions import is_readonly
        return self.use_bwrap or is_readonly(command)

    def _foreground(self, command: str) -> bool:
        """sudo (approved/granted) needs the user's terminal and no sandbox (no_new_privs)."""
        return command in self.approved and ESCALATION.search(command) is not None

    def run(self, command: str, timeout_s: Optional[float] = None, separate: bool = False,
            handover: bool = False) -> ShellResult:
        """Run to the end of the command itself – without a time limit unless ``timeout_s`` (the
        call) or the config sets one. A child it left running (``server &``, a daemon holding the
        output pipe) is ended with the command's process group right after the command exits, and
        the output says so. Ctrl-C ends only this command; the task goes on.

        ``handover`` (the model's shell/run_tests without its own timeout_s): still running after
        ``background_after`` seconds, the command is not ended but returned with ``background`` set – the caller
        turns it into a background process, so a hanging command never blocks the model."""
        timeout = timeout_s if timeout_s and timeout_s > 0 else self.timeout_s
        # a time limit (the call's or the human's shell_timeout_s) means waiting was chosen: no handover then
        after = self.background_after if handover and not timeout and not separate else 0
        guard = git_guard(self.ws.repo)
        guard.check()  # a write delayed by a background process
        err_file = tempfile.NamedTemporaryFile(prefix='kch-stderr-', delete=False) if separate else None
        try:
            if self._foreground(command):
                result = self._run_foreground(command, timeout, err_file)
            else:
                result = self._run(command, timeout, err_file, after)
        finally:
            if err_file is not None:
                err_file.close()
                try:
                    with open(err_file.name, 'rb') as fh:
                        err_text = fh.read()[-2_000_000:].decode('utf-8', 'replace')
                finally:
                    os.unlink(err_file.name)
        if err_file is not None:
            result.stderr = err_text
        if command in self.approved:
            guard.accept()
        else:
            result.output += guard.check()
        if result.sandboxed and 'Read-only file system' in result.output:
            result.output += ('\n[Hinweis] Außerhalb von Repository, /tmp und Werkzeug-Caches ist die Sandbox nur lesbar. '
                              'Braucht die Aufgabe einen anderen Ort, den Menschen um Erlaubnis bitten (outside:/pfad).')
        return result

    def _sink(self) -> Optional[Path]:
        if self.log_dir is None:
            return None
        try:
            self.log_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            return None
        while True:  # after kch resume the run directory already has logs: never append to one
            self.commands += 1
            path = self.log_dir / f'shell-{self.commands:04d}.log'
            if not path.exists():
                return path

    def _wait(self, proc: subprocess.Popen, reader: _Capture, command: str, timeout: Optional[float],
              sink: Optional[Path], after: float = 0) -> str:
        """Wait for the command: '' when it ended, 'timeout' when ``timeout`` is reached (the caller ends it),
        'handover' when it still runs after ``after`` seconds (the caller hands it over, nothing is ended).
        Notes progress while it runs."""
        start = time.monotonic()
        notes = 0
        while True:
            now = time.monotonic()
            left = None if timeout is None else start + timeout - now
            if left is not None and left <= 0:
                return 'timeout'
            if after > 0 and now - start >= after:
                return 'handover'
            step = 0.5 if self.progress is not None or after > 0 else None  # None = wait for the end itself
            if left is not None:
                step = left if step is None else min(step, left)
            try:
                proc.wait(timeout=step)
                return ''
            except subprocess.TimeoutExpired:
                pass
            elapsed = time.monotonic() - start
            if self.progress is not None and self.progress_every > 0 and elapsed >= (notes + 1) * self.progress_every:
                notes = int(elapsed // self.progress_every)
                try:
                    self.progress(command, elapsed, reader.last_line(), str(sink or ''))
                except Exception:  # a display problem never ends the command
                    pass

    @staticmethod
    def _limit_note(timeout: float) -> str:
        return (f'\n[Zeitlimit {timeout:.0f}s erreicht: das Zeitlimit hat den Befehl samt Kindprozessen beendet, nicht der '
                'Befehl selbst. Ohne timeout_s bzw. mit größerem läuft er bis zu seinem Ende; Server/Watcher: proc_start.]')

    # The TUI owns the terminal (raw mode): a foreground command must not read it (sudo would split the
    # password keystrokes between itself and the TUI input). Set by the TUI; kch run/chat keep the terminal.
    detach_terminal = False

    _INTERRUPTED = ('\n[Vom Menschen mit Strg-C abgebrochen – nur dieser Befehl, der Auftrag läuft weiter. Den Befehl '
                    'nicht unverändert wiederholen; kleiner/anders vorgehen oder in finish unter blockers nennen.]')

    def _run_foreground(self, command: str, timeout: Optional[float], err_file=None) -> ShellResult:
        """Without sandbox and in kch's own session: sudo asks for the password on the user's terminal
        itself (kch never sees it). Without a terminal sudo fails at once instead of hanging."""
        sink = self._sink()
        proc = subprocess.Popen(['bash', '-c', command], cwd=self.ws.repo, stdout=subprocess.PIPE,
                                stderr=err_file or subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                env=child_env(PYTHONDONTWRITEBYTECODE='1'), start_new_session=self.detach_terminal)
        reader = _Capture(proc.stdout, sink)
        reader.start()
        interrupted = timed_out = False
        try:
            try:
                timed_out = self._wait(proc, reader, command, timeout, sink) == 'timeout'
            except KeyboardInterrupt:
                interrupted = True
            if timed_out or interrupted:
                _kill_tree(proc.pid)
                proc.wait()
            reader.join(2.0)
        finally:
            if proc.poll() is None:  # a second Ctrl-C here: the command never outlives the step
                _kill_tree(proc.pid)
        output = reader.text()
        if self.detach_terminal and re.search(r'a terminal is required|a password is required|no tty present', output):
            output += ('\n[Hinweis] sudo braucht ein Passwort; in der TUI fragt sudo nicht (das Terminal gehört der '
                       'Oberfläche). Den Schritt in finish unter blockers nennen; der Mensch führt ihn aus oder nutzt '
                       'kch --cli / kch run im Terminal, dort fragt sudo selbst.')
        elif re.search(r'a terminal is required|a password is required|no tty present', output):
            output += ('\n[Hinweis] sudo braucht ein Passwort, kch läuft aber ohne Terminal. kch im Terminal starten '
                       '(dann fragt sudo dort selbst) oder vorher im selben Terminal "sudo -v" ausführen.')
        if interrupted:
            return ShellResult(command, 130, output + self._INTERRUPTED, interrupted=True, log=str(sink or ''))
        if timed_out:
            return ShellResult(command, 124, output + self._limit_note(timeout), timed_out=True,
                               log=str(sink or ''))
        return ShellResult(command, proc.returncode, output, log=str(sink or ''))

    def _run(self, command: str, timeout: Optional[float], err_file=None, after: float = 0) -> ShellResult:
        argv = self.argv_for(command, command in self.approved, wrap=True)
        sink = self._sink()
        if sink is None:
            after = 0  # a handed-over command needs its log file
        started = time.monotonic()
        proc = subprocess.Popen(argv, cwd=self.ws.repo, stdout=subprocess.PIPE, stderr=err_file or subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, env=child_env(PYTHONDONTWRITEBYTECODE='1'),
                                start_new_session=True)  # no controlling terminal: /dev/tty prompts fail at once
        reader = _Capture(proc.stdout, sink)
        reader.start()
        timed_out = group_left = pipe_held = interrupted = False
        try:
            try:
                state = self._wait(proc, reader, command, timeout, sink, after)
                timed_out = state == 'timeout'
                if state == 'handover':  # still running: nothing is ended, the reader keeps streaming to the log
                    return ShellResult(command, -1, reader.text(), sandboxed=self.use_bwrap, log=str(sink),
                                       background=(proc, time.monotonic() - started))
            except KeyboardInterrupt:
                # Own session: Ctrl-C does not reach the command; kch ends exactly its group, the task goes on.
                interrupted = True
            if not timed_out and not interrupted:
                reader.join(1.0)  # the rest of the output; a background child may hold the pipe open
                group_left = _group_alive(proc.pid)
            if timed_out or group_left or interrupted:
                _kill_group(proc.pid)  # the whole process group: no child keeps running after the step
                proc.wait()
            reader.join(2.0)
        except BaseException:
            _kill_group(proc.pid)  # a second Ctrl-C here: nothing of the command outlives the step
            raise
        pipe_held = reader.is_alive()  # a process in its own session (setsid/daemon) still holds the pipe
        output = reader.text()
        if _LEFTOVER in output:
            output = output.replace(_LEFTOVER + '\n', '').replace(_LEFTOVER, '')
            group_left = True
        log = str(sink or '')
        if interrupted:
            return ShellResult(command, 130, output + self._INTERRUPTED, interrupted=True,
                               sandboxed=self.use_bwrap, log=log)
        if timed_out:
            return ShellResult(command, 124, output + self._limit_note(timeout),
                               timed_out=True, sandboxed=self.use_bwrap, log=log)
        if group_left:
            output += ('\n[Hintergrundprozesse dieses Befehls wurden nach seinem Ende beendet (Prozessgruppe). '
                       'Für Server/Watcher proc_start nutzen.]')
        if pipe_held:
            output += ('\n[Ein abgekoppelter Prozess (eigene Sitzung, z. B. setsid/Daemon) läuft weiter und hält die '
                       'Ausgabe offen; er gehört nicht zu diesem Befehl und wird nicht beendet. Für Server proc_start nutzen.]')
        return ShellResult(command, proc.returncode, output, sandboxed=self.use_bwrap, log=log)
