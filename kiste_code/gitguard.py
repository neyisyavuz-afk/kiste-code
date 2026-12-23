"""A project's Git data: where it is, and what a command must not leave behind in it.

Git runs programs that its configuration names (filters, pagers, hooks, ``core.fsmonitor`` …). Such an entry
written from inside the sandbox would run outside it: with kcode's own git calls or the human's next git
command. So Git data that belongs to the checkout stays writable for ordinary work (index, refs, objects,
branches), its hooks are mounted read-only (``Shell._protect_git``), and ``GitGuard`` takes back exactly the
entries that run programs and the pointers that would make git read another directory.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Callable, NamedTuple, Optional

# Config keys that make git run a program.
_EXEC_KEYS = re.compile(
    r'core\.(fsmonitor|hookspath|pager|editor|sshcommand|askpass|gitproxy|worktree|alternaterefscommand)|'
    r'sequence\.editor|diff\.external|diff\..+\.(textconv|command)|merge\..+\.driver|'
    r'filter\..+\.(clean|smudge|process)|credential\.(.+\.)?helper|include\.path|includeif\..+\.path|'
    r'gpg\.(.+\.)?program|gpg\.ssh\.defaultkeycommand|uploadpack\.packobjectshook|gc\.recentobjectshook|pager\..+|'
    r'interactive\.difffilter|(mergetool|difftool|guitool|browser|man)\..+\.(cmd|path)|hook\..+\.command|'
    r'remote\..+\.(uploadpack|receivepack|vcs)|protocol\.(ext\.)?allow|trailer\..+\.(command|cmd)|tar\..+\.command|'
    r'sendemail\.(.+\.)?(smtpserver|sendmailcmd|tocmd|cccmd|headercmd)|imap\.tunnel|'
    r'lfs\.customtransfer\..+\.path|lfs\.extension\..+\.(clean|smudge)', re.I | re.S)
_EXEC_VALUES = re.compile(r'(alias\..+|submodule\..+\.update)', re.I | re.S)  # a program when the value starts with "!"


# kcode's own git calls only read and write this machine: no fetch of objects a partial clone left out (the second
# line is the same for git before 2.45). A git command of the model or the human fetches them as usual.
OFFLINE = {'GIT_NO_LAZY_FETCH': '1', 'GIT_ALLOW_PROTOCOL': ''}


def own_git(args, cwd, env: Optional[dict] = None, wrap: Optional[Callable[[list], list]] = None,
            data: Optional[bytes] = None, text: bool = False) -> subprocess.CompletedProcess:
    """The one place where kcode itself calls git. ``wrap``: the sandbox the call runs in."""
    argv = ['git', '-c', 'core.quotepath=off', '-c', 'core.fsmonitor=false', '-c', 'core.hooksPath=/dev/null', *args]
    stdin = {'stdin': subprocess.DEVNULL} if data is None else {'input': data}
    decoded = {'text': True, 'errors': 'replace'} if text else {}
    return subprocess.run(wrap(argv) if wrap else argv, cwd=cwd, capture_output=True, **stdin, **decoded,
                          env={**(os.environ if env is None else env), **OFFLINE})


class GitDirs(NamedTuple):
    gitdir: Path  # HEAD, index
    common: Path  # config, objects, refs, hooks (the gitdir itself unless this is a linked worktree)
    own: bool     # belongs to this checkout: inside the project, or a worktree/submodule that names it back


def _inside(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def git_dirs(repo: Path) -> Optional[GitDirs]:
    """The Git directories of a checkout, None without any. ``.git`` may be a file (linked worktree, submodule)
    that names a directory anywhere, so a directory outside the project counts as this checkout's own only when
    its Git data says so too."""
    dot = repo / '.git'
    try:
        if dot.is_dir():
            gitdir = dot.resolve()
        else:
            text = dot.read_text(encoding='utf-8', errors='replace')
            gitdir = (repo / text.partition('gitdir:')[2].strip()).resolve()
            if not text.startswith('gitdir:') or gitdir == repo or not gitdir.is_dir():
                return None
        common = gitdir
        if (gitdir / 'commondir').is_file():
            common = (gitdir / (gitdir / 'commondir').read_text(encoding='utf-8', errors='replace').strip()).resolve()
        if _inside(gitdir, repo) and _inside(common, repo):
            own = True
        elif common != gitdir:  # linked worktree: <common>/worktrees/<name>/gitdir names this .git
            back = gitdir / (gitdir / 'gitdir').read_text(encoding='utf-8', errors='replace').strip()
            own = gitdir.parent == common / 'worktrees' and Path(os.path.realpath(back)) == dot
        else:  # submodule: core.worktree of its Git directory names this folder
            back = _config(gitdir / 'config', '--get', 'core.worktree').decode('utf-8', 'replace').rstrip('\n')
            own = bool(back) and Path(os.path.realpath(gitdir / back)) == repo
        return GitDirs(gitdir, common, own)
    except (OSError, ValueError):
        return None


def module_dirs(common: Path) -> list[Path]:
    """Git directories of the submodules (``.git/modules/<name>``, names may contain slashes, nested ones too)."""
    found, stack = [], [common / 'modules']
    while stack:
        folder = stack.pop()
        try:
            entries = [Path(e.path) for e in os.scandir(folder) if e.is_dir(follow_symlinks=False)]
        except OSError:
            continue
        if (folder / 'config').is_file() and folder != common / 'modules':
            found.append(folder)
            stack.append(folder / 'modules')
        else:
            stack += entries
    return found


def _config(path: Path, *args: str) -> bytes:
    return own_git(['config', '--file', str(path), *args], '/').stdout


def _state(path: Path) -> tuple[str, bytes]:
    """What is at a path: a link (its target), a file (its content), a directory or nothing."""
    try:
        if path.is_symlink():
            return 'link', os.fsencode(os.readlink(path))
        if path.is_file():
            return 'file', path.read_bytes()
        return ('dir', b'') if path.is_dir() else ('', b'')
    except OSError:
        return '', b''


def _restore(path: Path, state: tuple[str, bytes]) -> None:
    kind, data = state
    if path.is_dir() and not path.is_symlink():  # a directory where a link was: set aside, nothing deleted
        path.rename(tempfile.mkdtemp(prefix=f'{path.name}-removed-', dir=path.parent))
    elif kind != 'file' and os.path.lexists(path):
        path.unlink()
    if kind == 'link':
        os.symlink(os.fsdecode(data), path)
    elif kind == 'file':
        mode = path.stat().st_mode & 0o777 if path.is_file() else 0o644
        fd, tmp = tempfile.mkstemp(prefix='.kcode-', dir=path.parent)
        with os.fdopen(fd, 'wb') as fh:
            fh.write(data)
        os.chmod(tmp, mode)
        os.replace(tmp, path)


class GitGuard:
    """Takes back what a command wrote into the Git data that would make git execute programs: new exec-type entries
    of the checkout's config files (its submodules' and worktrees' too), a ``commondir`` or hooks link that leads
    elsewhere, a ``.git`` that names a folder commands can write to. The baseline is the state at the start: the
    human's own setup is never touched, a command they approved may change it, and a checkout they moved, repaired or
    replaced meanwhile (its Git data is outside the reach of commands) becomes the new baseline. Checked after every
    shell command, before each of kcode's own git calls and at the end of the run, so also a write delayed by a
    background process is caught before git runs."""

    def __init__(self, repo: Path):
        self.repo = Path(repo)
        self.writable: Callable[[], list[Path]] = lambda: [self.repo, Path('/tmp')]  # where commands can write; set by the shell
        self.notes: list[str] = []
        self.lock = threading.RLock()
        self._parsed: dict[Path, tuple] = {}  # config file -> (its stat values, its entries)
        self._modules: list[Path] = []  # config files of the submodules
        self.accept()

    def _files(self) -> list[Path]:
        dirs = git_dirs(self.repo)
        if dirs is None:
            return []
        files = [dirs.common / 'config', dirs.common / 'config.worktree', dirs.gitdir / 'config.worktree']
        if dirs.own:
            self._modules = [m / 'config' for root in {dirs.common, dirs.gitdir} for m in module_dirs(root)]
            files += self._modules + sorted(dirs.common.glob('worktrees/*/config.worktree'))
        return list(dict.fromkeys(files))

    def _entries(self, path: Path) -> list[tuple[str, str]]:
        """(key, value) of the entries that run programs, read by git itself: its quoting rules decide."""
        try:
            st = path.stat()
        except OSError:
            return []
        stamp = (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
        if self._parsed.get(path, ((),))[0] != stamp:
            found = []
            for item in os.fsdecode(_config(path, '--list', '-z')).split('\0')[:-1]:
                name, _, value = item.partition('\n')
                if name == 'core.worktree' and path in self._modules:
                    continue  # git's own entry of every submodule
                if _EXEC_KEYS.fullmatch(name) or (value.startswith('!') and _EXEC_VALUES.fullmatch(name)):
                    found.append((name, value))
            self._parsed[path] = (stamp, found)
        return self._parsed[path][1]

    def accept(self) -> None:
        """The state now is the human's (start of the run, a command they approved, e.g. git lfs install)."""
        with self.lock:
            self.baseline = {path: self._entries(path) for path in self._files()}
            dirs, dot = git_dirs(self.repo), self.repo / '.git'
            links = [dot / 'commondir']  # also of a repository created later (git init)
            if dirs is not None:
                links += [dirs.gitdir / 'commondir', dirs.common / 'hooks', *dirs.common.glob('worktrees/*/commondir')]
            self.dot = _state(dot)
            self.links = {path: _state(path) for path in links}

    def _shown(self, path: Path) -> str:
        return str(path.relative_to(self.repo)) if self.repo in path.parents else str(path)

    def _put_back(self, path: Path, was: tuple[str, bytes]) -> str:
        try:
            _restore(path, was if was[0] != 'dir' else ('', b''))
        except OSError:
            return ''  # its folder is gone (a removed worktree)
        return f'{self._shown(path)} ' + ('restored' if was[0] in ('file', 'link') else 'removed')

    def _check_dot(self) -> str:
        """``.git`` as a file or link decides which directory git reads."""
        now = _state(self.repo / '.git')
        if now == self.dot or now[0] in ('', 'dir'):
            return ''  # unchanged, or an ordinary repository (git init)
        dirs = git_dirs(self.repo)
        if dirs is None:
            return ''
        if any(_inside(path, root) for path in dirs[:2] for root in self.writable()):
            return self._put_back(self.repo / '.git', self.dot)
        self.accept()  # Git data no command could have written: the human moved, repaired or replaced the checkout
        return ''

    def _check_links(self) -> list[str]:
        notes = []
        for path, was in self.links.items():
            now = _state(path)
            if now != was and not (now[0] in ('', 'dir') and was[0] in ('', 'dir')):
                notes.append(self._put_back(path, was))
        return [note for note in notes if note]

    def _check_config(self, path: Path) -> list[str]:
        known = self.baseline.get(path, [])
        added = [entry for entry in self._entries(path) if entry not in known]
        if not added:
            return []
        real = path.resolve()
        try:  # on a copy that replaces the file: works despite a lock file, every other entry stays
            fd, tmp = tempfile.mkstemp(prefix='.kcode-', dir=real.parent)
            os.close(fd)
            shutil.copy(real, tmp)
            for name in dict.fromkeys(name for name, _ in added):
                _config(Path(tmp), '--unset-all', name)
                for value in [v for n, v in known if n == name]:
                    _config(Path(tmp), '--add', name, value)
            os.replace(tmp, real)
        except OSError as err:
            return [f'{self._shown(path)}: {added[0][0]} could not be removed ({err.strerror})']
        return [f'{self._shown(path)}: {name}={value[:60]} removed' for name, value in added]

    def check(self) -> str:
        with self.lock:
            notes = [note for note in [self._check_dot()] if note] + self._check_links()
            for path in self._files():
                notes += self._check_config(path)
            if not notes:
                return ''
            text = ('\n[kcode protection] ' + '; '.join(notes) + ' – such entries would run programs outside the sandbox. '
                    'If that is wanted, the human sets it up themselves (or approves the command).')
            self.notes.append(text)
            return text


_GUARDS: dict[Path, GitGuard] = {}


def git_guard(repo: Path) -> GitGuard:
    """The one guard per repository (shared by the shell, kcode's git calls and the end of the run)."""
    repo = Path(repo).resolve()
    if repo not in _GUARDS:
        _GUARDS[repo] = GitGuard(repo)
    return _GUARDS[repo]
