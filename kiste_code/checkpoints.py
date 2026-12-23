"""Undo for the chat mode: snapshots of the working tree in a shadow Git store.

Idea from Hermes-Agent ``tools/checkpoint_manager.py`` (MIT): a separate Git directory outside
the project (``GIT_DIR`` + ``GIT_WORK_TREE`` + ``GIT_INDEX_FILE``), so neither the project's
history, index, refs nor stash are touched (no ``git stash``). One snapshot before each chat
instruction; ``/undo`` restores exactly the files that differ from it (changed files get their
old content back, files created since are removed). Files ignored by ``.gitignore`` are not part
of a snapshot.
"""
from __future__ import annotations

import hashlib
import os
import re
import shlex
import stat
import subprocess
import tempfile
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path
from typing import Callable, Iterable, Optional

from .gitguard import own_git


# Never part of a folder's shadow copy without Git (environments, caches, dependencies).
SHADOW_EXCLUDE = ('.venv', 'venv', 'node_modules', '__pycache__', '.mypy_cache', '.pytest_cache', '.ruff_cache',
                  '.tox', '.nox', '.eggs', 'build', 'dist', 'target', '.next', '.nuxt', '.turbo', '.parcel-cache',
                  '.gradle', 'htmlcov', '.git')
# A folder without Git has no .gitignore habit: environments and caches are never project files.
NO_GIT_EXCLUDE = ''.join(f'{d}/\n' for d in SHADOW_EXCLUDE)

# Files kcode may not read (a database directory of another user) stay out of a snapshot; the rest of it counts.
ADD_ALL = ('add', '-A', '--ignore-errors', '--', '.')
OUTSIDE_TREE = '.kcode-outside'  # where a stored state keeps files outside the folder, by their full path


class Checkpoints:
    def __init__(self, repo: Path, root: Path):
        self.repo = Path(repo).resolve()
        key = hashlib.sha1(str(self.repo).encode()).hexdigest()[:16]
        self.git_dir = Path(root) / key
        self.stack: list[tuple[str, str]] = []  # (commit, label)

    def _git(self, *args: str, check: bool = True, data: Optional[bytes] = None) -> subprocess.CompletedProcess:
        env = dict(os.environ, GIT_DIR=str(self.git_dir), GIT_WORK_TREE=str(self.repo),
                   GIT_INDEX_FILE=str(self.git_dir / 'kcode-index'), GIT_AUTHOR_NAME='kcode', GIT_AUTHOR_EMAIL='kcode@localhost',
                   GIT_COMMITTER_NAME='kcode', GIT_COMMITTER_EMAIL='kcode@localhost')
        proc = own_git(args, self.repo, env, data=data, text=data is None)  # with data: binary in/out (blobs)
        if check and proc.returncode:
            error = proc.stderr if data is None else proc.stderr.decode('utf-8', 'replace')
            raise RuntimeError(f'checkpoint git {args[0]}: {error.strip()[:300]}')
        return proc

    # ---- journal of the run's own writes ---------------------------------------------------
    def put_blob(self, content: Optional[bytes]) -> Optional[str]:
        """Content into the shadow store; None stands for "file absent"."""
        if content is None:
            return None
        self._ensure()
        return self._git('hash-object', '-w', '--no-filters', '--stdin', data=content).stdout.decode().strip()

    def get_blob(self, sha: Optional[str]) -> Optional[bytes]:
        if sha is None:
            return None
        return self._git('cat-file', 'blob', sha, data=b'').stdout

    def _read(self, path: str) -> Optional[bytes]:
        full = self.repo / path  # an absolute path (a write the human allowed outside) stays absolute
        try:
            return full.read_bytes() if full.is_file() or full.is_symlink() else None
        except OSError:
            return None

    def _mode(self, path: str) -> Optional[int]:
        try:
            return stat.S_IMODE((self.repo / path).lstat().st_mode)
        except OSError:
            return None

    def _write(self, path: str, content: Optional[bytes], mode: Optional[int] = None) -> None:
        """One file back to ``content`` (None = absent) with ``mode`` (None = keep the file's own), atomically:
        a temporary file next to it replaces the file, so a failure leaves either the old or the new content."""
        full = self.repo / path
        if not os.path.isabs(path) and not full.parent.resolve().is_relative_to(self.repo.resolve()):
            raise RuntimeError(f'{path}: its folder is now a link out of the project')
        if content is None:
            if full.is_file() or full.is_symlink():
                full.unlink()
            parent = full.parent
            while self.repo in parent.parents and parent.is_dir() and not any(parent.iterdir()):
                parent.rmdir()  # only empty folders inside the project, never above it
                parent = parent.parent
            return
        full.parent.mkdir(parents=True, exist_ok=True)
        if mode is None:
            mode = self._mode(path)
        fd, tmp = tempfile.mkstemp(prefix='.kcode-undo-', dir=full.parent)
        try:
            with os.fdopen(fd, 'wb') as stream:
                stream.write(content)
                stream.flush()
                if mode is not None:
                    os.fchmod(stream.fileno(), mode)
            if full.is_dir() and not full.is_symlink():  # an empty one in its place; any other is an error and stays
                full.rmdir()
            os.replace(tmp, full)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    @staticmethod
    def _revert_hunks(path: str, before: bytes, after: bytes, current: bytes,
                      decide: Optional[Callable[[str, str], bool]]) -> tuple[bytes, list[str]]:
        """``current`` with the run's change before -> after taken back hunk by hunk (three-way).

        A run hunk whose lines are still unchanged in ``current`` is replaced by its old lines; a
        human edit next to it stays. Only a hunk the human changed itself (its lines no longer
        found as the run left them) is an overlap: ``decide(path, text)`` True sets that stretch
        back to the state before the run, else (default) the human's version stays and is named."""
        b, a, c = before.splitlines(keepends=True), after.splitlines(keepends=True), current.splitlines(keepends=True)
        ops = SequenceMatcher(None, b, a, autojunk=False).get_opcodes()
        a_to_b: dict[int, int] = {}
        for tag, i1, i2, j1, j2 in ops:
            if tag == 'equal':
                a_to_b.update((j1 + k, i1 + k) for k in range(j2 - j1))
        to_c: dict[int, int] = {}
        for blk in SequenceMatcher(None, a, c, autojunk=False).get_matching_blocks():
            to_c.update((blk.a + k, blk.b + k) for k in range(blk.size))

        def stable(j: int) -> bool:  # an anchor: untouched by the run and still there for the human
            return j < 0 or j >= len(a) or (j in to_c and j in a_to_b)

        hunks = [op for op in ops if op[0] != 'equal']
        edits: list[tuple[int, int, list[bytes]]] = []
        kept: list[str] = []
        k = 0
        while k < len(hunks):
            _, i1, i2, j1, j2 = hunks[k]
            region = None
            if j2 > j1:
                idx = [to_c.get(j) for j in range(j1, j2)]
                if None not in idx and idx == list(range(idx[0], idx[0] + len(idx))):
                    region = (idx[0], idx[-1] + 1)
            else:  # the run deleted lines: put them back next to an unchanged neighbour
                left = to_c.get(j1 - 1) if j1 > 0 else -1
                right = to_c.get(j1) if j1 < len(a) else len(c)
                if left is not None:
                    region = (left + 1, left + 1)
                elif right is not None:
                    region = (right, right)
            if region is not None:
                edits.append((region[0], region[1], b[i1:i2]))
                k += 1
                continue
            # Overlap: widen to the nearest anchors on both sides (absorbing run hunks in between).
            ja, jb = j1, j2
            while not stable(ja - 1):
                ja -= 1
            while not stable(jb):
                jb += 1
            k += 1
            while k < len(hunks) and hunks[k][3] < jb:
                jb = max(jb, hunks[k][4])
                while not stable(jb):
                    jb += 1
                k += 1
            ia = a_to_b[ja - 1] + 1 if ja > 0 else 0
            ib = a_to_b[jb] if jb < len(a) else len(b)
            cs = to_c[ja - 1] + 1 if ja > 0 else 0
            ce = to_c[jb] if jb < len(a) else len(c)
            edits = [e for e in edits if e[0] < cs]  # run hunks inside the widened stretch are part of it
            where = f'{path} lines {cs + 1}–{max(ce, cs + 1)}'
            text = (f'{where}\n--- now (run and later change overlap):\n'
                    + b''.join(c[cs:ce]).decode('utf-8', 'replace')
                    + '--- before the task:\n' + b''.join(b[ia:ib]).decode('utf-8', 'replace'))
            if decide is not None and decide(path, text):
                edits.append((cs, ce, b[ia:ib]))
            else:
                kept.append(where)
        for start, end, lines in sorted(edits, key=lambda e: (e[0], e[1]), reverse=True):
            c[start:end] = lines
        return b''.join(c), kept

    def overlaps(self, journal: list) -> list[str]:
        """The stretches where a later change overlaps the run's (dry run of ``revert``, nothing written)."""
        return self.revert(self.can_store(journal)[0], None, dry=True)[1]

    def revert(self, journal: list, decide: Optional[Callable[[str, str], bool]] = None,
               dry: bool = False) -> tuple[list[str], list[str]]:
        """Reverse the journaled writes (newest first), hunk by hunk, file mode included. Returns (what was done, the
        overlapping stretches kept in the later version); files that could not be written are in ``self.failed``.
        Human changes to the same files stay; files the run never wrote stay. ``decide`` is asked per overlap only
        (None = keep). ``dry`` works on a copy in memory: the working tree stays untouched.

        A journal entry is ``[path, before blob, after blob]`` (0.4.3) or ``[…, before mode, after mode]``."""
        overlay: dict[str, Optional[bytes]] = {}
        self.failed: list[str] = []

        def read(path: str) -> Optional[bytes]:
            return overlay[path] if path in overlay else self._read(path)

        def write(path: str, content: Optional[bytes], mode: Optional[int] = None) -> None:
            if dry:
                overlay[path] = content
            else:
                self._write(path, content, mode)

        first_before: dict[str, Optional[bytes]] = {}
        kept: dict[str, list[str]] = {}
        touched: list[str] = []
        declined: set[str] = set()  # the human kept a later version here: older entries do not ask again
        whole_kept: set[str] = set()
        broken: set[str] = set()
        for entry in reversed(journal):
            path, before_sha, after_sha = entry[0], entry[1], entry[2]
            before_mode = entry[3] if len(entry) > 3 else None
            after_mode = entry[4] if len(entry) > 4 else None
            if path not in touched:
                touched.append(path)
            if path in whole_kept or path in broken:
                continue
            try:
                before, after = self.get_blob(before_sha), self.get_blob(after_sha)
                first_before[path] = before
                ask = None if decide is None or path in declined else decide
                current = read(path)
                if current == after:
                    if before == after:  # a change of the mode only
                        if not dry and before_mode is not None and self._mode(path) == after_mode:
                            os.chmod(self.repo / path, before_mode)
                        continue
                    write(path, before, before_mode)
                elif current == before:
                    continue
                elif current is None or after is None:  # deleted later / recreated after the run deleted it
                    text = (f'{path}: deleted after the task' if current is None else
                            f'{path}: deleted by the task, then created again ({len(current)} bytes, lost in the '
                            'process):\n' + current.decode('utf-8', 'replace'))
                    if ask is not None and ask(path, text):
                        write(path, before, before_mode)
                    else:
                        whole_kept.add(path)
                        kept.setdefault(path, []).append(f'{path} (whole file)')
                else:
                    merged, overlaps = self._revert_hunks(path, before or b'', after, current, ask)
                    fresh = [w for w in overlaps if w not in kept.get(path, [])]
                    kept.setdefault(path, []).extend(fresh)
                    if overlaps:
                        declined.add(path)
                    if before is None and not merged.strip():
                        write(path, None)
                    else:
                        write(path, merged)
            except (OSError, RuntimeError, subprocess.SubprocessError) as err:
                broken.add(path)  # the file stays as it is; older entries of it are not applied on top
                self.failed.append(f'{path} ({str(err)[:200]})')
        done = []
        for path in reversed(touched):
            if path in broken:
                continue
            now, want = read(path), first_before.get(path)
            if kept.get(path):
                done.append(f'partly reverted {path} (kept the overlapping stretch: '
                            + ', '.join(kept[path]) + ')')
            elif now == want:
                done.append(f'removed {path}' if want is None else f'restored {path}')
            else:
                done.append(f'reverted {path} (later changes by others kept)')
        return done, [w for path in touched for w in kept.get(path, [])]

    def _ensure(self) -> None:
        if not (self.git_dir / 'HEAD').exists():
            self.git_dir.mkdir(parents=True, exist_ok=True)
            own_git(['init', '-q', '--bare', str(self.git_dir)], '/').check_returncode()
            # The project's own ignore rules apply; also never snapshot its .git.
            (self.git_dir / 'info').mkdir(exist_ok=True)
            exclude = self.repo / '.git' / 'info' / 'exclude'
            text = exclude.read_text() if exclude.is_file() else ''
            if not (self.repo / '.git').exists():
                text += NO_GIT_EXCLUDE
            (self.git_dir / 'info' / 'exclude').write_text(text)
            # Files are stored byte for byte: no line-end conversion or filter of a configuration or a .gitattributes. Not
            # in a store of an older version: what it holds went through them and must come back through them.
            (self.git_dir / 'info' / 'attributes').write_text('* -text !filter !ident !working-tree-encoding\n')

    def _ignored_from_above(self) -> None:
        """A session in a subfolder of a repository, or a linked worktree: ignore rules that lie outside the folder hold
        too. The shadow store does not see them, so it is told what they ignore."""
        if (self.repo / '.git').is_dir():
            return
        found = own_git(['ls-files', '-z', '--others', '--ignored', '--exclude-standard', '--directory'], self.repo, text=True)
        if found.returncode == 0:
            text = '' if (self.repo / '.git').exists() else NO_GIT_EXCLUDE
            text += ''.join('/' + re.sub(r'([\\*?\[ ])', r'\\\1', path) + '\n' for path in found.stdout.split('\0') if path)
            (self.git_dir / 'info' / 'exclude').write_text(text)

    # ---- the working Git of a folder without its own --------------------------------------------
    def work_env(self) -> dict:
        """Git environment that makes the shadow store the folder's Git for diff, status and the final
        check (own index, own HEAD; the checkpoint snapshots keep their index)."""
        self._ensure()
        return {'GIT_DIR': str(self.git_dir), 'GIT_WORK_TREE': str(self.repo),
                'GIT_INDEX_FILE': str(self.git_dir / 'work-index'), 'GIT_CONFIG_NOSYSTEM': '1',
                'GIT_AUTHOR_NAME': 'kcode', 'GIT_AUTHOR_EMAIL': 'kcode@localhost',
                'GIT_COMMITTER_NAME': 'kcode', 'GIT_COMMITTER_EMAIL': 'kcode@localhost'}

    def work_reset(self, commit: str) -> bool:
        """A resumed session: its stored base commit is the folder's HEAD and index again (False when the
        shadow store no longer has it)."""
        env = dict(os.environ, **self.work_env())
        for args in (['cat-file', '-e', f'{commit}^{{commit}}'], ['update-ref', 'HEAD', commit], ['read-tree', commit]):
            if own_git(args, self.repo, env).returncode:
                return False
        return True

    def work_base(self, label: str) -> str:
        """The folder as it is now becomes the base (HEAD) of the next task: index = HEAD = this state."""
        env = dict(os.environ, **self.work_env())

        def run(*args: str) -> str:
            proc = own_git(args, self.repo, env, text=True)
            if proc.returncode:
                raise RuntimeError(f'shadow copy git {args[0]}: {proc.stderr.strip()[:300]}')
            return proc.stdout.strip()
        own_git([*ADD_ALL, *self._nested(run('ls-files', '-s', '-z'))], self.repo, env)
        tree = run('write-tree')
        head = own_git(['rev-parse', '-q', '--verify', 'HEAD'], self.repo, env, text=True).stdout.strip()
        if head and run('rev-parse', f'{head}^{{tree}}') == tree:
            return head
        commit = run('commit-tree', tree, *(['-p', head] if head else []), '-m', label)
        run('update-ref', 'HEAD', commit)
        return commit

    @staticmethod
    def _nested(index: str) -> list[str]:
        """Pathspecs that leave out the repositories nested in the folder (``index``: ls-files -s -z): git would run
        their status, with the programs their configuration names; undo never covers them."""
        nested = [entry.partition('\t')[2] for entry in index.split('\0') if entry.startswith('160000 ')]
        return [f':(exclude,top,literal){path}' for path in nested]

    def _now(self, path: str) -> Optional[tuple[str, bytes]]:
        """(git's mode, content) of a file as it is now, None without one. OSError: its state cannot be stored so that it
        could be brought back."""
        full = self.repo / path
        if full.parent.resolve() != full.parent:
            raise OSError('its folder is a link now')
        try:
            mode = full.lstat().st_mode
        except (FileNotFoundError, NotADirectoryError):
            return None
        if stat.S_ISLNK(mode):
            return '120000', os.fsencode(os.readlink(full))
        if stat.S_ISDIR(mode) and not (full / '.git').exists():  # what is in it are files of their own
            return None
        if not stat.S_ISREG(mode) or '.git' in Path(path).parts:
            raise OSError('no file that can be stored')
        return '100755' if mode & 0o100 else '100644', full.read_bytes()

    def can_store(self, journal: list) -> tuple[list, dict[str, str]]:
        """(the entries undo may take back, {path: reason} of the files whose present state cannot be stored: undo leaves
        them alone)."""
        skipped = {}
        for path in {entry[0] for entry in journal}:
            try:
                self._now(path)
            except OSError as err:
                skipped[path] = err.strerror or str(err)
        return [entry for entry in journal if entry[0] not in skipped], dict(sorted(skipped.items()))

    @staticmethod
    def _name(path: str) -> str:
        return OUTSIDE_TREE + path if os.path.isabs(path) else path

    def _tree(self, also: Iterable[str] = ()) -> str:
        """The folder as it is now as a tree of the shadow store. ``also``: files it holds byte for byte, wherever they lie
        (ignored, in a nested repository, outside the folder; this one tree only), but none that ``can_store`` skips."""
        self._ensure()
        self._ignored_from_above()
        self._git(*ADD_ALL, *self._nested(self._git('ls-files', '-s', '-z').stdout), check=False)
        usual = self._git('write-tree').stdout.strip()
        if not (also := set(also)):
            return usual
        rows = (row.partition('\t') for row in self._git('ls-tree', '-r', '-z', usual).stdout.split('\0') if row)
        held = {path: (info.split()[0], info.split()[2]) for info, _, path in rows}
        more, exact = [], (self.git_dir / 'info' / 'attributes').exists()
        for path in also:
            try:
                now = self._now(path)
            except OSError:
                continue
            if now:
                mode, content = now
                name, sha = self._name(path), hashlib.sha1(b'blob %d\0' % len(content) + content).hexdigest()
                if not exact and mode != '120000' and name == path:  # through the filters of the project like all it holds
                    sha = self._git('hash-object', '-w', '--stdin', f'--path={name}', data=content).stdout.decode().strip()
                elif held.get(name) != (mode, sha):
                    sha = self.put_blob(content)
                if held.get(name) != (mode, sha):
                    more.append(f'{mode} {sha} 0\t{name}\0')
        if not more:
            return usual
        try:
            self._git('update-index', '-z', '--index-info', data=os.fsencode(''.join(more)))
            return self._git('write-tree').stdout.strip()
        finally:
            self._git('read-tree', usual)

    def snapshot(self, label: str, also: Iterable[str] = ()) -> str:
        parent = ['-p', self.stack[-1][0]] if self.stack else []
        commit = self._git('commit-tree', self._tree(also), *parent, '-m', label).stdout.strip()
        self.stack.append((commit, label))
        return commit

    def changes_since(self, commit: str, also: Iterable[str] = ()) -> list[tuple[str, str]]:
        out = self._git('diff', '--name-status', '--no-renames', '-z', commit, self._tree(also)).stdout.split('\0')
        return list(zip(out[::2], out[1::2]))

    def restore(self, commit: str) -> list[str]:
        """Working tree back to ``commit`` for every file that differs; returns what was done."""
        done = []
        for status, path in self.changes_since(commit):
            full = self.repo / path
            if status == 'A':  # created after the snapshot
                if full.is_file() or full.is_symlink():
                    full.unlink()
                    done.append(f'removed {path}')
                    parent = full.parent
                    while parent != self.repo and parent.is_dir() and not any(parent.iterdir()):
                        parent.rmdir()
                        parent = parent.parent
            else:
                self._git('checkout', commit, '--', path)
                done.append(f'restored {path}')
        self._git('read-tree', commit)
        return done

    def way_back(self, commit: str, paths: Iterable[str]) -> str:
        """The command that brings ``paths`` back to the snapshot ``commit``, to be run by the human ('' = no difference)."""
        names = {self._name(path): path for path in paths}
        changes = [(status, names[name]) for status, name in self.changes_since(commit, names.values()) if name in names]
        stored = [path for status, path in changes if status != 'A']
        folders = {str(folder) for path in stored for folder in Path(path).parents}  # git clears a file in their place away
        created = [str(self.repo / path) for status, path in changes if status == 'A' and path not in folders]
        steps = []
        for folder, source, files in ((self.repo, commit, [p for p in stored if not os.path.isabs(p)]),
                                      ('/', f'{commit}:{OUTSIDE_TREE}', [p[1:] for p in stored if os.path.isabs(p)])):
            if files:
                steps.append(['git', '-C', str(folder), f'--git-dir={self.git_dir}', '--work-tree=.', '--literal-pathspecs',
                              'restore', f'--source={source}', '--', *files])
        if created:
            steps.append(['rm', '--', *created])
        return ' && '.join(shlex.join(step) for step in steps)


def _staged(paths: list) -> str:
    return (f'\nStaged in Git since the task started, left so (the next commit would contain it): {", ".join(paths)}\n'
            f'  unstage: git restore --staged -- {shlex.join(paths)}') if paths else ''


@dataclass
class UndoOutcome:
    """What an undo of one task did – the same for ``/undo`` in a session and ``kcode undo`` of a stored run."""
    done: list = field(default_factory=list)          # files taken back (or partly)
    kept: list = field(default_factory=list)          # overlapping stretches left in the later version
    failed: list = field(default_factory=list)        # files that could not be written (the undo entry stays)
    unjournaled: list = field(default_factory=list)   # changed since the task's start, not by its journaled writes
    outside: list = field(default_factory=list)       # changed since then in the same repository, outside the folder
    gaps: list = field(default_factory=list)          # writes of the task the journal could not store
    staged: list = field(default_factory=list)        # files with changes staged in the project's Git since then, left so
    safety: str = ''                                  # the stored state before the undo
    back: str = ''                                    # the command that brings it back

    @property
    def ok(self) -> bool:
        return not self.failed

    def lines(self) -> list[str]:
        out = list(self.done)
        out += [f'ERROR, not reverted: {f}' for f in self.failed]
        if self.gaps:
            out.append('journal incomplete (not saved, kept): ' + ', '.join(self.gaps))
        if self.unjournaled:
            out.append('changed since the task started but not captured by the journal (background process, watcher or '
                       'human) – kept: ' + ', '.join(self.unjournaled))
        if self.outside:
            out.append(f'{OUTSIDE} – kept: ' + ', '.join(self.outside))
        return out

    def text(self) -> str:
        """For the human: what was done, what is still staged and the way back."""
        out = 'Taken back: ' + (', '.join(self.lines()) or 'no file changes') + _staged(self.staged)
        if self.back:
            out += f'\nThe state before this undo is stored. To get it back:\n  {self.back}'
        return out


def wrote_nothing(entry: list) -> bool:
    """An undo entry of a task that changed no files (an older entry without a journal does not say)."""
    gaps = entry[3].get('gaps') if len(entry) > 3 and isinstance(entry[3], dict) else None
    return len(entry) > 2 and entry[2] is not None and not entry[2] and not gaps


def entry_to_undo(cp: Checkpoints, stack: list, undone: list) -> Optional[list]:
    """The entry an undo takes back: of the last task that changed something (a question after it is skipped).
    ``undone``: [snapshot before the last undo, its entry]; were its files brought back since (``UndoOutcome.back``),
    that task is meant again and not the one before it."""
    if undone and not cp.way_back(undone[0], [e[0] for e in undone[1][2]]):
        stack.append(undone[1])
        undone.clear()
    while len(stack) > 1 and wrote_nothing(stack[-1]):
        stack.pop()
    return stack[-1] if stack else None


OUTSIDE = 'changed since the task started, outside this folder'


def changed_outside(index, entry: list) -> list[str]:
    """What changed since the task's start in the rest of the repository; what the journal takes back is not in it."""
    if index is None or len(entry) < 4:
        return []
    return [path for path in index.outside(entry[3]) if path not in {e[0] for e in entry[2] or []}]


def nothing_to_undo(text: str, index, entry: Optional[list]) -> str:
    """``text`` (no file of the folder was changed) with what the task did to Git and outside the folder instead."""
    if index is None or not entry or len(entry) < 4:
        return text
    rest = changed_outside(index, entry)
    return (text + (f'\n{OUTSIDE[0].upper()}{OUTSIDE[1:]} – kept: {", ".join(rest)}' if rest else '')
            + _staged(index.take_back([], entry[3])))


def undo_plan(cp: Checkpoints, entry: list, index=None) -> str:
    """What an undo of this task will do to which file, shown to the human before it (``index``: tools.StagedChanges)."""
    commit, journal = entry[0], entry[2] if len(entry) > 2 else None
    changes = cp.changes_since(commit) if commit else []
    if journal is None:  # session of an older version: whole files back to the snapshot
        lines = [f'  {"remove" if status == "A" else "restore"}: {rel}' for status, rel in changes]
        return '\n'.join(lines + ['Later changes to these files (by you or other runs) go back too.'])
    mine, skipped = cp.can_store(journal)
    names = {'partly reverted': 'take back partly', 'reverted': 'take back in', 'restored': 'restore', 'removed': 'remove'}
    lines = []
    for line in cp.revert(mine, None, dry=True)[0]:
        done = next(name for name in names if line.startswith(name + ' '))
        lines.append(f'  {names[done]}: {line[len(done) + 1:]}')
    lines += [f'  stays (cannot be stored first: {reason}): {path}' for path, reason in skipped.items()]
    journaled = {e[0] for e in journal}
    if others := [rel for _, rel in changes if rel not in journaled]:
        lines.append('  stays (not written by the task): ' + ', '.join(others))
    if rest := changed_outside(index, entry):
        lines.append(f'  stays ({OUTSIDE}): ' + ', '.join(rest))
    if during := (entry[3] if len(entry) > 3 else {}).get('commands'):
        lines.append(f'Changed while a command of the task ran: {", ".join(during)}. What you saved there in that time '
                     'counts as the task\'s and goes back too.')
    return '\n'.join(lines + ['Later changes to these files stay. The state before the undo is kept.'])


def undo_entry(cp: Checkpoints, entry: list, label: str, decide: Optional[Callable[[str, str], bool]] = None,
               index=None) -> UndoOutcome:
    """Take back one task: its journal hunk by hunk (an entry of 0.2 without journal: whole files back to the
    snapshot), and what it staged (``index``: tools.StagedChanges). Names honestly what it could not take back.
    The present state is stored first (``label``); a file for which that is not possible is not touched."""
    commit = entry[0]
    journal = entry[2] if len(entry) > 2 else None
    info = entry[3] if len(entry) > 3 and isinstance(entry[3], dict) else {}
    if journal is None:
        if not commit:
            raise RuntimeError('no shadow snapshot stored for this task')
        paths = [rel for _, rel in cp.changes_since(commit)]
        outcome = UndoOutcome(safety=cp.snapshot(label, paths))
        outcome.done = cp.restore(commit)
        outcome.back = cp.way_back(outcome.safety, paths)
        return outcome
    mine, skipped = cp.can_store(journal)
    outcome = UndoOutcome(gaps=list(info.get('gaps') or []), safety=cp.snapshot(label, [e[0] for e in mine]))
    if commit:
        journaled = {e[0] for e in journal}
        try:
            outcome.unjournaled = [rel for _, rel in cp.changes_since(commit) if rel not in journaled]
        except RuntimeError:
            pass
    outcome.done, outcome.kept = cp.revert(mine, decide)
    outcome.failed = [*cp.failed, *(f'{path} (cannot be stored first: {reason})' for path, reason in skipped.items())]
    if index is not None:
        outcome.staged, outcome.outside = index.take_back(mine, info), changed_outside(index, entry)
    try:
        outcome.back = cp.way_back(outcome.safety, [e[0] for e in mine])
    except RuntimeError:
        pass
    return outcome
