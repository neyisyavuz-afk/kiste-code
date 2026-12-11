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
import stat
import subprocess
import tempfile
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path
from typing import Callable, Optional


# Never part of a folder's shadow copy without Git (environments, caches, dependencies).
SHADOW_EXCLUDE = ('.venv', 'venv', 'node_modules', '__pycache__', '.mypy_cache', '.pytest_cache', '.ruff_cache',
                  '.tox', '.nox', '.eggs', 'build', 'dist', 'target', '.next', '.nuxt', '.turbo', '.parcel-cache',
                  '.gradle', 'htmlcov', '.git')


class Checkpoints:
    def __init__(self, repo: Path, root: Path):
        self.repo = Path(repo).resolve()
        key = hashlib.sha1(str(self.repo).encode()).hexdigest()[:16]
        self.git_dir = Path(root) / key
        self.stack: list[tuple[str, str]] = []  # (commit, label)

    def _git(self, *args: str, check: bool = True, data: Optional[bytes] = None) -> subprocess.CompletedProcess:
        env = dict(os.environ, GIT_DIR=str(self.git_dir), GIT_WORK_TREE=str(self.repo),
                   GIT_INDEX_FILE=str(self.git_dir / 'kch-index'), GIT_AUTHOR_NAME='kch', GIT_AUTHOR_EMAIL='kch@localhost',
                   GIT_COMMITTER_NAME='kch', GIT_COMMITTER_EMAIL='kch@localhost')
        argv = ['git', '-c', 'core.quotepath=off', '-c', 'core.fsmonitor=false', '-c', 'core.hooksPath=/dev/null', *args]
        if data is not None:  # binary in/out (blobs)
            proc = subprocess.run(argv, cwd=self.repo, env=env, input=data, capture_output=True)
            if check and proc.returncode:
                raise RuntimeError(f'checkpoint git {args[0]}: {proc.stderr.decode("utf-8", "replace").strip()[:300]}')
            return proc
        proc = subprocess.run(argv, cwd=self.repo, env=env, capture_output=True, text=True, errors='replace')
        if check and proc.returncode:
            raise RuntimeError(f'checkpoint git {args[0]}: {proc.stderr.strip()[:300]}')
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
        fd, tmp = tempfile.mkstemp(prefix='.kch-undo-', dir=full.parent)
        try:
            with os.fdopen(fd, 'wb') as stream:
                stream.write(content)
                stream.flush()
                if mode is not None:
                    os.fchmod(stream.fileno(), mode)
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
            where = f'{path} Zeilen {cs + 1}–{max(ce, cs + 1)}'
            text = (f'{where}\n--- jetzt (Lauf und spätere Änderung überschneiden sich):\n'
                    + b''.join(c[cs:ce]).decode('utf-8', 'replace')
                    + '--- vor dem Auftrag:\n' + b''.join(b[ia:ib]).decode('utf-8', 'replace'))
            if decide is not None and decide(path, text):
                edits.append((cs, ce, b[ia:ib]))
            else:
                kept.append(where)
        for start, end, lines in sorted(edits, key=lambda e: (e[0], e[1]), reverse=True):
            c[start:end] = lines
        return b''.join(c), kept

    def overlaps(self, journal: list) -> list[str]:
        """The stretches where a later change overlaps the run's (dry run of ``revert``, nothing written)."""
        return self.revert(journal, None, dry=True)[1]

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
                    text = (f'{path}: nach dem Auftrag gelöscht' if current is None else
                            f'{path}: vom Auftrag gelöscht, danach neu angelegt ({len(current)} Bytes, gehen dabei '
                            'verloren):\n' + current.decode('utf-8', 'replace'))
                    if ask is not None and ask(path, text):
                        write(path, before, before_mode)
                    else:
                        whole_kept.add(path)
                        kept.setdefault(path, []).append(f'{path} (ganze Datei)')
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
                done.append(f'teilweise zurückgenommen {path} (überschneidende Stelle behalten: '
                            + ', '.join(kept[path]) + ')')
            elif now == want:
                done.append(f'entfernt {path}' if want is None else f'wiederhergestellt {path}')
            else:
                done.append(f'zurückgenommen {path} (spätere Änderungen anderer behalten)')
        return done, [w for path in touched for w in kept.get(path, [])]

    def _ensure(self) -> None:
        if not (self.git_dir / 'HEAD').exists():
            self.git_dir.mkdir(parents=True, exist_ok=True)
            subprocess.run(['git', 'init', '-q', '--bare', str(self.git_dir)], capture_output=True, check=True)
            # The project's own ignore rules apply; also never snapshot its .git.
            (self.git_dir / 'info').mkdir(exist_ok=True)
            exclude = self.repo / '.git' / 'info' / 'exclude'
            text = exclude.read_text() if exclude.is_file() else ''
            if not (self.repo / '.git').exists():
                # A folder without Git has no .gitignore habit: environments and caches are never project files.
                text += ''.join(f'{d}/\n' for d in SHADOW_EXCLUDE)
            (self.git_dir / 'info' / 'exclude').write_text(text)

    # ---- the working Git of a folder without its own --------------------------------------------
    def work_env(self) -> dict:
        """Git environment that makes the shadow store the folder's Git for diff, status and the final
        check (own index, own HEAD; the checkpoint snapshots keep their index)."""
        self._ensure()
        return {'GIT_DIR': str(self.git_dir), 'GIT_WORK_TREE': str(self.repo),
                'GIT_INDEX_FILE': str(self.git_dir / 'work-index'), 'GIT_CONFIG_NOSYSTEM': '1',
                'GIT_AUTHOR_NAME': 'kch', 'GIT_AUTHOR_EMAIL': 'kch@localhost',
                'GIT_COMMITTER_NAME': 'kch', 'GIT_COMMITTER_EMAIL': 'kch@localhost'}

    def work_reset(self, commit: str) -> bool:
        """A resumed session: its stored base commit is the folder's HEAD and index again (False when the
        shadow store no longer has it)."""
        env = dict(os.environ, **self.work_env())
        argv = ['git', '-c', 'core.fsmonitor=false', '-c', 'core.hooksPath=/dev/null']
        for args in (['cat-file', '-e', f'{commit}^{{commit}}'], ['update-ref', 'HEAD', commit], ['read-tree', commit]):
            if subprocess.run([*argv, *args], cwd=self.repo, env=env, capture_output=True).returncode:
                return False
        return True

    def work_base(self, label: str) -> str:
        """The folder as it is now becomes the base (HEAD) of the next task: index = HEAD = this state."""
        env = dict(os.environ, **self.work_env())
        argv = ['git', '-c', 'core.quotepath=off', '-c', 'core.fsmonitor=false', '-c', 'core.hooksPath=/dev/null']

        def run(*args: str) -> str:
            proc = subprocess.run([*argv, *args], cwd=self.repo, env=env, capture_output=True, text=True, errors='replace')
            if proc.returncode:
                raise RuntimeError(f'Schattenkopie git {args[0]}: {proc.stderr.strip()[:300]}')
            return proc.stdout.strip()
        run('add', '-A', '.')
        tree = run('write-tree')
        head = subprocess.run([*argv, 'rev-parse', '-q', '--verify', 'HEAD'], cwd=self.repo, env=env,
                              capture_output=True, text=True).stdout.strip()
        if head and run('rev-parse', f'{head}^{{tree}}') == tree:
            return head
        commit = run('commit-tree', tree, *(['-p', head] if head else []), '-m', label)
        run('update-ref', 'HEAD', commit)
        return commit

    def snapshot(self, label: str) -> str:
        self._ensure()
        self._git('add', '-A', '.')
        tree = self._git('write-tree').stdout.strip()
        parent = ['-p', self.stack[-1][0]] if self.stack else []
        commit = self._git('commit-tree', tree, *parent, '-m', label).stdout.strip()
        self.stack.append((commit, label))
        return commit

    def changes_since(self, commit: str) -> list[tuple[str, str]]:
        self._git('add', '-A', '.')
        out = self._git('diff', '--cached', '--name-status', '--no-renames', '-z', commit).stdout.split('\0')
        pairs = []
        for i in range(0, len(out) - 1, 2):
            pairs.append((out[i], out[i + 1]))
        return pairs

    def restore(self, commit: str) -> list[str]:
        """Working tree back to ``commit`` for every file that differs; returns what was done."""
        done = []
        for status, path in self.changes_since(commit):
            full = self.repo / path
            if status == 'A':  # created after the snapshot
                if full.is_file() or full.is_symlink():
                    full.unlink()
                    done.append(f'entfernt {path}')
                    parent = full.parent
                    while parent != self.repo and parent.is_dir() and not any(parent.iterdir()):
                        parent.rmdir()
                        parent = parent.parent
            else:
                self._git('checkout', commit, '--', path)
                done.append(f'wiederhergestellt {path}')
        self._git('read-tree', commit)
        return done

    def undo(self) -> tuple[str, list[str]]:
        if not self.stack:
            return '', []
        commit, label = self.stack.pop()
        return label, self.restore(commit)


@dataclass
class UndoOutcome:
    """What an undo of one task did – the same for ``/undo`` in a session and ``kch undo`` of a stored run."""
    done: list = field(default_factory=list)          # files taken back (or partly)
    kept: list = field(default_factory=list)          # overlapping stretches left in the later version
    failed: list = field(default_factory=list)        # files that could not be written (the undo entry stays)
    unjournaled: list = field(default_factory=list)   # changed since the task's start, not by its journaled writes
    gaps: list = field(default_factory=list)          # writes of the task the journal could not store

    @property
    def ok(self) -> bool:
        return not self.failed

    def lines(self) -> list[str]:
        out = list(self.done)
        out += [f'FEHLER, nicht zurückgenommen: {f}' for f in self.failed]
        if self.gaps:
            out.append('Journal unvollständig (nicht gesichert, bleibt): ' + ', '.join(self.gaps))
        if self.unjournaled:
            out.append('Seit Auftragsbeginn geändert, aber nicht vom Journal erfasst (Hintergrundprozess, Watcher oder '
                       'Mensch) – bleibt: ' + ', '.join(self.unjournaled))
        return out


def undo_entry(cp: Checkpoints, entry: list, decide: Optional[Callable[[str, str], bool]] = None) -> UndoOutcome:
    """Take back one task: its journal hunk by hunk (an entry of 0.2 without journal: whole files back to the
    snapshot). Names honestly what it could not take back."""
    commit = entry[0]
    journal = entry[2] if len(entry) > 2 else None
    info = entry[3] if len(entry) > 3 and isinstance(entry[3], dict) else {}
    outcome = UndoOutcome(gaps=list(info.get('gaps') or []))
    if journal is None:
        if not commit:
            raise RuntimeError('kein Schattenstand für diesen Auftrag gespeichert')
        outcome.done = cp.restore(commit)
        return outcome
    if commit:
        journaled = {e[0] for e in journal}
        try:
            outcome.unjournaled = [rel for _, rel in cp.changes_since(commit) if rel not in journaled]
        except RuntimeError:
            pass
    outcome.done, outcome.kept = cp.revert(journal, decide)
    outcome.failed = list(cp.failed)
    return outcome
