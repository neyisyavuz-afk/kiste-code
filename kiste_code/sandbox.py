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
* Sandbox (bubblewrap, when available): system read-only, repository, temporary folders and the usual
  toolchain caches writable, so builds and installs behave as without a sandbox. The Git data is a
  mount point (cannot be swapped), its hooks are read-only, and after each command a guard reverts
  config entries that would execute programs outside the sandbox (``gitguard``). kcode's own programs are
  looked up outside everything a command can write to (``trust_path``), and its git calls that read files
  run in the sandbox themselves (``Workspace.confine``).
* Without bubblewrap only the command check is left; it then also asks for writes outside the repository.
* ``sudo`` (approved or granted) runs outside the sandbox with the user's terminal, so sudo asks for
  the password there itself; kcode never sees, stores or logs it.

Patterns are adapted from Hermes-Agent ``tools/approval_detection.py`` (``DANGEROUS_PATTERNS``).
"""
from __future__ import annotations

import fnmatch
import glob
import json
import os
import re
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import weakref
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from .gitguard import git_dirs, git_guard, module_dirs, own_git  # noqa: F401  (git_guard: used through this module)
from .permissions import chained, escalates, executed_text, hard_block, is_readonly, shortened
from .shellread import Command, Script, Word, every, program, read, skip_options, started

_WORD = r'(?:"(?:\\.|[^"\\])*"|\'[^\']*\'|\\.|[^\s"\'\\;|&()<>`])+'  # one shell word, quotes included
# ``git`` with its global options (``-C "my dir"``, ``-c key="a b"``, ``--no-pager``) before the subcommand.
_GIT = (r'\bgit(?:\s+(?:-[Cc]|--git-dir|--work-tree|--namespace)\s+' + _WORD + r'|\s+--[\w-]+(?:=' + _WORD
        + r')?|\s+-[pP])*\s+')
_END = r'(?![\w-])'
_ARGS = r'[^\n;&|]*'  # the rest of one simple command
_CMD = r'(?:^|[;&|(`\n]\s*|\$\(\s*|\bxargs\s+(?:-\S+\s+)*|\bexec\s+|\bnohup\s+|\btime\s+|\benv\s+(?:\w+=\S*\s+)*)'  # command position

# Grant names (what a human can permit for the session) and what they mean.
GRANTS = {
    'discard': 'discard changes (git reset --hard/clean/checkout --/restore/stash)',
    'commit': 'create commits and tags',
    'push': 'git push (without --force)',
    'force-push': 'git push --force (and a normal push)',
    'history': 'rewrite history (rebase, merge, cherry-pick, revert, delete a branch …)',
    'delete-outside': 'delete outside the repository',
    'sudo': 'sudo/su',
    'system': 'system services, other processes, disks',
    'global-install': 'global package install',
    'remote-script': 'run a downloaded script directly (curl … | sh)',
    'github': 'publish on GitHub (create/merge a PR, issue, comment, release, start a workflow)',
    'all': 'everything (except deny_commands)',
}
_ALONE = r'(?=\s*(?:$|[\n;&|)]|\d?>))'  # nothing but a redirection behind it
_WORKTREE = 'git worktree remove --force discards the changes in it'
# (pattern, reason, safe alternative, grant)
RISKY_PATTERNS: list[tuple[str, str, str, str]] = [
    (_GIT + r'stash' + _END + r'(?!\s+(list|show)' + _END + r')', 'git stash hides changes',
     'look at git_diff, edit_file the spot', 'discard'),
    (_GIT + r'reset' + _END + _ARGS + r'\s--(hard|merge|keep)' + _END, 'git reset --hard discards changes',
     'change the individual spots back', 'discard'),
    (_GIT + r'clean' + _END + r'(?!' + _ARGS + r'\s(-n|--dry-run)' + _END + r')', 'git clean deletes untracked files',
     'first git clean -n, then delete the specific files', 'discard'),
    (_GIT + r'checkout' + _END + _ARGS + r'(\s--(\s|$)|\s\.(\s|$)|\s-f' + _END + r'|\s--force' + _END + r')',
     'git checkout -- discards changes to files', 'edit_file for the spot', 'discard'),
    (_GIT + r'restore' + _END + r'(?!' + _ARGS + r'--staged' + _END + r')', 'git restore discards changes',
     'edit_file for the spot', 'discard'),
    (_GIT + r'switch' + _END + _ARGS + r'\s(--discard-changes|-f|--force)' + _END, 'git switch discards changes',
     'back up the changes first', 'discard'),
    (_GIT + r'push' + _END + _ARGS + r'(\s-f' + _END + r'|\s--force|\s\+\S)', 'git push --force overwrites the remote',
     'a normal push after talking it through', 'force-push'),
    (_GIT + r'push' + _END, 'git push publishes commits', 'leave the changes in the working tree; the human decides', 'push'),
    (_GIT + r'(commit(?!\s+--help' + _END + r')(?!\s+--dry-run' + _END + r'(?!(?s:.*)no-d))|tag(?!\s*(?:[;&|\n)]|$)|\s+(?:-l|--list|-n\d*|--sort\S*|--contains|--points-at|--merged)' + _END + r'))' + _END, 'git commit/tag creates commits', 'leave the changes in the working tree; the human commits',
     'commit'),
    (_GIT + r'(rebase|merge|cherry-pick|revert|am|filter-branch|filter-repo|gc|update-ref|reflog\s+(?:expire|delete))' + _END
     + r'(?!\s+--abort' + _ALONE + r')',
     'changes the history', 'leave the changes in the working tree; the human decides', 'history'),
    (_GIT + r'worktree\s+remove' + _END + _ARGS + r'\s(-f+|--force)' + _END, _WORKTREE,
     'git worktree remove (keeps a worktree with changes)', 'discard'),
    (_GIT + r'branch' + _END + _ARGS + r'\s(?-i:-D|-f|--force)' + _END, 'git branch -D deletes a branch', 'leave the branch as it is',
     'history'),
    # every gh call that is not a known reading one (view/list/status/checks/diff/log, search, api GET)
    (r'(?:^|[^\w.-])gh\s+(?!api\b|status\b|search\b|browse\b|help\b|version\b|--version\b|auth\s+status\b|'
     r'[\w-]+\s+(?:view|list|status|checks|diff|log|watch|clone|download|checkout|co)\b)[\w-]+'
     r'|(?:^|[^\w.-])gh\s+api\b[^\n;&|]*(-X\s*|--method[=\s]+)(POST|PATCH|PUT|DELETE)\b'
     r'|(?:^|[^\w.-])gh\s+api\b[^\n;&|]*\s(-f|-F|--field|--raw-field|--input)\s',
     'publishes or changes on GitHub in the human\'s name', 'github action=… to read; publishing after talking it through',
     'github'),
    (r'(?:^|[^\w.-])gh\s+[\w-]+\s+(?:clone|download|checkout|co)\b', 'gets files or a branch from GitHub',
     'git clone or git fetch', 'github'),
    (_CMD + r'(systemd-run|machinectl|pkexec)\b', 'command outside the sandbox via the system service',
     'run it directly in the repository', 'system'),
    (r'(^|[;&|]\s*)mkfs\b|(^|[;&|]\s*)dd\s+[^\n]*of=/dev/|>\s*/dev/(sd|nvme|hd)', 'write access to a disk',
     'not needed for coding', 'system'),
    (r'\b(curl|wget)\b[^\n]*\|\s*(sudo\s+)?(ba|z|da|k)?sh\b', 'execute remote content directly',
     'download and read it first', 'remote-script'),
    (r'\bsystemctl\s+(-[^\s]+\s+)*(stop|restart|disable|mask|start|enable|kill)\b', 'control a system service',
     'leave services alone', 'system'),
    (r'\b(kill\s+-9\s+-1|killall|pkill)\b|\bshutdown\b|\breboot\b', 'kill other processes/the system',
     'stop your own process on purpose (proc_stop)', 'system'),
    (r':\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:', 'fork bomb', '—', 'system'),
    (r'\b(pip|pip3|npm|pnpm|yarn|cargo)\s+(install|add|uninstall|remove|i)\b[^\n]*(\s-g\b|--global\b|--user\b|--break-system-packages)',
     'global package install', 'use a virtual environment/project folder', 'global-install'),
]
_GIT_LONG = ('--force', '--hard', '--merge', '--keep', '--discard-changes')
_GIT_OPTION = re.compile(r'(?<=\s)--[a-z]+(?:-[a-z]*)*(?=[\s;&|)]|$)')
_COMPILED = [(re.compile(p, re.I), reason, alt, grant) for p, reason, alt, grant in RISKY_PATTERNS]


@dataclass
class Finding:
    reason: str
    alternative: str
    grant: str
    key: str  # what an "always" approval covers: reason + matched words


_DELETES = ('rm', 'rmdir', 'shred', 'unlink')
_VALUED = {'touch': 'rdt', 'mkdir': 'm', 'install': 'mogt', 'sed': 'efl', 'cp': 'tS', 'ln': 'tS', 'mv': 'tS', 'truncate': 'rs'}


def _written(words: list[str]) -> list[str]:
    """The paths a simple command writes to (what a first look at its arguments tells; best effort)."""
    name, args = words[0], words[1:]
    plain, rest = [], args
    while rest:
        if rest[0].startswith('-') and rest[0] != '-':
            rest = skip_options(rest, _VALUED.get(name, ''))
        else:
            plain, rest = [*plain, rest[0]], rest[1:]
    into = [args[i + 1] for i, w in enumerate(args[:-1]) if name in ('cp', 'ln', 'install', 'mv') and re.fullmatch(r'-\w*t', w)]
    if name in ('tee', 'touch', 'mkdir', 'truncate', 'chmod', 'chown', 'chgrp', 'mv'):
        return plain + into
    if name in ('cp', 'ln', 'install', 'rsync'):
        return into or (plain[-1:] if len(plain) > 1 else [])
    if name == 'sed' and any(re.match(r'-[A-Za-z]*i|--in-place', w) for w in args):
        given = any(re.match(r'-[A-Za-z]*[ef]$|--(expression|file)', w) for w in args)
        return plain if given else plain[1:]  # the first argument is the script
    if name == 'dd':
        return [w[3:] for w in args if w.startswith('of=')]
    if name in ('curl', 'wget'):
        long = '--output' if name == 'curl' else '--output-document'
        short = '-o' if name == 'curl' else '-O'
        return [args[i + 1] for i, w in enumerate(args[:-1]) if w in (short, long)] + [
            w.split('=', 1)[1] for w in args if w.startswith(long + '=')]
    return []


def _find_paths(words: list[str]) -> list[str]:
    paths, follow = [], ''
    for w in words[1:]:
        if w in ('-H', '-L', '-P') and not paths:
            follow = '/' if w != '-P' else ''  # a path that is a link is searched like the folder it names
        elif w.startswith(('-', '(', '!')):
            break
        else:
            paths.append(w if w.endswith('/') else w + follow)
    return paths or ['.']


# A path that ``mktemp`` (without -u) created earlier in the same command: new and the session's
# own. Stands for the value of the variable it was assigned to; the NUL cannot appear in a command.
_MKTEMP_ROOT = Path('/\0kch-mktemp')
_ASSIGN = re.compile(r'^([A-Za-z_]\w*)=(.*)$', re.S)
_VAR = re.compile(r'\$\{([A-Za-z_]\w*)\}|\$([A-Za-z_]\w*)')
_REBIND = re.compile(r'\s*(read|unset|mapfile|readarray|getopts|printf|for|select|declare|local|export|typeset|let)\b')
# Options of mktemp with which the new path is its own; $TMPDIR may be part of the template.
_MKTEMP_OPTION = re.compile(r'(?:[-\w.%/=,+]|\$TMPDIR\b|\$\{TMPDIR(?::?-[\w./]*)?\})+')


def _new_by_mktemp(word: Word) -> bool:
    """Exactly ``NAME=$(mktemp [options])``: only then the value is the new path itself (``-u`` only prints a name)."""
    if [script.source for script in word.inner] != [word.partition('=')[2]] or len(word.inner[0].parts) != 1:
        return False
    made = word.inner[0].commands[0] if word.inner[0].commands else Command()
    return made.words[:1] == ['mktemp'] and not made.redirects and all(
        _MKTEMP_OPTION.fullmatch(w) and not re.match(r'-[A-Za-z]*u', w) and not shortened(w, '--dry-run') for w in made.words[1:])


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


def _targets(script: Script, base: Optional[Path], values: Optional[dict] = None) -> tuple[
        list[tuple[str, str, bool, Optional[Path]]], list[tuple[str, str, Optional[Path]]], list[str]]:
    """Every deletion as (as written, resolved, whole, base) – ``rm``/``rmdir``/``shred``/``unlink``,
    ``find … -delete`` / ``-exec rm``, ``… | xargs rm``, also inside ``bash -c "…"`` –, every other write
    as (as written, resolved, base), and the path of every worktree removed with --force. Variables assigned
    earlier in the same command are filled in (``d=$(mktemp -d) && rm -rf $d``); an unknown one stays as written.
    ``whole`` = the path itself goes (rm), not only matches below it (find). ``base`` is the working directory the
    path is relative to (after ``cd``); None = unknown."""
    out: list[tuple[str, str, bool, Optional[Path]]] = []
    writes: list[tuple[str, str, Optional[Path]]] = []
    worktrees: list[str] = []
    values = dict(values or {})  # None = assigned, but to something unknown
    around: list[tuple[Optional[Path], dict]] = []  # what holds outside of "( … )"
    previous: list[str] = []

    def target(word: str) -> tuple[str, str]:
        resolved = _expand(word, values) if '$' in word else word
        return word, word if resolved is None else resolved

    def within(inner: Script, known: dict) -> None:
        found = _targets(inner, base, known)
        out.extend(found[0])
        writes.extend(found[1])
        worktrees.extend(found[2])
    for part in script.parts:
        if part == '(':
            around.append((base, dict(values)))
        elif part == ')' and around:
            base, values = around.pop()
        if isinstance(part, str):
            continue
        for inner in part.inner:
            within(inner, values)
        for run in part.runs:
            within(run, {})
        writes += [(*target(to), base) for op, to in part.redirects
                   if '>' in op and to != '/dev/null' and not (op == '>&' and re.fullmatch(r'\d*-?', to)) and not to.inner]
        words = part.words
        declared = words[1:] if words and words[0] in ('export', 'local', 'declare', 'readonly') else words
        assigns = [_ASSIGN.match(w) for w in declared]
        if assigns and all(assigns):
            for m, word in zip(assigns, declared):  # a plain assignment (no command after it): remembered for later words
                new = f'{_MKTEMP_ROOT}/\0{len(values) + 1}' if _new_by_mktemp(word) else _expand(m.group(2), values)
                values[m.group(1)] = new if new and not new.startswith('(') else None
            continue
        text = ' '.join(words)
        rebinds = _REBIND.match(text)
        prints = not part.inner and bool(words) and (  # echo "dir=$dir" assigns nothing
            words[0] == 'echo' or (words[0] == 'printf' and len(words) > 1 and words[1][:1] not in ('-', '$')))
        for name in [] if prints else list(values):
            if re.search(rf'(?<![\w$]){name}\+?=', text) or (
                    rebinds and re.search(rf'(?<![\w${{/.-]){name}(?![\w/.-])', text)):
                values[name] = None  # set another way (read, unset, for, printf -v, +=, …): unknown now
        deletes = any(name in _DELETES for name, *_ in started(words))
        words = program(words)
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
            if deletes:
                if previous and previous[0] == 'find':
                    out += [(*target(p), False, base) for p in _find_paths(previous)]
                else:
                    out.append(('(input from xargs)', '(input from xargs)', True, None))
        elif words[0] in _DELETES:
            out += [(*target(w), True, base) for w in words[1:] if not w.startswith('-')]
        elif words[0] == 'find' and ('-delete' in words or deletes):
            out += [(*target(p), False, base) for p in _find_paths(words)]
        elif words[0] == 'git':
            sub, args = _git_words(words)
            if sub == 'worktree' and args[:1] == ['remove'] and any(re.fullmatch(r'-f+|--force', w) for w in args):
                worktrees += [target(w)[1] for w in args[1:] if not w.startswith('-')]
        else:
            writes += [(*target(w), base) for w in _written(words)]
        previous = words
    return out, writes, worktrees


def _git_words(words: list[str]) -> tuple[str, list[str]]:
    """(subcommand, its arguments) of a git command, else ('', [])."""
    if not words or words[0] != 'git':
        return '', []
    rest = words[1:]
    while rest and rest[0].startswith('-'):  # global options (-C dir, -c k=v)
        rest = rest[2:] if rest[0] in ('-C', '-c') else rest[1:]
    return (rest[0], rest[1:]) if rest else ('', [])


def _checkout_path(words: list[str], repo: Path) -> Optional[str]:
    """``git checkout [rev] <path>`` (no ``--``) also overwrites the file: which path, if any."""
    sub, args = _git_words(words)
    if sub != 'checkout' or any(w in ('-b', '-B', '--orphan') for w in args):
        return None
    for word in args:
        if not word.startswith('-') and word != '.' and (repo / word).exists():
            return word
    return None


def _reset_commit(words: list[str], repo: Path) -> Optional[str]:
    """``git reset <commit>`` moves the branch (history); ``git reset [HEAD] <path>`` only unstages."""
    sub, args = _git_words(words)
    if sub != 'reset' or '--' in args:
        return None
    words = [w for w in args if not w.startswith('-')]
    if not words or words == ['HEAD'] or words[0] == 'HEAD' and len(words) > 1:
        return None
    first = words[0]
    if (repo / first).exists():
        return None
    if re.search(r'[~^]|^[0-9a-f]{7,40}$|^@', first) or own_git(
            ['rev-parse', '-q', '--verify', first + '^{commit}'], repo).returncode == 0:
        return first
    return None


_CONTAINER = re.compile(r'^(docker|podman|nerdctl)$')


def _container_risk(words: list[str], repo: Path, allowed: list[Path]) -> Optional[str]:
    """A container with host privileges or a host directory outside the repository is root on the
    machine (docker group). Ordinary container use (compose up, run with the repo mounted) is fine."""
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
            spec = re.sub(r'^(?:\$\{?PWD\}?|\$\(pwd\))', lambda _: str(repo), spec)
        if spec and (spec.startswith(('/', '~', '.', '$')) and _outside(
                spec if spec.endswith('/') else spec + '/', repo, allowed, False, repo, shown=spec)):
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


def _real_places(target: str, base: Path) -> set[Path]:
    """Where a deletion really happens when folders on the way are links. The last name itself is not followed (rm
    removes a link, not what it names) unless "/" or "." comes behind it."""
    joined = os.path.join(base, os.path.expanduser(target))
    places = set()
    for match in [joined, *(glob.glob(joined) if glob.has_magic(joined) else [])]:
        folder, name = os.path.split(match)
        places.add(Path(os.path.realpath(match)) if name in ('', '.', '..') else Path(os.path.realpath(folder)) / name)
    return places


def _outside(target: str, repo: Path, allowed: list[Path], whole: bool = True,
             base: Optional[Path] = None, own_temp: Optional[Callable[[Path], bool]] = None,
             shown: str = '') -> Optional[str]:
    """Why deleting ``target`` is not ordinary work inside the repository (None = fine), as it is written and where
    links lead. ``own_temp`` says whether a path below a temp root was created by this session; ``shown`` is
    the target as written (before variables were filled in)."""
    shown = shown or target
    why = _outside_as_written(target, repo, allowed, whole, base, own_temp, shown)
    if why or '\0' in f'{base}{target}':  # below what mktemp made
        return why
    roots = [Path(os.path.realpath(root)) for root in (repo, *allowed)]
    whys = (_outside_as_written(str(place), roots[0], roots[1:], whole, None, own_temp, f'{shown} → {place}')
            for place in sorted(_real_places(target, base or repo)))
    return next(filter(None, whys), None)


def _outside_as_written(target: str, repo: Path, allowed: list[Path], whole: bool, base: Optional[Path],
                        own_temp: Optional[Callable[[Path], bool]], shown: str) -> Optional[str]:
    if '$' in target or '`' in target:
        return f'{shown} (variable, target unknown)'
    path = Path(os.path.expanduser(target))
    if not path.is_absolute() and base is None:
        return f'{shown} (after cd, target unknown)'
    full = Path(os.path.normpath(path if path.is_absolute() else (base or repo) / path))
    if _MKTEMP_ROOT in full.parents and re.fullmatch('\0[0-9]+', full.relative_to(_MKTEMP_ROOT).parts[0]):
        return None  # exactly what mktemp made in this command, or something inside it (no ${d}x, no $d*)
    target = shown
    if full == repo and not whole:
        return None  # find . -name '*.pyc' -delete: only matches inside
    if full == repo or full in repo.parents:
        return f'{target} (the whole repository)'
    if full == repo / '.git' or (repo / '.git') in full.parents:
        return f'{target} (.git of the repository)'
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
        return f'{target} (outside the repository; below {temp} not created by this session)'
    return f'{target} (outside the repository)'


def _own_worktree(path: str, repo: Path, own_temp: Optional[Callable[[Path], bool]]) -> bool:
    """A worktree this session made in a temp folder: removing it is cleaning up, like rm -rf there. Only for a full
    path: git also takes the name of a worktree that lies somewhere else."""
    return path.startswith('/') and not Path(os.path.normpath(path)).is_relative_to(repo) and not _outside(
        path, repo, [], own_temp=own_temp)


def _writes_outside(resolved: str, repo: Path, allowed: list[Path], base: Optional[Path]) -> Optional[Path]:
    """The path when a write lands outside the repository, temp folders and granted places. An unknown target
    (a variable from outside the command) is no finding: this is a check for the usual case, not a barrier."""
    path = Path(os.path.expanduser(resolved))
    if '$' in resolved or '`' in resolved or '\0' in resolved or (base is None and not path.is_absolute()):
        return None
    full = Path(os.path.normpath(path if path.is_absolute() else (base or repo) / path))
    real = Path(os.path.realpath(full))
    if full.is_relative_to('/dev') or any(real.is_relative_to(os.path.realpath(root)) for root in (repo, *TEMP_ROOTS, *allowed)):
        return None
    return full


def risky_findings(command: str, repo: Optional[Path] = None, allowed: Optional[list[Path]] = None,
                   own_temp: Optional[Callable[[Path], bool]] = None, writes: bool = False) -> list[Finding]:
    """Every risky part of a command (pattern matches, deletions outside the repository, file
    checkouts, branch resets, privileged containers). ``writes``: other writes outside the repository too – without
    the sandbox, which has everything else read-only, the human is asked instead."""
    # git takes a shortened option (--forc) for the long one: written out before the patterns are matched
    text = _GIT_OPTION.sub(lambda m: next((o for o in _GIT_LONG if shortened(m[0], o)), m[0]), executed_text(command))
    script = read(command)
    force = '|force' if re.search(r'\s(-f|--force\S*)(?=\s|$)', text) else ''
    found = []
    if script.unclear:
        found.append(Finding(f'kcode cannot tell for sure what this command runs ({script.unclear})',
                             'write it in simpler steps', 'all', f'unclear|{command}'))
    found += [Finding('root rights', 'work without root or ask the human', 'sudo', f'root rights|{name}{force}') for name in escalates(command)]
    for pattern, reason, alt, grant in _COMPILED:
        for m in pattern.finditer(text):
            found.append(Finding(reason, alt, grant, f'{reason}|{" ".join(m.group(0).split())[:60]}{force}'))
    if repo is None:
        return found
    allowed = allowed or []
    for words in (program(c.words) for c in every(script)):
        path = _checkout_path(words, repo)
        if path:
            found.append(Finding(f'git checkout of a file discards its changes ({path})',
                                 'edit_file for the spot', 'discard', f'checkout|{path}'))
        commit = _reset_commit(words, repo)
        if commit:
            found.append(Finding(f'git reset to {commit} moves the branch', 'leave the history as it is', 'history',
                                 f'reset|{commit}'))
        container = _container_risk(words, repo, allowed)
        if container:
            found.append(Finding(f'container with rights on the machine ({container})',
                                 'mount only the repository, no host privileges', 'system', f'container|{container}'))
    deleted, written, worktrees = _targets(script, repo)
    for shown, resolved, base in written if writes else []:
        full = _writes_outside(resolved, repo, allowed, base)
        if full is not None:
            found.append(Finding(f'writes outside the repository ({shown})', 'write inside the repository or below /tmp',
                                 f'outside:{full}', f'Write|{full}'))
    forced = [f for f in found if f.reason == _WORKTREE]
    if forced and len(forced) == len(worktrees) and all(_own_worktree(path, repo, own_temp) for path in worktrees):
        found = [f for f in found if f not in forced]
    for target, resolved, whole, base in deleted:
        why = _outside(resolved, repo, allowed, whole, base, own_temp, shown=target)
        if why:
            found.append(Finding(f'Delete: {why}', 'delete only files inside the repository', 'delete-outside',
                                 f'Delete|{delete_key(target, resolved, base)}'))
    return found


def delete_key(target: str, resolved: str = '', base: Optional[Path] = None) -> str:
    """One spelling per deletion target, so an approval ("a = always") covers the same target however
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


# ---- grants from the human ---------------------------------------------------------------------
_PERMIT = re.compile(r'\b(du darfst|darfst|dürfen|darf|erlaubt|erlaube|erlaubnis|freigegeben|ist ok|ist okay|'
                     r'ist in ordnung|kannst ruhig|you may|you can|allowed|permission|go ahead|feel free|is fine|is ok)\b', re.I)
_NEGATION = re.compile(r"\b(nicht|kein|keine|keinen|niemals|nie|never|not|no|cannot|\w+n['’]t)\b", re.I)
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
            raise ValueError(f'permission {item!r} unknown; allowed: {", ".join(GRANTS)}, outside:/path')
    return list(dict.fromkeys(items))


# Variables (names, * and ? allowed) that never reach a child process (the model could print them with "env"): kcode's
# own, those the human's config uses for the connection (``models.expand_secret``: api_key_env, "${VAR}" in keys and
# headers) and those listed in ``sandbox_hide_env`` (``config.load_config``).
SECRET_ENV = {'KCODE_*', 'KCH_*', 'BRAVE_SEARCH_API_KEY', 'TAVILY_API_KEY'}
# No command may wait for a human at a prompt nobody sees (stdin is /dev/null, there is no tty).
NON_INTERACTIVE = dict(GIT_PAGER='cat', PAGER='cat', TERM='dumb', NO_COLOR='1', GIT_EDITOR='true', EDITOR='true',
                       VISUAL='true', GIT_TERMINAL_PROMPT='0', GCM_INTERACTIVE='never', SSH_ASKPASS_REQUIRE='never',
                       PIP_NO_INPUT='1', DEBIAN_FRONTEND='noninteractive', PYTHONUNBUFFERED='1')
# Not set: CI=1 – it changes what builds and tests do (warnings as errors, skipped tests), not only prompts.


def child_env(**extra: str) -> dict:
    env = {k: v for k, v in os.environ.items() if not any(fnmatch.fnmatchcase(k, name) for name in SECRET_ENV)}
    env.update({**NON_INTERACTIVE, 'PATH': user_path(), **extra})
    return env


_own_path = ('', '')  # (PATH of kcode's own programs, PATH as the human had it)


def user_path() -> str:
    """The human's PATH, for the shell and the human's own servers."""
    now = os.environ.get('PATH', os.defpath)
    return _own_path[1] if now == _own_path[0] else now


def trust_path(repo: Path, writable: list[Path]) -> None:
    """kcode's own programs (git, rg, gh, bwrap …) run outside the sandbox: they are never looked up in folders a
    sandboxed command can write to (an activated ``.venv/bin`` of the project, a cache, ``.``). Commands and
    servers keep the human's PATH (``user_path``)."""
    global _own_path
    full = user_path()
    roots = [repo, *TEMP_ROOTS, *writable]
    keep = [d for d in full.split(os.pathsep) if os.path.isabs(d)
            and not any(Path(os.path.realpath(d)).is_relative_to(os.path.realpath(root)) for root in roots)]
    _own_path = (os.pathsep.join(keep), full)
    os.environ['PATH'] = _own_path[0]


# Hidden inside the sandbox: kcode's own and the local agent's credentials – nothing a dev
# toolchain reads (ssh, npm, gh, docker, cloud CLIs keep working; add them via sandbox_hide).
SANDBOX_HIDE = ['~/.hermes', '~/.config/kcode', '~/.config/kch', '~/.password-store', '~/.local/share/keyrings']


def hidden_paths(hide: Optional[list] = None) -> list[Path]:
    """The credential stores nobody but kcode reads: hidden in the sandbox, never attached (@file) and never read as
    an instruction file. kcode's configuration counts wherever it is (XDG_CONFIG_HOME)."""
    hide = SANDBOX_HIDE if hide is None else hide
    config = os.environ.get('XDG_CONFIG_HOME')
    if config and '~/.config/kcode' in hide:
        hide = [*hide, f'{config}/kcode', f'{config}/kch']
    return list(dict.fromkeys(Path(os.path.realpath(os.path.expanduser(raw))) for raw in hide))


# Writable inside the sandbox besides repository and /tmp: where toolchains keep caches, package
# stores and virtualenvs, so pip/uv/poetry/npm/pnpm/yarn/bun/cargo/go/maven/gradle/conda work unchanged.
# Deliberately NOT writable: anything with programs on PATH (~/.local/bin, ~/.cargo/bin, ~/go/bin,
# ~/.nvm, ~/.pyenv/shims, site-packages) and kcode's own state – a program planted there would run
# outside the sandbox (kcode's own git, the human's next command).
SANDBOX_WRITABLE = ['~/.cache', '~/.npm', '~/.pnpm-store', '~/.local/share/pnpm/store', '~/.yarn/berry/cache',
                    '~/.local/share/uv/cache', '~/.local/share/virtualenvs', '~/.local/share/pypoetry/virtualenvs',
                    '~/.cargo/registry', '~/.cargo/git', '~/go/pkg', '~/.m2/repository', '~/.gradle/caches',
                    '~/.gradle/wrapper', '~/.gradle/native', '~/.bun/install/cache', '~/.conda/pkgs', '~/.nuget/packages',
                    '~/.julia/compiled', '~/.stack', '~/.cabal/packages']
# The home itself is read-only in the sandbox, so a tool used for the first time could not create its cache there:
# kcode creates the folder when the tool is installed.
_CACHE_OF = {'npm': ['~/.npm'], 'pnpm': ['~/.local/share/pnpm/store'], 'yarn': ['~/.yarn/berry/cache'],
             'cargo': ['~/.cargo/registry', '~/.cargo/git'], 'go': ['~/go/pkg'], 'bun': ['~/.bun/install/cache'],
             'java': ['~/.m2/repository', '~/.gradle/caches', '~/.gradle/wrapper', '~/.gradle/native'],
             'dotnet': ['~/.nuget/packages'], 'pipenv': ['~/.local/share/virtualenvs'], 'bash': ['~/.cache']}
# Sockets in the user's runtime folder (and terminal multiplexers' in /tmp) that start programs outside the sandbox:
# the session bus and systemd, other terminals, editors.
_CONTROL_SOCKETS = ('bus', 'systemd', 'zellij', 'emacs', 'nvim.*', 'vscode-ipc-*.sock', 'wezterm', 'kitty*')
_CONTAINER_SOCKETS = ('/run/docker.sock', '/run/podman/podman.sock', '/run/containerd/containerd.sock',
                      '{runtime}/docker.sock', '{runtime}/podman/podman.sock')
# Output kept per command (memory guard, not a context limit: the loop stores and pages it).
CAPTURE_HEAD = 8 * 1024 * 1024
CAPTURE_TAIL = 8 * 1024 * 1024
# Shell log per command on disk (disk guard: a looping program printing forever must not fill the disk).
SHELL_LOG_MAX = 1024 * 1024 * 1024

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
                        out.write(f'\n…[log ended at {SHELL_LOG_MAX // 1048576} MB; the command keeps running]…\n'.encode())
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
            where = (f'; in the log {self.sink} (read it with shell, e.g. sed -n; read_file reads only inside the repository)'
                     + (f', there up to {SHELL_LOG_MAX // 1048576} MB' if self.logged >= SHELL_LOG_MAX else ''))
        middle = f'\n…[{dropped} bytes of output in the middle not in memory{where}]…\n'.encode() if dropped > 0 else b''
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



def printable(text: str) -> str:
    """Text for a question to the human: control and direction characters are shown as escapes, so nothing of a
    command can be painted over or reordered on the terminal."""
    return ''.join(c if c in '\n\t' or (c.isprintable() or c == '\xa0') else c.encode('unicode_escape').decode() for c in text)


def question_rows(text: str, first: str) -> list[str]:
    """``text`` in rows that fit the terminal: ``first`` before the first one, "  > " before every further line,
    "  … " before the rest of a long one."""
    width = max(20, shutil.get_terminal_size().columns - 6)
    rows = []
    for number, line in enumerate(printable(text).expandtabs(4).split('\n')):
        row, used, lead = '', 0, '  > ' if number else first
        for char in line:
            cells = 2 if unicodedata.east_asian_width(char) in 'WF' else 1
            if used + cells > width:
                rows.append(lead + row)
                row, used, lead = '', 0, '  … '
            row, used = row + char, used + cells
        rows.append(lead + row)
    return rows


# An approver gets (command, reason) and returns True to allow.
Approver = Callable[[str, str], bool]


def deny_all(_command: str, _reason: str) -> bool:
    return False


def approve_all(_command: str, _reason: str) -> bool:
    return True


class TTYApprover:
    """Asks in the terminal like Hermes: y = once, a = always for this command (this session), N = no.
    A "no" keeps nothing (Hermes: a denial is not stored); the refusal tells the model not to retry
    or rephrase it. ``denied`` says whether the last refusal was an explicit "no" of the human."""

    def __init__(self):
        self.always: set[str] = set()
        self.denied = False
        self.project = False  # the last answer was "always in this project" (Shell.ask_human stores the rule)

    def __call__(self, command: str, reason: str, keys: Optional[set] = None, persist: bool = True, detail: str = '') -> bool:
        self.denied = False
        self.project = False
        keys = keys or risky_keys(command) or {reason}
        single = not chained(command)  # "always" never frees a chained command
        if single and keys <= self.always:
            return True
        answer = self.ask(command, reason, detail)
        if answer is None:
            return False
        if answer in ('p', 'projekt', 'project'):
            # sudo & co. are never stored (persist=False: "p" counts once); a deletion glob neither
            if persist and single and not any(k.startswith('Delete|') and glob.has_magic(k) for k in keys):
                self.always |= keys
                self.project = True
            return True
        if answer in ('a', 'immer', 'always'):
            # A deletion glob is never kept: "$X/*" quoted (literal) and unquoted (all files) look alike.
            if single and not any(k.startswith('Delete|') and glob.has_magic(k) for k in keys):
                self.always |= keys
            return True
        if answer in ('j', 'ja', 'y', 'yes'):
            return True
        self.denied = True
        return False

    def ask(self, command: str, reason: str, detail: str = '') -> Optional[str]:
        """The human's answer (y/a/n …), None without a terminal. ``detail``: the arguments of a tool (empty for a shell
        command). The TUI asks in a dialog instead."""
        if not sys.stdin.isatty():
            return None
        why = printable(reason).replace('\n', ' ')
        rows = question_rows(f'{command}\n{detail}' if detail else command, '  ' if detail else '  $ ')
        # Every row is marked and the reason comes again below a long text: no part of it can look like another question.
        again = f'\n  [{len(rows)} lines] {why}' if len(rows) > 1 else ''
        print(f'\n[approval needed] {why}\n' + '\n'.join(rows) + again, file=sys.stderr)
        try:
            return input('  Run it? [y = yes / a = always (session) / p = always in this project / N = no] ').strip().lower()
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
            return input(f'\n[kcode] {printable(text)} – ok? [y/N] ').strip().lower() in ('j', 'ja', 'y', 'yes')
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
    # A folder without its own Git: kcode's shadow Git (GIT_DIR/GIT_WORK_TREE/GIT_INDEX_FILE) stands in for
    # it, so diff, final check, report and undo work unchanged (see checkpoints.Checkpoints.work_env).
    git_env: dict = field(default_factory=dict)
    # Set by the shell with the sandbox: kcode's own git calls that may run programs of the project's Git
    # configuration (filters, textconv) are started in the sandbox like a command.
    confine: Optional[Callable[[list], list]] = None

    @property
    def shadow(self) -> bool:
        return bool(self.git_env)

    def __post_init__(self):
        self.repo = Path(self.repo).resolve()

    def resolve(self, path: str, must_exist: bool = False) -> Path:
        if not isinstance(path, str) or not path.strip():
            raise PathError(f'got path {path!r}; allowed: a path relative to the repository {self.repo}')
        raw = Path(path.strip()).expanduser()
        full = (raw if raw.is_absolute() else self.repo / raw).resolve()
        inside = full == self.repo or self.repo in full.parents
        granted = any(full == root or root in full.parents for root in self.extra)
        if not inside and not granted:
            raise PathError(f'got path {path!r}, which lies outside the repository; '
                            f'allowed: paths below {self.repo} (give them relative, e.g. "src/main.py"); '
                            'other places only with the human\'s permission (outside:/path)')
        if inside and '.git' in full.relative_to(self.repo).parts:
            raise PathError(f'got path {path!r}: the .git directory is locked; '
                            'allowed: git_status/git_diff for the Git state')
        if must_exist and not full.exists():
            raise PathError(f'got path {path!r}: file does not exist. '
                            f'Find existing files with glob(pattern="...")')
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
    interrupted: bool = False  # ended by the human with Ctrl-C
    log: str = ''              # run log file with the whole output ('' = none)
    stderr: Optional[str] = None  # shell_facts separate_stderr: stderr apart from ``output`` (None = merged)
    # Still running after the handover time: (popen, seconds so far). The command was NOT ended; the caller adopts
    # it as a background process (ProcessManager.adopt), its output keeps streaming to ``log``.
    background: Optional[tuple] = None


_LEFTOVER = '__kch_leftover__'
# Runs the command, then looks for processes it left in the sandbox's PID namespace (pid 1 is
# bwrap, $$ this shell); they end with the namespace right after – the output says so. A moment's grace: helpers of
# a finished program (Python's multiprocessing, a server just killed) are on their way out themselves.
_LEFTOVER_WRAPPER = ('c=$KCODE_CMD; unset KCODE_CMD; bash -c "$c"; rc=$?; '
                     'others() { for p in /proc/[0-9]*; do n=${p#/proc/}; [ "$n" = 1 ] || [ "$n" = $$ ] || return 0; done; return 1; }; '
                     'others && sleep 0.3 && others && echo ' + _LEFTOVER + '; exit $rc')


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
    (own user + network namespace, loopback up, ends with kcode); others join it with nsenter."""

    def __init__(self):
        self.popen: Optional[subprocess.Popen] = None
        self.nsenter = shutil.which('nsenter')  # absolute: a command's environment has the human's PATH
        self.pid = 0
        self.note = ''

    @classmethod
    def create(cls) -> Optional['LocalNet']:
        net = cls()
        return net if net.start() else None

    def start(self) -> bool:
        if not (shutil.which('bwrap') and self.nsenter):
            self.note = 'bwrap/nsenter missing'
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
        self.note = 'network namespace could not be created/entered'
        self.stop()
        return False

    @staticmethod
    def _kill(popen: Optional[subprocess.Popen]) -> None:
        if popen is not None and popen.poll() is None:
            popen.kill()
            popen.wait()

    def prefix(self) -> list[str]:
        return [self.nsenter, '--preserve-credentials', '-U', '-n', '-t', str(self.pid), '--']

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
            raise OSError(f'timeout/error on the local fetch: {err}') from None
        try:
            data = json.loads(proc.stdout.decode('utf-8', 'replace'))
        except ValueError:
            raise OSError(f'local fetch failed: {proc.stderr.decode("utf-8", "replace")[-300:]}') from None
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
        if mode != 'none':
            trust_path(ws.repo, self._writable_paths())
        git_guard(ws.repo)  # baseline: the state before the run
        for grant in grants or []:
            self.grant(grant)
        # Deleting below /tmp is free for what this session created (birth time after this moment,
        # or a top-level name that was not there yet), not for older paths of others.
        self.started = time.time()
        self.temp_names = {root: self._listdir(root) for root in TEMP_ROOTS}
        self.bwrap = shutil.which('bwrap') or ''
        # Programs kcode runs outside the sandbox although a cache folder holds them (Playwright's browser, added by
        # the agent): read-only inside.
        self.keep_readonly: list[Path] = []
        self.notes: list[str] = []  # what the human should know about the protection of this folder
        has_bwrap = bool(self.bwrap)
        if mode == 'bwrap' and not has_bwrap:
            raise RuntimeError('sandbox=bwrap requested, but bwrap is not installed')
        # Without network: one shared namespace for the session (localhost works between commands,
        # background servers and the browser); fallback is a fresh namespace per command.
        self.localnet: Optional[LocalNet] = None if network else LocalNet.create()
        works = mode != 'none' and has_bwrap and self._bwrap_works()
        if works:
            self._make_caches()
        self.writable_dirs = self._writable_dirs()
        git_guard(ws.repo).writable = lambda: [ws.repo, *self.writable_dirs, *ws.extra]  # also what is granted later
        error = self._sandbox_error() if works else ''
        if error and self.localnet is not None:
            self.localnet.stop()  # bwrap does not run inside the shared namespace here
            self.localnet = None
            error = self._sandbox_error()
        if (error or mode == 'bwrap' and not works) and self.localnet is not None:
            self.localnet.stop()
        if mode == 'bwrap' and not works:
            # asked for explicitly: a sandbox that does not run here ends the start visibly, never runs without it
            raise RuntimeError('sandbox=bwrap requested, but bwrap does not run here (probe "bwrap … true" failed, '
                               'e.g. no user namespaces); sandbox=auto then uses the command check alone')
        if error:
            # bwrap runs, only this folder's mounts fail: never a silent start without protection
            raise RuntimeError(f'the sandbox cannot be set up for {ws.repo}: {error}. Fix the cause, or start with '
                               '--sandbox none (commands are then checked, but not confined)')
        self.use_bwrap = mode == 'bwrap' or (mode == 'auto' and works)
        if not network and not self.use_bwrap and self.localnet is None:
            # sandbox_network=false is a boundary the human set: without a network namespace it would not hold
            raise RuntimeError('sandbox_network=false requires the network to be off, but here there is no '
                               'network namespace (bwrap/nsenter/user namespaces missing'
                               + (', sandbox=none' if mode == 'none' else '') + '); set sandbox_network=true or '
                               'set up bwrap')
        if self.use_bwrap:
            ws.confine = lambda argv: self._sandbox() + argv
            dirs = git_dirs(ws.repo)
            if dirs is not None and not self._own_git(dirs):
                self.notes.append(f'the Git data of this folder is in {dirs.common}, which does not name this folder as its '
                                  'checkout: read-only in the sandbox (git add and the like fail). A moved worktree: git '
                                  f'worktree repair; otherwise permit it with --allow outside:{dirs.common}')
        if self.use_bwrap and any(Path(sys.prefix).resolve().is_relative_to(d) for d in (ws.repo, *self.writable_dirs)):
            self.notes.append(f'kcode itself is installed in {sys.prefix}, which its commands can change; install it apart '
                              'from projects and caches (uv tool install or pipx install)')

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
        """bubblewrap itself runs here (installed, user namespaces allowed)."""
        try:
            return subprocess.run([self.bwrap, '--unshare-pid', '--ro-bind', '/', '/', '--dev', '/dev', '--proc', '/proc',
                                   'true'], capture_output=True, timeout=20).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            return False

    def _sandbox_error(self) -> str:
        """'' when a command runs in the sandbox as it is set up for this folder, else what bwrap says."""
        try:
            probe = subprocess.run(self._argv('true'), capture_output=True, text=True, timeout=20)
        except (OSError, subprocess.TimeoutExpired) as err:
            return str(err)
        return '' if probe.returncode == 0 else probe.stderr.strip()[-300:] or f'exit code {probe.returncode}'

    def _make_caches(self) -> None:
        for tool, folders in _CACHE_OF.items():
            for raw in folders if shutil.which(tool, path=user_path()) else []:
                if raw in self.writable:
                    try:
                        Path(os.path.expanduser(raw)).mkdir(parents=True, exist_ok=True)
                    except OSError:
                        pass

    def _writable_dirs(self) -> list[Path]:
        """What a command can write besides the project: temp folders and toolchain caches. Resolved once at the
        start (a link the human made, e.g. ~/.cache on another disk, counts; one made later does not)."""
        home = Path.home().resolve()
        found = [Path(os.path.realpath(p)) for p in [*TEMP_ROOTS, *self._writable_paths()]]
        return [p for p in dict.fromkeys(found) if p.is_dir() and not home.is_relative_to(p)]

    @staticmethod
    def _pinned(path: Path, below: Path) -> list[str]:
        """``path`` read-only in the writable folder ``below``. The folders between are mount points too: one of
        them could otherwise be renamed and replaced together with everything in it."""
        out: list[str] = []
        for part in reversed([p for p in path.parents if p.is_relative_to(below) and p != below]):
            out += ['--bind', str(part), str(part)]
        return out + ['--ro-bind', str(path), str(path)]

    def _sandbox(self, approved: bool = False, cwd: Optional[str] = None) -> list[str]:
        """The program call up to the command to run. A later mount lies on top of an earlier one."""
        repo = self.ws.repo
        # Own PID namespace: everything the command started ends with it, also setsid/daemons.
        argv = [self.bwrap, '--unshare-pid', '--ro-bind', '/', '/', '--dev', '/dev', '--proc', '/proc']
        granted = [] if self.readonly_repo() else [
            p for p in self.ws.extra if p.exists() and p.resolve() == p and not any(p.is_relative_to(d) for d in self.writable_dirs)]
        for path in [*self.writable_dirs, *granted]:
            if path.exists():
                argv += ['--bind', str(path), str(path)]
        for path in dict.fromkeys(p.resolve() for p in self.keep_readonly):
            below = next((d for d in self.writable_dirs if path.is_relative_to(d)), None)
            if below is not None and path.exists() and not path.is_relative_to(repo) and not repo.is_relative_to(path):
                argv += self._pinned(path, below)
        argv += ['--ro-bind' if self.readonly_repo() else '--bind', str(repo), str(repo)]
        argv += self._protect_git(approved) + self._hidden()
        argv += ['--die-with-parent', '--chdir', str(repo / cwd) if cwd else str(repo)]
        if not self.network and self.localnet is None:
            argv.append('--unshare-net')
        return (self.localnet.prefix() if self.localnet is not None else []) + argv

    def _argv(self, command: str, approved: bool = False, wrap: bool = False, cwd: Optional[str] = None) -> list[str]:
        """``wrap``: report processes the command left behind (they die with the PID namespace)."""
        if wrap:
            return self._sandbox(approved, cwd) + ['--setenv', 'KCODE_CMD', command, 'bash', '-c', _LEFTOVER_WRAPPER]
        return self._sandbox(approved, cwd) + ['bash', '-c', command]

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

    def _own_git(self, dirs) -> bool:
        """The Git data belongs to this checkout, or the human granted its folder."""
        return dirs.own or all(any(path.is_relative_to(root) for root in self.ws.extra) for path in dirs[:2])

    def _protect_git(self, approved: bool = False) -> list[str]:
        """The Git data stays writable for ordinary git work (add, branch, checkout -b, upstream), but it is a
        mount point (cannot be renamed or replaced by a planted one) and its hooks are read-only unless a human
        approved the command. Config entries that run programs are reverted by ``GitGuard`` after the command."""
        repo, dot = self.ws.repo, self.ws.repo / '.git'
        dirs = git_dirs(repo)
        out = ['--ro-bind', str(dot), str(dot)] if dot.is_file() and not dot.is_symlink() else []
        if dirs is None or not self._own_git(dirs):  # Git data of something else: as read-only as everything outside
            return out
        for path in dict.fromkeys([dirs.common, dirs.gitdir]):
            if not self.readonly_repo():
                out += ['--bind', str(path), str(path)]
            elif not path.is_relative_to(repo):
                out += ['--ro-bind', str(path), str(path)]  # plan mode: no git write either
        if approved or self.readonly_repo():
            return out
        hooks = dirs.common / 'hooks'
        if hooks.is_dir():
            real = hooks.resolve()
            out += ['--ro-bind', str(real), str(real)]
        elif not os.path.lexists(hooks):
            out += ['--tmpfs', str(hooks)]
        for root in dict.fromkeys([dirs.common, dirs.gitdir]):
            for module in module_dirs(root):
                if (module / 'hooks').is_dir() and not (module / 'hooks').is_symlink():
                    out += self._pinned(module / 'hooks', root)
        return out

    def _hidden(self) -> list[str]:
        """Mounts over the credential stores and over sockets through which a command would start programs outside
        the sandbox or, with the network off, reach it."""
        uid = os.getuid()
        runtimes = {f'/run/user/{uid}', os.environ.get('XDG_RUNTIME_DIR') or f'/run/user/{uid}'}
        sockets = [*glob.glob('/run/screen/S-*'), f'/tmp/zellij-{uid}',
                   f'{os.environ.get("TMUX_TMPDIR") or "/tmp"}/tmux-{uid}', f'/tmp/tmux-{uid}']
        for runtime in runtimes:
            sockets += [hit for name in _CONTROL_SOCKETS for hit in glob.glob(f'{glob.escape(runtime)}/{name}')]
            if not self.network:
                sockets += [name.format(runtime=runtime) for name in _CONTAINER_SOCKETS]
        out: list[str] = []
        for path in dict.fromkeys([*hidden_paths(self.hide), *(Path(os.path.realpath(p)) for p in sockets)]):
            if not os.path.exists(path) or self.ws.repo.is_relative_to(path) or path.is_relative_to(self.ws.repo):
                continue  # never hide the repository itself
            out += ['--tmpfs', str(path)] if path.is_dir() else ['--ro-bind', '/dev/null', str(path)]
        return out

    # ---- policy -------------------------------------------------------------------------------
    def check(self, command: str) -> Optional[str]:
        """None when the command may run; else the refusal text.

        Order (kcode/permissions.py): hard block list (never) > deny rules (never) > plan mode (read-only
        only) > ask rules (always a question) > allow rules (single commands, not chained) > risky parts
        not granted for the session: "Allow all" frees them except privilege escalation, every other
        mode asks > "Ask" asks for anything not read-only > everything else runs."""
        perms = self.permissions
        hard = hard_block(command)
        if hard:
            return (f'Refused (hard blocklist: {hard}): {command!r}. This runs in no mode and with no permission; '
                    'choose an alternative without this command.')
        verdict, rule = perms.verdict('shell', command)
        if verdict == 'deny':
            return (f'Refused by rule {rule!r} (deny_commands/permissions.deny): {command!r}. This rule applies in every mode; '
                    'choose an alternative without this command.')
        if perms.mode == 'plan' and not self.plan_ok(command):
            return (f'Refused in plan mode: {command!r} could change files. In plan mode read and plan only '
                    '(read-only commands, search, tools for reading); record the plan with notes_write and finish '
                    'with finish. Implement only after the human switches the mode.')
        escalation = escalates(command) and not ('sudo' in self.grants or 'all' in self.grants)
        # A glob/regex allow rule never frees sudo & co.; only an exact rule (a human's "p" answer) does.
        if verdict == 'allow' and not chained(command) and (not escalation or rule.startswith('shell=')):
            self.approved.add(command)
            return None
        found = risky_findings(command, self.ws.repo, self.ws.extra + self._writable_paths(), self.own_temp,
                               writes=not self.use_bwrap)
        open_ = [f for f in found if not self._granted(f)]
        if verdict == 'ask':
            reason = f'rule {rule!r} requires asking'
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
        elif perms.mode == 'ask' and not is_readonly(command):
            reason = 'mode "Ask": a command that can change files or the machine'
            keys = {f'befehl|{command.strip()}'}
        else:
            return None
        grants = ', '.join(dict.fromkeys(f.grant for f in open_)) or 'a mode change or an allow rule'
        if self.ask_human(command, reason, keys, [] if escalates(command) else [('shell', command)]):
            self.approved.add(command)
            return None
        if getattr(self.approver, 'denied', False):
            # Like Hermes: the human said no. Nothing is remembered; the model is told to stop.
            return (f'Refused: the human did NOT agree ({reason}). Command received: {command!r}. '
                    'Do not repeat this command, do not rephrase it and do not try the same result via '
                    'another command. Continue without this step or name it in finish under blockers '
                    f'(permission: {grants}).')
        alternative = open_[0].alternative if open_ else 'continue without this command'
        return (f'Refused without human approval: {reason}. Command received: {command!r}. '
                f'Allowed without approval: all normal work in the repository. Alternative: {alternative}. '
                f'The human can permit it (permission: {grants}) – name it in finish under blockers instead of working around it.')

    def allowed_without_question(self, command: str) -> bool:
        """Whether ``check`` lets the command run without asking the human (kcode's own commands, e.g. the
        test count at the start: in the mode "Ask" or the plan mode without sandbox they do not run)."""
        asked, approved = [], set(self.approved)
        approver, self.approver = self.approver, lambda *_a, **_k: asked.append(1) or False
        try:
            return self.check(command) is None and not asked
        finally:
            self.approver, self.approved = approver, approved  # a check only: nothing approved by it

    def ask_human(self, text: str, reason: str, keys: set, subjects: list, detail: str = '') -> bool:
        """One question to the human (terminal or TUI dialog). Answers: once, always in this session
        (``keys``), always in this project (stored allow rules for ``subjects``: (kind, subject) pairs), no.
        ``detail``: all arguments of a tool."""
        if isinstance(self.approver, TTYApprover):
            allowed = self.approver(text, reason, keys, persist=bool(subjects), detail=detail)
            if allowed and getattr(self.approver, 'project', False):
                self.approver.project = False
                for kind, subject in subjects:
                    self.permissions.remember(kind, subject)
            return allowed
        return self.approver(text, f'{reason}\n{detail}' if detail else reason)

    def plan_ok(self, command: str) -> bool:
        """Plan mode: with the sandbox the repository is mounted read-only (a fact), else only known
        read-only commands run."""
        return self.use_bwrap or is_readonly(command)

    def _foreground(self, command: str) -> bool:
        """sudo (approved/granted) needs the user's terminal and no sandbox (no_new_privs)."""
        return command in self.approved and escalates(command)

    def run(self, command: str, timeout_s: Optional[float] = None, separate: bool = False,
            handover: bool = False) -> ShellResult:
        """Run to the end of the command itself – without a time limit unless ``timeout_s`` (the
        call) or the config sets one. A child it left running (``server &``, a daemon holding the
        output pipe) is ended with the command's process group right after the command exits, and
        the output says so. Ctrl-C ends this command; whether the task goes on: ``interrupt_ends_task``.

        ``handover`` (the model's shell/run_tests without its own timeout_s): still running after
        ``background_after`` seconds, the command is not ended but returned with ``background`` set – the caller
        turns it into a background process, so a hanging command never blocks the model."""
        timeout = timeout_s if timeout_s and timeout_s > 0 else self.timeout_s
        # a time limit (the call's or the human's shell_timeout_s) means waiting was chosen: no handover then
        after = self.background_after if handover and not timeout and not separate else 0
        guard = git_guard(self.ws.repo)
        guard.check()  # a write delayed by a background process
        err_file = tempfile.NamedTemporaryFile(prefix='kcode-stderr-', delete=False) if separate else None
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
        self.interrupted |= result.interrupted
        if err_file is not None:
            result.stderr = err_text
        if command in self.approved:
            guard.accept()
        else:
            result.output += guard.check()
        if result.sandboxed and 'Read-only file system' in result.output:
            result.output += (
                '\n[Note] Plan mode: the project is read-only; commands can write to /tmp and the tool caches.' if self.readonly_repo()
                else '\n[Note] Commands can write to the repository, /tmp and the tool caches; every other place is '
                     'read-only. If the task needs another place, ask the human for permission (outside:/path).')
        return result

    def _sink(self) -> Optional[Path]:
        if self.log_dir is None:
            return None
        try:
            self.log_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            return None
        while True:  # after kcode resume the run directory already has logs: never append to one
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
        return (f'\n[time limit {timeout:.0f}s reached: the time limit ended the command together with its child processes, '
                'not the command itself. Without timeout_s or with a larger one it runs to its end; servers/watchers: proc_start.]')

    # The TUI owns the terminal (raw mode): a foreground command must not read it (sudo would split the
    # password keystrokes between itself and the TUI input). Set by the TUI; kcode run/chat keep the terminal.
    detach_terminal = False

    # Ctrl-C during a command: in kcode run/chat it ends the task with the command (the agent looks at ``interrupted``),
    # in the TUI only the command.
    interrupt_ends_task = True
    interrupted = False

    def _interrupted_note(self) -> str:
        if self.interrupt_ends_task:
            return '\n[Aborted by the human with Ctrl-C, and the task with it.]'
        return ('\n[Aborted by the human with Ctrl-C – only this command, the task continues. Do not repeat the command '
                'unchanged; go smaller/different or name it in finish under blockers.]')

    def _run_foreground(self, command: str, timeout: Optional[float], err_file=None) -> ShellResult:
        """Without sandbox and in kcode's own session: sudo asks for the password on the user's terminal
        itself (kcode never sees it). Without a terminal sudo fails at once instead of hanging."""
        sink = self._sink()
        proc = subprocess.Popen(['bash', '-c', command], cwd=self.ws.repo, stdout=subprocess.PIPE,
                                stderr=err_file or subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                env=child_env(PYTHONDONTWRITEBYTECODE='1', PATH=os.environ.get('PATH', os.defpath)),
                                start_new_session=self.detach_terminal)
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
            output += ('\n[Note] sudo needs a password; in the TUI sudo cannot ask (the terminal belongs to the '
                       'interface). Name the step in finish under blockers; the human runs it or uses '
                       'kcode --cli / kcode run in the terminal, where sudo asks itself.')
        elif re.search(r'a terminal is required|a password is required|no tty present', output):
            output += ('\n[Note] sudo needs a password, but kcode runs without a terminal. Start kcode in a terminal '
                       '(then sudo asks there itself) or run "sudo -v" in the same terminal beforehand.')
        if interrupted:
            return ShellResult(command, 130, output + self._interrupted_note(), interrupted=True, log=str(sink or ''))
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
                # Own session: Ctrl-C does not reach the command; kcode ends exactly its group.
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
        if self.use_bwrap:
            group_left = False  # that was bwrap itself on its way out; the wrapper says what the command left
        if _LEFTOVER in output:
            output = output.replace(_LEFTOVER + '\n', '').replace(_LEFTOVER, '')
            group_left = True
        log = str(sink or '')
        if interrupted:
            return ShellResult(command, 130, output + self._interrupted_note(), interrupted=True,
                               sandboxed=self.use_bwrap, log=log)
        if timed_out:
            return ShellResult(command, 124, output + self._limit_note(timeout),
                               timed_out=True, sandboxed=self.use_bwrap, log=log)
        if group_left:
            output += ('\n[Background processes of this command were stopped after it ended (process group). '
                       'For servers/watchers use proc_start.]')
        if pipe_held:
            output += ('\n[A detached process (own session, e.g. setsid/daemon) keeps running and holds the '
                       'output open; it does not belong to this command and is not stopped. For servers use proc_start.]')
        return ShellResult(command, proc.returncode, output, sandboxed=self.use_bwrap, log=log)
