"""The coding tools: one registry, precise schemas, small paged results, correcting errors.

Rules every tool follows:
* Results are small and paged (``offset``/``limit``); a short view names how much more there is
  and the exact next call (``… 120 more: search(..., offset=51)``).
* A refusal or error names the value received and what is allowed, so the model can correct
  instead of trying again blindly.
* File access stays inside the repository (``Workspace``); risky shell commands need a human.

The registry pattern (name -> schema + handler, argument validation before dispatch) follows
Hermes-Agent ``tools/registry.py``, reduced to what a coding run needs.
"""
from __future__ import annotations

import ast
import dataclasses
import difflib
import glob as globmod
import hashlib
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from .gitguard import own_git
from .notepad import Notepad
from .reads import ReadRegister
from .sandbox import PathError, Shell, Workspace, child_env, git_guard, user_path
from .storage import OutputStore, page_lines, split_lines
from .textedit import (BOM, cut_words, decode_file, encode_file, indent_of, has_numbered_lines, indent_unit, replace_lines, shown,
                       strip_line_numbers, strip_some_line_numbers)

DEFAULT_READ_LIMIT = 400
SEARCH_LIMIT = 50
_SKIP_DIRS = {'.git', 'node_modules', '__pycache__', '.venv', 'venv', '.mypy_cache',
              '.pytest_cache', 'dist', 'build', '.tox', 'target'}


class ToolError(Exception):
    """A refusal with the value received and what is allowed; shown to the model as is."""


# ---- facts the final check reads ---------------------------------------------------------------
@dataclass
class TestRun:
    step: int
    command: str
    exit_code: int
    snapshot: dict
    summary: str
    partial: bool = False  # only a selection of the tests ran (run_tests select=...)
    counts: dict = field(default_factory=dict)   # passed/failed/skipped/errors from the summary line (facts.py)
    failed: list = field(default_factory=list)   # [test id, first cause] of the failed tests
    source: str = 'run_tests'                    # run_tests | shell (a test command through the shell, H1)
    status: str = ''        # facts.run_status: gruen | rot | abgebrochen | zeitlimit | unbekannt ('' = stored by 0.4.3)
    scope_unknown: bool = False  # a composite command: what it ran cannot be read (counted as a whole run, named)
    epoch: int = 0          # the task (a follow-up after an interrupted task continues its epoch): proofs are per task

    @property
    def state(self) -> str:
        return self.status or ('gruen' if self.exit_code == 0 else 'rot')


@dataclass
class RunFacts:
    """System facts of a run, keyed by content hashes (so changes through the shell count too)."""
    step: int = 0
    snapshot: dict = field(default_factory=dict)  # path -> hash of every changed/untracked file
    tests: list = field(default_factory=list)
    tool_counts: dict = field(default_factory=dict)
    offloaded: int = 0
    stored: int = 0
    compactions: int = 0
    prompt_tokens: int = 0      # summed over the session's model steps (server usage, else the estimate)
    completion_tokens: int = 0
    tests_at_start: Optional[int] = None          # pytest --collect-only at the session's start (H1)
    tests_count_tried: bool = False               # the count ran and was not readable: not again (resume)
    known: dict = field(default_factory=dict)     # path -> hash of content the model read or wrote (write guard)
    refused: list = field(default_factory=list)   # actions kcode refused (permissions), named in the report
    tests_before: dict = field(default_factory=dict)  # test functions per file with uncommitted changes when the task began
    red_before: Optional[list] = None             # L2: failed test ids of runs before the task's first change
    probes: list = field(default_factory=list)    # P1: checks beyond the test suite (browser layout), see Probe
    epoch: int = 0                                # the running task's epoch (TestRun.epoch); kcode counts it up per task

    def task_tests(self) -> list:
        """The test runs of the running task: a green run of an earlier task never proves this one."""
        return [t for t in self.tests if getattr(t, 'epoch', 0) == self.epoch]


def file_hash(path: Path) -> str:
    try:
        return hashlib.sha1(path.read_bytes()).hexdigest()
    except (FileNotFoundError, NotADirectoryError, IsADirectoryError):
        return 'deleted'
    except OSError:  # a file of another user in the project must not keep kcode from starting
        return 'unreadable'


# Subcommands that read file contents: git runs the filters and converters its configuration names for them, also
# those of repositories nested in the project.
_GIT_READS_FILES = {'status', 'diff', 'show', 'blame', 'log'}


def git(ws: Workspace, *args: str, data: Optional[bytes] = None) -> subprocess.CompletedProcess:
    # Before git reads .git/config: entries that execute programs (planted from inside the sandbox,
    # also delayed by a background process) are removed; core.fsmonitor and hooks are off in any case.
    git_guard(ws.repo).check()
    if ws.confine is not None and args[0] in _GIT_READS_FILES:
        proc = own_git(args, ws.repo, child_env(**ws.git_env), ws.confine, data)
    else:
        proc = own_git(args, ws.repo, git_env(ws), data=data)
    proc.stdout, proc.stderr = (rows_text(out).replace('\r\n', '\n').replace('\r', '\n') for out in (proc.stdout, proc.stderr))
    return proc


def git_failed(ctx: 'ToolContext', tool: str, proc: subprocess.CompletedProcess, args: list) -> ToolError:
    """git's own message; in a partial clone with the command that also fetches what is missing."""
    text = f'{tool}: {proc.stderr.strip()[:300]}'
    if own_git(['config', '--get-regexp', r'^remote\..*\.promisor$'], ctx.ws.repo).returncode == 0:
        command = shlex.join(['git', *(arg for arg in args if not arg.startswith(('--no-', '--format', '--date')))])
        text += f'\nThis is a partial clone and the tool does not fetch missing objects; a command does: shell(command={json.dumps(command)})'
    return ToolError(text)


def rows_text(output: bytes) -> str:
    """Output with rows from files of any encoding (git diff, ripgrep): each row in its own."""
    try:
        return output.decode('utf-8')
    except UnicodeDecodeError:
        return '\n'.join(shown(decode_file(row)[0]) for row in output.split(b'\n'))


def git_path(ctx: 'ToolContext', path: str) -> tuple[str, Optional[Exception]]:
    """(path for git, refusal). The refusal names the path that was probably meant and is raised when git knows nothing
    of the path either: an empty diff or log for a wrong path reads as "nothing changed"."""
    full = ctx.ws.resolve(path)
    try:
        return ctx.ws.rel(existing(ctx, path, reading=True)), None
    except (ToolError, PathError) as err:
        return ctx.ws.rel(full), err  # a deleted or renamed file, or a mistake


def git_env(ws: Workspace) -> Optional[dict]:
    """Environment of a git call: the shadow Git of a folder without its own, else the process's own."""
    return {**os.environ, **ws.git_env} if ws.git_env else None


class GitNames:
    """Git lists paths from the root of the repository. kcode names every file from the folder of the session, which may
    be a subfolder of that repository, and a file outside of this folder by its absolute path."""

    def __init__(self, ws: Workspace):
        self.repo = ws.repo
        self.below = git(ws, 'rev-parse', '--show-prefix').stdout.rstrip('\n')  # '' at the root, else 'pkg/'
        self.root = ws.repo.parents[self.below.count('/') - 1] if self.below else ws.repo

    def own(self, path: str) -> str:
        return path[len(self.below):] if path.startswith(self.below) else str(self.root / path)

    def git(self, name: str) -> str:
        return os.path.relpath(self.repo / name, self.root)


def at_rev(ws: Workspace, rev: str, name: str) -> str:
    """A file as kcode names it in ``rev``, for git show and cat-file."""
    return f'{rev}:./{os.path.relpath(ws.repo / name, ws.repo)}'


_ARTIFACT_PARTS = {'__pycache__', '.pytest_cache', '.mypy_cache', '.ruff_cache'}
# Environments and caches inside the repository are never a change of the project, also without a
# .gitignore: git status does not even list them (a venv or node_modules has thousands of files).
EMPTY_TREE = '4b825dc642cb6eb9a060e54bf8d69288fbee4904'  # base of a task that starts before the first commit
ENV_DIRS = ('.venv', 'venv', 'node_modules', '__pycache__', '.mypy_cache', '.pytest_cache', '.ruff_cache',
            '.tox', '.nox', '.eggs')
ENV_PATHSPEC = ['.'] + [f':(exclude,glob)**/{d}/**' for d in ENV_DIRS]
REST_PATHSPEC = [':/'] + [f':(exclude,top,glob)**/{d}/**' for d in ENV_DIRS]  # the whole repository
# Build output: ignored while untracked, unless the directory holds versioned files (then it is source).
BUILD_DIRS = {'dist', 'build', 'target', '.next', '.nuxt', '.turbo', '.parcel-cache', '.gradle', 'htmlcov'}


def _is_build_artifact(path: str) -> bool:
    """Interpreter caches a test run leaves behind are no change of the run (even without .gitignore)."""
    parts = path.split('/')
    return path.endswith(('.pyc', '.pyo')) or any(p in _ARTIFACT_PARTS for p in parts)


class _UntrackedFilter:
    """Untracked paths inside an environment (any directory with a pyvenv.cfg, a *.egg-info) or an
    unversioned build directory."""

    def __init__(self, ws: Workspace, names: GitNames):
        self.ws, self.names = ws, names
        self.cache: dict[str, bool] = {}

    def _dir_is_env(self, folder: str) -> bool:
        if folder not in self.cache:
            name = os.path.basename(folder)
            env = os.path.isfile(os.path.join(folder, 'pyvenv.cfg')) or name.endswith('.egg-info')
            if not env and name in BUILD_DIRS:
                env = not git(self.ws, 'ls-files', '-z', '--', folder).stdout
            self.cache[folder] = env
        return self.cache[folder]

    def skip(self, path: str) -> bool:
        base = str(self.names.root if os.path.isabs(path) else self.names.repo)
        parts = os.path.relpath(os.path.join(base, path), base).split('/')[:-1]
        return any(self._dir_is_env('/'.join([base, *parts[:i + 1]])) for i in range(len(parts)))


def uncommitted(ws: Workspace, *options: str) -> tuple[str, list[str]]:
    """What the human sees with /diff: the diff of everything not committed, staged or not, and the files Git does not
    know yet."""
    base = 'HEAD' if git(ws, 'rev-parse', '-q', '--verify', 'HEAD').returncode == 0 else EMPTY_TREE
    new = [p for p in changed_files(ws, committed=False)
           if (ws.repo / p).is_file() and git(ws, 'ls-files', '--error-unmatch', p).returncode]
    return git(ws, 'diff', '--no-color', *options, base).stdout, new


def changed_files(ws: Workspace, committed: bool = True, outside: bool = False) -> list[str]:
    """Changed, staged, deleted and untracked files (respecting .gitignore; environments and caches
    never count). ``committed``: also files the current task changed in commits since its start
    (``ws.base_commit``), so a commit the human asked for still counts as the task's change.
    ``outside``: instead those of the same repository outside the session's folder."""
    names, scope = GitNames(ws), ENV_PATHSPEC
    if outside:
        if not names.below:
            return []
        scope = [*REST_PATHSPEC, f':(exclude,top,literal){names.below}']
    proc = git(ws, 'status', '--porcelain=v1', '-uall', '-z', '--', *scope)
    paths: list[str] = []
    items = proc.stdout.split('\0')
    untracked = _UntrackedFilter(ws, names)
    i = 0
    while i < len(items):
        item = items[i]
        if len(item) > 3:
            status, path = item[:2], names.own(item[3:])
            if not _is_build_artifact(path) and not (status == '??' and untracked.skip(path)):
                paths.append(path)
            if status[0] in 'RC':
                i += 1  # skip the source path of a rename/copy
        i += 1
    if committed and ws.base_commit:
        diff = git(ws, 'diff', '--name-only', '-z', '--no-renames', ws.base_commit, '--', *scope)
        if diff.returncode == 0:
            paths += [names.own(p) for p in diff.stdout.split('\0') if p and not _is_build_artifact(p)]
    return sorted(set(paths))


def commit_range(ws: Workspace) -> str:
    """The rev-list range of the task's own commits ('' = none possible)."""
    if not ws.base_commit:
        return ''
    return 'HEAD' if ws.base_commit == EMPTY_TREE else f'{ws.base_commit}..HEAD'


def committed_since(ws: Workspace) -> tuple[int, list[str]]:
    """(number of commits since the task's start, files they touched)."""
    if not ws.base_commit or git(ws, 'rev-parse', '-q', '--verify', 'HEAD').returncode:
        return 0, []
    count = git(ws, 'rev-list', '--count', commit_range(ws)).stdout.strip()
    files = git(ws, 'diff', '--name-only', '-z', '--no-renames', ws.base_commit, 'HEAD').stdout.split('\0')
    names = GitNames(ws)
    return (int(count) if count.isdigit() else 0), sorted(names.own(p) for p in files if p)


PATHS_SHOWN = 30  # paths named in a fact line; the count is always exact


def path_list(paths, shown: int = PATHS_SHOWN, empty: str = 'none') -> str:
    """A count plus the first ``shown`` paths, e.g. "3 files: a.py, b.py, c.py"."""
    paths = sorted(paths)
    if not paths:
        return empty
    head = ', '.join(paths[:shown])
    noun = 'file' if len(paths) == 1 else 'files'
    if len(paths) <= shown:
        return f'{len(paths)} {noun}: {head}'
    return f'{len(paths)} {noun}, the first {shown}: {head} (+{len(paths) - shown} more, git_status shows all)'


class StagedChanges:
    """The project's Git around a task, for its undo: the index, so that undo puts back what the task staged (only an
    entry that is still exactly what the task had written is touched; every other one may be the human's own and is
    named at most), and the rest of the repository when the session runs in a subfolder of it."""

    def __init__(self, ws: Workspace):
        self.ws = ws
        self.names = GitNames(ws)

    def _read(self) -> tuple[str, dict]:
        """(HEAD, {path: [[mode, blob] in HEAD, [mode, blob] staged]}) of the paths whose index differs from HEAD."""
        head = git(self.ws, 'rev-parse', '-q', '--verify', 'HEAD').stdout.strip() or EMPTY_TREE
        rows = git(self.ws, 'diff-index', '--cached', '--raw', '-z', '--no-renames', '--no-abbrev', head).stdout.split('\0')
        staged = {}
        for row, path in zip(rows[::2], rows[1::2]):
            old_mode, new_mode, old, new, status = row.lstrip(':').split()
            staged[self.names.own(path)] = [[old_mode, old], ['', ''] if status == 'U' else [new_mode, new]]
        return head, staged

    def at_start(self) -> dict:
        """What a task's undo entry keeps of the project's Git."""
        head, staged = self._read()
        return {'head': head, 'staged': staged, 'outside': take_snapshot(self.ws, outside=True)}

    def outside(self, info: dict) -> list[str]:
        """Files of the repository outside the session's folder whose content is not what it was at the task's start:
        they are named, never touched."""
        start = (info.get('index') or {}).get('outside')
        if start is None:  # stored by an older version
            return []
        now = take_snapshot(self.ws, outside=True)
        return sorted(p for p in {*start, *now} if start.get(p) != (now[p] if p in now else file_hash(Path(p))))

    def take_back(self, journal: list, info: dict) -> list[str]:
        """Undo what the task staged; returns the files with changes staged since its start that stay so: also those of
        the human that a ``git add -A`` of the task staged."""
        head, staged = self._read()
        start = info.get('index') or {}
        written: dict[str, set] = {}
        for path, _, after, *_ in journal:
            written.setdefault(path, set()).add(after)
        mine = {path: now for path, (_, now) in start.get('staged', {}).items()}
        still, rows = [path for path, (_, now) in staged.items() if start and path not in written and now != mine.get(path)], {}
        for path, blobs in written.items():
            first = start.get('staged', {}).get(path)
            if path not in staged and not first:
                continue  # as in HEAD, then and now
            in_head, now = staged.get(path) or (first[0], first[0])
            target = first[1] if first else in_head
            if now == target:
                continue
            gone = target[0] == '000000'
            if (start.get('head') == head and (None if now[0] == '000000' else now[1]) in blobs
                    and (gone or git(self.ws, 'cat-file', '-e', target[1]).returncode == 0)):
                rows[path] = f'{"0" if gone else target[0]} {target[1]}\t{self.names.git(path)}\0'
            elif path in staged:
                still.append(path)
        if rows and git(self.ws, 'update-index', '-z', '--index-info', data=''.join(rows.values()).encode()).returncode:
            still += rows
        return sorted(still)


def take_snapshot(ws: Workspace, outside: bool = False) -> dict:
    return {p: file_hash(ws.repo / p) for p in changed_files(ws, outside=outside)}


@dataclass
class Probe:
    """A verification entry beside the test runs (P1): what was checked, its scope, the result and the file state
    it holds for – read by the final check, the boundary facts and the report from this one place."""
    step: int
    kind: str          # browser
    target: str        # URL (browser)
    scope: str         # viewport WxH (browser)
    result: str        # the facts in one line, e.g. "no overflow · overlaps: none"
    snapshot: dict = field(default_factory=dict)


# ---- tool context and registry -----------------------------------------------------------------
@dataclass
class ToolContext:
    ws: Workspace
    shell: Shell
    store: OutputStore
    notepad: Notepad
    facts: RunFacts
    test_command: str = ''
    inline_chars: int = 12000
    finish_request: Optional[dict] = None
    cfg: Any = None                 # the run's Config (web/browser settings); None = defaults
    procs: Any = None               # ProcessManager of the run
    browser: Any = None             # BrowserSession of the run (lazy)
    images: list = field(default_factory=list)   # screenshots to show the model (vision)
    web_cache: dict = field(default_factory=dict)
    # read_reuse: (path, offset, limit) -> (hash, step, head) of read_file answers that stand in the context as they
    # were given (the Agent records them after sizing and forgets all at a compaction or offload).
    reads: dict = field(default_factory=dict)
    read_register: ReadRegister = field(default_factory=ReadRegister)  # files/line ranges read unchanged
    read_candidate: Optional[tuple] = None
    defer_reads: bool = False  # set while the Agent sizes the result first (records after the step budget)
    read_seen: dict = field(default_factory=dict)  # P3 measurement: (path, offset, limit) -> hash of every read answer
    reread: bool = False                           # this read_file gave content again that was read before unchanged
    edit_hint_shown: bool = False                  # P2: the edit advice of a long file's first read (per segment)
    rewrite_hint_shown: bool = False               # the targeted-change advice after a rewrite (per segment)
    turn_room: int = 0                             # characters left of the step's budget for this result (Agent)
    mutations: list = field(default_factory=list)  # P2: trace records of the file changes of the current call
    baseline: Optional[dict] = None  # snapshot at the task's start (Agent): a test run on it is "before the first change"
    progress: Optional[Callable[[], str]] = None        # the system facts next to the notepad (Agent)
    notify: Optional[Callable[[str], None]] = None      # human-visible progress line of a long wait (Agent)
    finish_answer: Optional[Callable[[dict], str]] = None  # the final check as the answer to finish (Agent)
    # The undo journal (Agent): every file a file tool really wrote, as (path, state before, state after) with bytes
    # and mode – also outside the repository (a write the human allowed) and in ignored files.
    journal: Optional[Callable[[Path, Optional['FileState'], Optional['FileState']], None]] = None

    def __post_init__(self):
        if self.cfg is None:
            from .config import Config
            self.cfg = Config()

    @property
    def network(self) -> bool:
        return bool(self.cfg.sandbox_network)

    @property
    def web_timeout_s(self) -> float:
        return float(self.cfg.web_timeout_s)


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict
    handler: Callable[[ToolContext, dict], str]
    mutates: bool = False
    free_args: bool = False  # MCP schema without additionalProperties=false: unknown keys go to the server
    readonly: bool = False   # an MCP tool the server marks read-only (plan mode, ask mode without question)
    loose: frozenset = frozenset()  # parameters taken in any shape (the notepad turns lists/objects into text)
    prepare: Optional[Callable[[dict, list], None]] = None  # reads the arguments as they are meant (finish), adds notes

    def schema(self) -> dict:
        return {'type': 'function', 'function': {
            'name': self.name, 'description': self.description, 'parameters': self.parameters}}


def _props(required: list[str] | None = None, **props: dict) -> dict:
    return {'type': 'object', 'properties': props, 'required': required or [],
            'additionalProperties': False}


_TYPE_NAMES = {'string': 'text', 'integer': 'integer', 'boolean': 'true/false',
               'array': 'list', 'object': 'object'}


def _coerce_arg(tool: str, name: str, value: Any, spec: dict, notes: Optional[list] = None) -> Any:
    if not isinstance(spec, dict):  # a boolean schema (MCP): anything goes
        return value
    kind = spec.get('type')
    if isinstance(kind, list):  # union: accept as is
        return value
    if kind == 'integer':
        if isinstance(value, bool) or not isinstance(value, (int, str, float)):
            raise ToolError(f'{tool}: {name} got {value!r}; allowed: integer')
        try:
            number = float(str(value).strip()) if not isinstance(value, int) else value
        except ValueError:
            raise ToolError(f'{tool}: {name} got {value!r}; allowed: integer') from None
        if isinstance(number, float):
            if not number.is_integer():  # never rounded silently: 2.5 lines is no line number
                raise ToolError(f'{tool}: {name} got {value!r}; allowed: integer (no decimals)')
            number = int(number)
        if name == 'offset' and number == 0:  # counted from 0: the beginning is meant either way
            if notes is not None:
                notes.append('offset 0 read as 1 (lines and hits count from 1)')
            number = 1
        low = spec.get('minimum')
        if low is not None and number < low:
            raise ToolError(f'{tool}: {name} got {number}; allowed: ≥ {low}')
        return number
    if kind == 'boolean':
        if isinstance(value, bool):
            return value
        text = str(value).strip().lower()
        if text in ('true', '1', 'ja', 'yes'):
            return True
        if text in ('false', '0', 'nein', 'no'):
            return False
        raise ToolError(f'{tool}: {name} got {value!r}; allowed: true or false')
    if kind == 'string':
        if (tool, name) in WORD_LIST_ARGS and isinstance(value, list) and value and all(isinstance(v, str) for v in value):
            value = _join_words(name, value)
            if notes is not None:
                notes.append(f'parameter {name!r} given as a list read as {value!r}')
        if isinstance(value, list) and len(value) == 1 and isinstance(value[0], str):
            value = value[0]
            if notes is not None:
                notes.append(f'parameter {name!r} given as a one-item list read as {value[:80]!r}')
        if isinstance(value, (dict, list)):
            raise ToolError(f'{tool}: {name} got {json.dumps(value, ensure_ascii=False)[:200]}; allowed: one text')
        value = str(value)
        plain = _unwrapped(tool, name, value)
        if plain != value:
            if notes is not None:
                notes.append(f'parameter {name!r} read without the quotes or code fence around it: {plain[:80]!r}')
            value = plain
        if 'enum' in spec and value not in spec['enum']:
            plain = value.strip().lower().translate({0xe4: 'ae', 0xf6: 'oe', 0xfc: 'ue', 0xdf: 'ss', 0x20: '_', 0x2d: '_'})
            if plain not in spec['enum']:
                raise ToolError(f'{tool}: {name} got {value!r}; allowed: {", ".join(map(str, spec["enum"]))}'
                                + (f' ({spec["description"].rstrip(".")})' if spec.get('description') else ''))
            value = plain
        if 'pattern' in spec and not re.fullmatch(spec['pattern'], value):
            allowed = 'WIDTHxHEIGHT (e.g. 390x844)' if name == 'viewport' else spec['pattern']
            raise ToolError(f'{tool}: {name} got {value!r}; allowed: {allowed}')
        return value
    if kind == 'array' and isinstance(value, dict) and (spec.get('items') or {}).get('type') == 'object':
        if notes is not None:
            notes.append(f'parameter {name!r} given as one object read as a one-item list')
        return [value]
    if kind == 'array' and isinstance(value, str):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, list):
            if notes is not None:
                notes.append(f'parameter {name!r} read as a JSON list of {len(parsed)} item(s)')
            return parsed
        paths = (tool, name) in PATH_LIST_ARGS
        if not value.strip():
            if notes is not None:
                notes.append(f'parameter {name!r} read as an empty list')
            return []
        if paths and (value.strip().startswith(('[', '{')) or value.strip() in ('null', 'true', 'false')
                      or (parsed is not None and not isinstance(parsed, list))):
            raise ToolError(f'{tool}: {name} got {value!r}; allowed: a JSON list (e.g. ["a.py", "b.py"]) '
                            'or one path')
        if paths and (',' in value or '\n' in value):
            raise ToolError(f'{tool}: {name} got {value!r} as text; ambiguous: a JSON list split into items or '
                            f'one item containing the punctuation; allowed: a JSON list (e.g. ["a.py", "b.py"]) or one '
                            'item without comma/newline')
        if notes is not None:
            notes.append(f'parameter {name!r} read as a one-item list')
        return [value]
    return value


_FENCED = re.compile(r'\s*```[\w.+-]*[ \t]*\n(.*?)\n?[ \t]*```\s*', re.S)
# Text parameters that a list of words means unambiguously: the argv of a command, several tests, several options.
WORD_LIST_ARGS = {('shell', 'command'), ('proc_start', 'command'), ('run_tests', 'command'), ('run_tests', 'args'),
                  ('run_tests', 'select')}


def _join_words(name: str, words: list[str]) -> str:
    if len(words) == 1:
        return words[0]
    if name == 'command' and len(words) == 3 and re.fullmatch(r'(?:/\w+)*/?(?:ba|z)?sh', words[0]) \
            and re.fullmatch(r'-l?c', words[1]):
        return words[2]  # ["bash", "-lc", "<script>"]: the shell tool is that shell
    return shlex.join(words) if name != 'select' else ' '.join(words)


def _unwrapped(tool: str, name: str, value: str) -> str:
    """A path in quotes or backticks, a command in a code fence (the shell would run its output as a command)."""
    if name in ('path', 'cwd') and not tool.startswith('mcp__'):
        text = value.strip()
        if len(text) > 2 and text[0] == text[-1] and text[0] in '`"\'':
            return text[1:-1]
        return text[7:] if text.startswith('file:///') else value
    if name == 'command' and (m := _FENCED.fullmatch(value)) and '```' not in m.group(1):
        return m.group(1)
    return value


# Parameter names models trained on other harnesses write instead of ours (taken as ours when
# the tool has no such parameter and ours is not given); tool names they invent get a suggestion.
PATH_LIST_ARGS = {('finish', 'changed_files'), ('diagnostics', 'paths')}
PARAM_ALIASES = {'file_path': 'path', 'filepath': 'path', 'file': 'path', 'filename': 'path',
                 'absolute_path': 'path', 'target_file': 'path', 'old_str': 'old_string', 'old_text': 'old_string',
                 'new_str': 'new_string', 'new_text': 'new_string', 'cmd': 'command', 'regex': 'pattern',
                 'query': 'pattern', 'open_points': 'blockers', 'state': 'text', 'notes': 'text',
                 'include': 'glob', 'file_pattern': 'glob', 'case_insensitive': 'ignore_case', '-i': 'ignore_case',
                 'directory': 'path', 'dir': 'path', 'commit': 'rev', 'ref': 'rev', 'max_count': 'limit',
                 'max_results': 'limit', 'replaceAll': 'replace_all', 'filePath': 'path', 'oldString': 'old_string',
                 'newString': 'new_string'}
# The same for one tool, where the name means something else elsewhere.
TOOL_PARAM_ALIASES = {**{f'browser_{action}': {'selector': 'ref'} for action in ('click', 'type', 'select', 'press', 'eval')},
                      'git_log': {'n': 'limit'}, 'git_diff': {'cached': 'staged'}, 'notes_write': {'content': 'text'},
                      'read_output': {'output_id': 'id'}, 'finish': {'report': 'summary'},
                      'run_tests': {'path': 'select', 'test': 'select', 'tests': 'select', 'test_path': 'select'},
                      'diagnostics': {'path': 'paths', 'file': 'paths', 'files': 'paths', 'file_path': 'paths'}}
# Parameters in which other harnesses let the model say what a call is for: nothing to do with them.
COMMENTS = ('description', 'explanation', 'element')
# Parameters of other harnesses that have no counterpart here: the way that does the same.
PARAM_HINTS = {('edit_file', 'edits'): 'several replacements in one file: multi_edit(path=..., edits=[...])',
               **{('git_diff', key): 'against another commit: shell(command="git diff HEAD~1")'
                  for key in ('rev', 'commit', 'ref', 'base')}}
TOOL_SUGGESTIONS = {'bash': 'shell', 'run_shell_command': 'shell', 'execute_command': 'shell', 'terminal': 'shell',
                    'run_command': 'shell', 'grep': 'search', 'grep_search': 'search', 'list_files': 'glob',
                    'list_directory': 'glob', 'list_dir': 'glob', 'dir': 'glob', 'tree': 'glob', 'ls': 'glob',
                    'find': 'glob', 'find_files': 'glob', 'file_search': 'glob', 'search_files': 'search',
                    'codebase_search': 'search', 'run_terminal_cmd': 'shell', 'exec': 'shell', 'view': 'read_file',
                    'cat': 'read_file', 'open_file': 'read_file', 'str_replace': 'edit_file',
                    'str_replace_editor': 'edit_file', 'replace': 'edit_file', 'search_replace': 'edit_file',
                    'replace_in_file': 'edit_file', 'create_file': 'write_file',
                    'patch': 'apply_patch', 'todo_write': 'notes_write', 'attempt_completion': 'finish',
                    'task_complete': 'finish'}


# Invented tools whose nearest name would mislead (notes_read → notes_write would replace the notes): the fact instead.
TOOL_FACTS = {'notes_read': ' The notepad has no read tool: it is in the context verbatim after every context boundary '
                            '(notes_write replaces it whole; older tool outputs: read_output).'}


def _name_words(name: str) -> list[str]:
    return [p for p in re.split(r'_|(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])', name) if p]


def _edit_distance(a: str, b: str, limit: int = 2) -> int:
    if abs(len(a) - len(b)) > limit:
        return limit + 1
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i] + [0] * len(b)
        for j, cb in enumerate(b, 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb))
        if min(cur) > limit:
            return limit + 1
        prev = cur
    return prev[-1]


def _typo_matches(key: str, props) -> list[str]:
    """Real typos only: edit distance 1 (at most 2 for 8+ chars), same word and `_` parts."""
    if not key or key.startswith('_') or key.endswith('_') or '__' in key:
        return []
    words, maxd = _name_words(key), 2 if len(key) >= 8 else 1
    return [c for c in props if c != key and len(_name_words(c)) == len(words)
            and _edit_distance(key, c, maxd) <= maxd]


def _no_typo(tool: 'Tool') -> bool:
    """Side-effecting tools take no typo (never execute a reinterpreted command or write; notes_write replaces the
    whole notepad)."""
    return tool.mutates or tool.name.startswith(('git_', 'browser_')) or tool.name in ('github', 'notes_write')


def _suggest(name: str, choices) -> str:
    if name.lower() in TOOL_FACTS:
        return TOOL_FACTS[name.lower()]
    choices = list(choices)
    hit = TOOL_SUGGESTIONS.get(name.lower())
    close = ([hit] if hit in choices else [c for c in choices if c.endswith(f'__{name}')]
             or difflib.get_close_matches(name, choices, n=2, cutoff=0.6))
    return f' Did you mean {" or ".join(close)}?' if close else ''


class Registry:
    def __init__(self, tools: list[Tool]):
        self.tools = {t.name: t for t in tools}
        self.last_notes: list[str] = []  # what parse read differently (aliases, typos, JSON-list text, ...)

    def schemas(self) -> list[dict]:
        return [t.schema() for t in self.tools.values()]

    def _tool(self, name: str) -> Optional[Tool]:
        """The tool of this name, also with other case, hyphens or the "functions." some models put in front."""
        tool = self.tools.get(name)
        if tool is None:
            plain = re.sub(r'^(functions?|tools?)[.:/]', '', str(name).strip()).replace('-', '_').lower()
            flat = [t for t in self.tools if re.sub('_+', '_', t).lower() == re.sub('_+', '_', plain)]  # mcp_server_tool
            plain = flat[0] if len(flat) == 1 else plain
            tool = self.tools.get(plain)
            if tool is not None:
                self.last_notes.append(f'tool name {name!r} read as {plain!r}')
        return tool

    def parse(self, name: str, raw_args: str) -> tuple[Tool, dict]:
        self.last_notes = []
        tool = self._tool(name)
        if tool is None:
            raise ToolError(f'Unknown tool {name!r};{_suggest(name, self.tools)} allowed: {", ".join(self.tools)}')
        try:
            args = json.loads(raw_args, strict=False) if raw_args and raw_args.strip() else {}
        except json.JSONDecodeError as err:
            near = raw_args[max(0, err.pos - 30):err.pos + 30]
            raise ToolError(f'{name}: arguments are not valid JSON (character {err.pos + 1}, near {near!r}): '
                            f'{err.msg}. Nothing run. Allowed: a JSON object with '
                            f'{", ".join(tool.parameters["properties"])}') from None
        name, props = tool.name, tool.parameters['properties']
        args = self._unpack(args, props)
        if not isinstance(args, dict):
            raise ToolError(f'{name}: arguments got {type(args).__name__}; allowed: JSON object')
        if name in ('read_file', 'read_output'):
            args = _line_range(args, self.last_notes)
        resolved: dict = {}
        origins: dict[str, str] = {}
        unknown: list[str] = []
        notes = self.last_notes

        def put(target: str, key: str, value: Any) -> None:
            if target in resolved:
                old = resolved[target]
                origin = origins[target]
                if old == value:
                    notes.append(f'parameter {key!r} repeated the value of {origin!r}; kept once')
                    return
                if isinstance(old, list) and isinstance(value, list):
                    resolved[target] = old + [v for v in value if v not in old]
                    notes.append(f"parameters {key!r} and {origin!r} read together as one {target!r} list")
                    return
                raise ToolError(f'{name}: {target!r} given twice: {origin!r}={old!r} and {key!r}={value!r} '
                                f'(both mean {target!r}); allowed: one of them')
            resolved[target] = value
            origins[target] = key
            if key != target:
                notes.append(f'parameter {key!r} read as {target!r}')

        for key, value in args.items():
            alias = key if key in props else param_alias(name, key)
            if value is None and alias in props:
                continue
            if alias in props:
                put(alias, key, value)
                continue
            if tool.free_args:
                resolved[key] = value
                if props and 'additionalProperties' not in tool.parameters:
                    notes.append(f'parameter {key!r} is not in the schema of this tool (known: {", ".join(props)}); '
                                 'passed on, the server may ignore it')
                continue
            if key in COMMENTS and isinstance(value, str):
                notes.append(f'parameter {key!r} is not needed here; ignored')
                continue
            close = [] if _no_typo(tool) else _typo_matches(key, props)
            if len(close) == 1:
                put(close[0], key, value)
            elif len(close) > 1:
                raise ToolError(f'{name}: parameter {key!r} got {value!r} is ambiguous: could mean '
                                f'{" or ".join(repr(c) for c in close)}; allowed: write one of them explicitly')
            else:
                unknown.append(key)
        problems: list[str] = []  # all of them in one refusal: one corrected call instead of one per mistake
        if unknown and not props and not tool.mutates:  # git_status(path="."): there is only the one answer
            notes.append(f'{name} has no parameters; {", ".join(unknown)} ignored')
        elif unknown and not tool.free_args:
            hints = [f'{k} -> {m[0]}' for k in unknown if (m := difflib.get_close_matches(k, props, n=1, cutoff=0.6))]
            problems.append(f'unknown parameters {", ".join(unknown)}; allowed: {", ".join(props) or "none"}'
                            + (f' (Did you mean {", ".join(hints)}?)' if hints else '')
                            + ''.join(dict.fromkeys(f' ({PARAM_HINTS[name, k]})' for k in unknown if (name, k) in PARAM_HINTS)))
        if tool.prepare is not None:
            tool.prepare(resolved, notes)
        missing = [k for k in tool.parameters.get('required', []) if k not in resolved or resolved[k] is None]
        if missing:
            needs = ', '.join(f'{k} ({_wanted(props[k])})' for k in missing)
            extra = [k for k in args if k not in props and param_alias(name, k) not in props and k not in unknown]
            problems.append(f'required parameter missing: {needs}' + (f'; got the unknown {", ".join(extra)}' if extra else ''))
        if name == 'write_file' and isinstance(resolved.get('content'), (dict, list)) \
                and Path(str(resolved.get('path')).strip()).suffix.lower() in ('.json', '.ipynb', ''):  # '': .babelrc
            # some model servers decode a text that is JSON: refusing it would never let the model write such a file
            resolved['content'] = json.dumps(resolved['content'], indent=2, ensure_ascii=False) + '\n'
            notes.append("parameter 'content' arrived as a JSON value; written as JSON text with 2 blanks per level")
        clean = {}
        for key, value in resolved.items():
            if value is None:
                continue
            try:
                clean[key] = value if key in tool.loose else _coerce_arg(name, key, value, props.get(key, {}), notes)
            except ToolError as err:
                problems.append(str(err).removeprefix(f'{name}: '))
        if problems:
            raise ToolError(f'{name}: ' + '. Also: '.join(problems))
        return tool, clean


    def _unpack(self, args: Any, props: dict) -> Any:
        """Arguments encoded twice (a JSON object as text), or inside one {"arguments": {…}} around them."""
        if isinstance(args, str) and args.lstrip().startswith('{'):
            try:
                args = json.loads(args, strict=False)
                self.last_notes.append('arguments given as JSON text read as the object')
            except json.JSONDecodeError:
                return args
        if isinstance(args, dict) and set(args) - {'name'} in ({'arguments'}, {'parameters'}):
            inner = args.get('arguments', args.get('parameters'))
            if isinstance(inner, dict) and not set(args) & set(props):
                self.last_notes.append('arguments read from inside the wrapper object')
                return inner
        return args


def _wanted(spec: Any) -> str:
    """What a missing parameter takes: its values or its type."""
    if not isinstance(spec, dict):
        return 'value'
    if spec.get('enum'):
        return f'one of {", ".join(map(str, spec["enum"]))}'
    kind = spec.get('type')
    return _TYPE_NAMES.get(kind, 'value') if isinstance(kind, str) else 'value'


# finish(result=…): the values, and other words that can only mean one of them ("done" could be two). The German ones
# were the values before 0.6; the model still sees them in the calls of a stored session.
RESULTS = {'changed': 'this task changed files (also by commit)', 'no_change_needed': 'no file changed',
           'open': 'task not (fully) done'}
RESULT_WORDS = {**{value: value for value in RESULTS}, 'geaendert': 'changed', 'keine_aenderung_noetig': 'no_change_needed',
                'offen': 'open', 'unchanged': 'no_change_needed', 'no_change': 'no_change_needed',
                'no_changes': 'no_change_needed', 'no_changes_needed': 'no_change_needed', 'not_needed': 'no_change_needed',
                'not_necessary': 'no_change_needed'}
_UNFINISHED = re.compile(r'\W*(?:not|partial\w*|partly|incomplete|unfinished|blocked|fail\w*|in progress|pending|open|'
                         r'teilweise|offen|nicht)\b|.*\bstill (?:not|fail|red|open|missing|broken)', re.I)
NOTHING = {'', 'none', 'no', 'null', 'nothing', 'n/a', 'no blockers', 'no open points', 'no hints', 'keine', 'nichts'}


def read_finish(args: dict, notes: list) -> None:
    """The arguments of finish as they are meant, all in this place. A list written as text is read line by line, one
    that only says "none" is empty: kept as a blocker it would make finished work open. A ``result`` in words of its
    own is left out, for the agent to fill in from the facts (Agent._read_finish); what it said belongs to the report."""
    for key in ('changed_files', 'blockers', 'hints'):
        value = args.get(key)
        if isinstance(value, str) and value.lstrip().startswith('['):
            try:
                value = json.loads(value)
            except ValueError:
                continue  # refused with the form it needs
        elif isinstance(value, str) and not value.lstrip().startswith('{'):
            parts = re.split(r'[\n,]' if key == 'changed_files' else r'\n', value)
            value = [p for p in (re.sub(r'^\s*(?:[-*•]|\d+[.)])\s+', '', part).strip() for part in parts) if p]
        if isinstance(value, list):
            args[key] = [] if all(str(item).strip(' .-–').lower() in NOTHING for item in value) else value
    result = args.pop('result', None)
    text = str(result[0] if isinstance(result, list) and len(result) == 1 else result or '').strip()
    value = RESULT_WORDS.get(re.sub(r'[\s-]+', '_', text.lower().replace('ä', 'ae').replace('ö', 'oe')))
    if value is None:
        if len(text.split()) > 1 and text not in str(args.get('summary')):
            args['summary'] = f'{args.get("summary") or ""}\n\n{text}'.strip()
        value = 'open' if _UNFINISHED.match(text) else None
    if value is not None:
        args['result'] = value
        if value != text:
            notes.append(f'result {text[:80]!r} read as {value!r}')


def param_alias(tool: str, key: str) -> Optional[str]:
    """Our name of a parameter that models trained on other harnesses call ``key``."""
    return TOOL_PARAM_ALIASES.get(tool, {}).get(key) or PARAM_ALIASES.get(key)


def _line_range(args: dict, notes: list) -> dict:
    """read_file with a line range (start_line/end_line, view_range=[a, b]) as offset/limit."""
    if 'offset' in args or 'limit' in args:
        return args
    args = dict(args)
    for key in ('view_range', 'line_range'):
        pair = args.get(key)
        if isinstance(pair, list) and len(pair) == 2 and all(type(v) is int for v in pair):
            first, last = pair
            break
    else:
        key = ''
        if m := re.fullmatch(r'\s*(\d+)\s*[-–:,]\s*(\d+)\s*', str(args.get('lines'))):
            args = {**{k: v for k, v in args.items() if k != 'lines'}, 'start_line': m.group(1), 'end_line': m.group(2)}
        first = next((args[k] for k in ('start_line', 'line_start', 'start') if k in args), 1)
        last = next((args[k] for k in ('end_line', 'line_end', 'end') if k in args), -1)
        if (first, last) == (1, -1):
            return args
    try:
        first, last = max(int(first), 1), int(last)
    except (TypeError, ValueError):
        return args
    if last != -1 and last < first:
        return args  # named as unknown below
    for name in ([key] if key else ['start_line', 'line_start', 'start', 'end_line', 'line_end', 'end']):
        args.pop(name, None)
    args['offset'] = first
    if last != -1:
        args['limit'] = last - first + 1
    notes.append(f'line range read as offset={first}' + (f', limit={args["limit"]}' if last != -1 else ''))
    return args


# ---- helpers -----------------------------------------------------------------------------------
LONG_LINE = 500  # a longer line of an edit's diff is shown around its change only (minified code, data)


def _diff(rel: str, before: str, after: str, brief: bool = False) -> str:
    lines = list(difflib.unified_diff(split_lines(shown(before).removeprefix(BOM)), split_lines(shown(after).removeprefix(BOM)),
                                      f'a/{rel}', f'b/{rel}', n=2, lineterm=''))
    if not lines:
        return '(no change)' if before == after else '(only line ends or the final line break changed)'
    return '\n'.join(_brief_rows(lines) if brief else lines)


def _brief_rows(rows: list[str]) -> list[str]:
    """Diff rows with very long lines cut to the changed part (a pair of removed and added line) or to their start."""
    if all(len(row) <= LONG_LINE for row in rows):
        return rows
    out = list(rows)
    i = 0
    while i < len(rows):
        j = i
        while j < len(rows) and rows[j].startswith('-') and not rows[j].startswith('--- '):
            j += 1
        k = j
        while k < len(rows) and rows[k].startswith('+') and not rows[k].startswith('+++ '):
            k += 1
        for a, b in zip(range(i, j), range(j, k)) if j - i == k - j else ():
            old, new = rows[a][1:], rows[b][1:]
            head = len(os.path.commonprefix([old, new]))
            tail = min(len(os.path.commonprefix([old[::-1], new[::-1]])), min(len(old), len(new)) - head)
            out[a], out[b] = _part(rows[a], head, len(old) - tail), _part(rows[b], head, len(new) - tail)
        i = max(k, i + 1)
    return [row if len(row) <= LONG_LINE + 120 else _part(row, 0, 0) for row in out]


def _part(row: str, start: int, end: int) -> str:
    """The characters ``start``..``end`` of a diff row's line with some around them; a short row as it is."""
    if len(row) <= LONG_LINE:
        return row
    line, a = row[1:], max(start - 100, 0)
    b = min(max(end + 100, a + 200), a + LONG_LINE, len(row) - 1)
    return (row[0] + ('…' if a else '') + line[a:b] + ('…' if b < len(line) else '')
            + f' [characters {a + 1}–{b} of {len(line)}]')


def syntax_problem(path: Path) -> Optional[str]:
    """A deterministic syntax check for files whose format the standard library can parse."""
    if not path.is_file():
        return None
    data = path.read_bytes()
    return None if _is_binary(data) else syntax_problem_text(decode_file(data)[0], path.suffix.lower(), str(path))


def syntax_problem_text(text: str, suffix: str, name: str = '<text>') -> Optional[str]:
    text = shown(text.removeprefix(BOM))
    try:
        if suffix in ('.py', '.pyi'):
            compile(text, name, 'exec')
        elif suffix == '.json':
            json.loads(strip_jsonc(text) if is_jsonc(name) else text)
        elif suffix == '.toml':
            import tomllib
            tomllib.loads(text)
        elif suffix in ('.sh', '.bash'):
            proc = subprocess.run(['bash', '-n'], input=text, capture_output=True, text=True)
            if proc.returncode:
                return proc.stderr.strip().replace('bash: ', '')[:400]
        elif suffix in ('.yaml', '.yml'):
            try:
                import yaml  # optional
            except ImportError:
                return None
            yaml.safe_load(text)
    except SyntaxError as err:
        return f'line {err.lineno}: {err.msg}'
    except Exception as err:  # json/toml/yaml errors carry their own position
        return str(err)[:400]
    return None


_JSONC_NAMES = re.compile(r'(^|/)(tsconfig[^/]*\.json|jsconfig[^/]*\.json|devcontainer\.json|\.devcontainer\.json|'
                          r'\.eslintrc\.json|\.vscode/[^/]+\.json|\.devcontainer/[^/]+\.json)$')


def is_jsonc(name: str) -> bool:
    """Files whose tools read JSON with comments and trailing commas (TypeScript, VS Code, Dev Containers, ESLint)."""
    return bool(_JSONC_NAMES.search(str(name).replace('\\', '/')))


def strip_jsonc(text: str) -> str:
    """JSON with comments → JSON: // and /* */ comments and trailing commas removed outside strings (positions of
    the remaining text keep their line numbers: comments become spaces, newlines stay)."""
    out, i, n, in_str = [], 0, len(text), False
    while i < n:
        c = text[i]
        if in_str:
            out.append(c)
            if c == '\\' and i + 1 < n:
                out.append(text[i + 1])
                i += 1
            elif c == '"':
                in_str = False
        elif c == '"':
            in_str = True
            out.append(c)
        elif text.startswith('//', i):
            end = text.find('\n', i)
            end = n if end < 0 else end
            out.append(' ' * (end - i))
            i = end
            continue
        elif text.startswith('/*', i):
            end = text.find('*/', i + 2)
            end = n if end < 0 else end + 2
            out.append(re.sub(r'[^\n]', ' ', text[i:end]))
            i = end
            continue
        else:
            out.append(c)
        i += 1
    plain, out, in_str = ''.join(out), [], False
    for i, c in enumerate(plain):  # trailing commas, again outside strings
        if in_str:
            in_str = not (c == '"' and not _escaped(plain, i))
        elif c == '"':
            in_str = True
        elif c == ',' and _CLOSING.match(plain, i + 1):
            c = ' '
        out.append(c)
    return ''.join(out)


_CLOSING = re.compile(r'\s*[}\]]')


def _escaped(text: str, i: int) -> bool:
    j = i
    while j > 0 and text[j - 1] == '\\':
        j -= 1
    return (i - j) % 2 == 1


def _note_syntax(full: Path, before: Optional[str] = None) -> str:
    """Syntax note after a write; a problem that the old content had already is named as such
    (Hermes lint delta: report what this edit introduced)."""
    problem = syntax_problem(full)
    if not problem:
        return ''
    if before and syntax_problem_text(before, full.suffix.lower(), str(full)):
        return f'\nNote: syntax error existed before this change: {problem}'
    return f'\nWARNING syntax error: {problem}'


def _is_binary(data: bytes) -> bool:
    return b'\0' in data[:8192] and data[:2] not in (b'\xff\xfe', b'\xfe\xff')


def _read_text(full: Path, rel: str) -> tuple[str, str]:
    """(text for display, encoding) of a file."""
    if full.is_dir():
        raise ToolError(f'path {rel!r} is a directory; allowed: file. Contents with glob(path={rel!r})')
    text, encoding = _decode_text(full.read_bytes(), rel)
    return shown(text).removeprefix(BOM), encoding


def file_text(path: Path) -> Optional[str]:
    """A file's text in its own encoding for kcode's own checks; None: no text file, or not readable."""
    try:
        return _read_text(path, path.name)[0]
    except (OSError, ToolError):
        return None


def _decode_text(data: bytes, rel: str) -> tuple[str, str]:
    """(text, encoding); every encoding goes back to the same bytes (textedit.encode_file)."""
    if _is_binary(data):
        raise ToolError(f'{rel!r} is a binary file ({len(data)} bytes); allowed: text files')
    return decode_file(data)


@dataclass
class TextFile:
    """A text file being edited: ``content`` has LF line ends and no byte order mark; saving gives both back, and the encoding."""
    path: Path
    rel: str
    original: 'FileState'
    content: str
    crlf: bool
    bom: str
    encoding: str

    @classmethod
    def load(cls, path: Path, rel: str, state: 'FileState') -> 'TextFile':
        text, encoding = _decode_text(state.data, rel)
        content, crlf = split_eol(text.removeprefix(BOM))
        return cls(path, rel, state, content, crlf, BOM if text.startswith(BOM) else '', encoding)

    def state(self, tool: str, content: str) -> 'FileState':
        try:
            return FileState(encode_file(self.bom + join_eol(content, self.crlf), self.encoding), self.original.mode)
        except UnicodeEncodeError as err:
            missing = ' '.join(sorted(set(err.object[err.start:err.end])))
            name = shlex.quote(self.rel)
            command = (f'iconv -f {"ISO-8859-1" if self.encoding == "latin-1" else self.encoding.upper()} -t UTF-8 {name} > {name}.new '
                       f'&& mv {name}.new {name}')
            raise ToolError(f'{tool}: {self.rel} is {self.encoding} encoded, which has no {missing!r}; nothing changed. '
                            f'Allowed: characters of that encoding, or, if the task wants it, convert the whole file first: '
                            f'shell(command={command!r})') from None


def split_eol(content: str) -> tuple[str, bool]:
    """(content with LF line ends, whether the file is purely CRLF). Models write LF; matching and
    replacing happen on LF text, the file keeps its CRLF (mixed files stay as they are)."""
    crlf = '\r\n' in content and content.count('\r\n') == content.count('\n')
    return (content.replace('\r\n', '\n') if crlf else content), crlf


def join_eol(text: str, crlf: bool) -> str:
    return text.replace('\r\n', '\n').replace('\n', '\r\n') if crlf else text


# Typographic variants a model (or a copied doc) writes instead of ASCII; from Hermes-Agent
# ``tools/fuzzy_match.py`` UNICODE_MAP (MIT).
UNICODE_MAP = {'\u201c': '"', '\u201d': '"', '\u201e': '"', '\u201a': "'", '\u2018': "'", '\u2019': "'", '\u2014': '--', '\u2013': '-',
               '\u2026': '...', '\u00a0': ' ', '\u2212': '-', '\u202f': ' ', '\u3000': ' ',
               **{chr(c): ' ' for c in range(0x2000, 0x200b)}}


_UNICODE_TABLE = str.maketrans(UNICODE_MAP)


def _unicode_ascii(text: str) -> str:
    return text if text.isascii() else text.translate(_UNICODE_TABLE)


def _match_lines(lines: list[str], target: list[str], norm=str.strip) -> list[tuple[int, int]]:
    """Windows of ``lines`` equal to ``target`` when each line is compared after ``norm`` (default: strip)."""
    want = [norm(l) for l in target]
    if not any(want):
        return []
    have, n = [norm(l) for l in lines], len(want)
    return [(i, i + n) for i in range(len(have) - n + 1) if have[i] == want[0] and have[i:i + n] == want]


def _typographic(line: str) -> str:
    return _unicode_ascii(line).strip()


def _closest(content: str, old: str, rel: str = '') -> str:
    lines = split_lines(content)
    want = split_lines(old.strip('\n'))
    n = max(1, len(want))
    if not lines:
        return ''
    if len(lines) > 20000:
        return (f' (closest-match hint skipped: file has {len(lines)} lines, above the 20000-line hint cap; '
                f'use search(pattern=...) to find the exact text)')
    matcher = difflib.SequenceMatcher(None, b='\n'.join(want), autojunk=False)
    rated = []
    for i in range(0, max(1, len(lines) - n + 1)):
        matcher.set_seq1('\n'.join(lines[i:i + n]))
        if matcher.real_quick_ratio() >= 0.4 and (ratio := matcher.quick_ratio()) >= 0.4:
            rated.append((ratio, -i))
    best, best_i = 0.0, 0
    for _, i in sorted(rated, reverse=True)[:5]:  # quick_ratio only counts characters: the order decides
        matcher.set_seq1('\n'.join(lines[-i:-i + n]))
        if (ratio := matcher.ratio()) > best:
            best, best_i = ratio, -i
    if best < 0.4:
        return ''
    preview = lines[best_i:best_i + n]
    rows = []
    for k, line in enumerate(preview[:15]):
        cut = line[:200] + ('…' if len(line) > 200 else '')
        rows.append(f'{best_i + k + 1:>5}| {cut}')
    excerpt = '\n'.join(rows)
    extra = ''
    if len(preview) > 15:
        extra += f' … (+{len(preview) - 15} more lines'
        extra += (f"; full match: read_file(path={rel!r}, offset={best_i + 1}))" if rel else ')')
    if len(preview) <= 15 and any(len(line) > 200 for line in preview):
        extra += (f" (lines cut at 200 chars; full lines: read_file(path={rel!r}, offset={best_i + 1}))"
                  if rel else ' (lines cut at 200 chars)')
    return f' Closest match from line {best_i + 1} (similarity {best:.2f}):\n{shown(excerpt)}{extra}'


def stored_head(ctx: 'ToolContext', header: str, text: str, label: str) -> str:
    """Inline when it fits; else the full text is stored and the head (whole lines) is shown with
    the exact read_output call for the rest (proven Hermes pattern: line-bounded cut + pointer)."""
    if len(text) + len(header) + 2 <= ctx.inline_chars:
        return f'{header}\n{text}'
    ident = ctx.store.put(text, label)
    ctx.facts.stored += 1
    room = max(ctx.inline_chars - len(header) - 400, 1000)
    head = text[:room]
    cut = head.rfind('\n')
    if cut > room // 2:
        head = head[:cut]
    shown = head.count('\n') + 1
    total = text.count('\n') + 1
    partial = len(text) > len(head) and text[len(head)] != '\n'  # the last shown line goes on
    if partial:
        col = len(head) - (head.rfind('\n') + 1) + 1
        nxt = f"read_output(id='{ident}', offset={shown}, col={col})"
    else:
        nxt = f"read_output(id='{ident}', offset={shown + 1}, limit=200)"
    return (f'{header}\n{head}\n…[truncated: {total - shown + (1 if partial else 0)} more lines; stored in full as '
            f'{ident}. Continue with {nxt}]')


# ---- handlers ----------------------------------------------------------------------------------
def t_read_file(ctx: ToolContext, a: dict) -> str:
    full = existing(ctx, a['path'], reading=True)
    rel = ctx.ws.rel(full)
    text, encoding = _read_text(full, rel)
    ctx.facts.known[rel] = file_hash(full)
    total = len(split_lines(text))
    offset, limit = a.get('offset', 1), a.get('limit', DEFAULT_READ_LIMIT)
    if total == 0:
        return f'{rel}: empty file'
    if offset > total:
        raise ToolError(f'read_file: offset got {offset}; allowed: 1–{total} ({rel} has {total} lines)')
    key, digest = (rel, offset, limit), file_hash(full)
    known = ctx.reads.get(key)
    if known and known[0] == digest:
        return f'{known[2]}: unchanged since step {known[1]}, that answer is above in the history.'
    ctx.reread = ctx.read_seen.get(key) == digest  # P3 measurement: the same content again (left the context)
    ctx.read_seen[key] = digest
    page, first, last, _ = page_lines(text, offset, limit, ctx.inline_chars - 400, line_overhead=7,
                                      rest=f"; rest via shell: sed -n '{{line}}p' {_shq(rel)} | cut -c{{col}}-")
    rows = [(f'{first + i:>5}| {line}', first + i) for i, line in enumerate(page.split('\n'))
            if '[line shortened' not in line]
    numbered = '\n'.join(f'{first + i:>5}| {line}' for i, line in enumerate(page.split('\n')))
    head = f'{rel} lines {first}–{last} of {total}'
    ctx.read_candidate = (key, digest, head, rel, digest, rows)
    if not ctx.defer_reads:  # direct handler call: this page is the final text
        runs: list[list[int]] = []
        for _row, number in rows:
            if runs and number == runs[-1][1] + 1:
                runs[-1][1] = number
            else:
                runs.append([number, number])
        for start, end in runs:
            ctx.read_register.record(rel, digest, start, end)
    if total >= REWRITE_MIN_LINES and not ctx.edit_hint_shown:
        from .prompt import EDIT_HINT  # P2: said before a change of a long file, not only after a rewrite
        ctx.edit_hint_shown = True
        head += ' ' + EDIT_HINT
    if encoding != 'utf-8':
        head += f' (note: file is not UTF-8 but {encoding}; edits keep that encoding)'
    elif '\ufffd' in page:
        head += ' (note: some bytes are not UTF-8, shown as \ufffd; edits of other lines leave them as they are)'
    if not (ctx.ws.repo / a['path'].strip()).exists() and full.is_relative_to(ctx.ws.repo):
        head += f' (for {a["path"]!r}, which does not exist)'
    more = total - last
    tail = f'\n… {more} more lines: read_file(path={rel!r}, offset={last + 1})' if more > 0 else ''
    return f'{head}\n{numbered}{tail}'


def t_write_file(ctx: ToolContext, a: dict) -> str:
    full = ctx.ws.resolve(a['path'])
    rel = ctx.ws.rel(full)
    if full.is_dir():
        raise ToolError(f'path {rel!r} is a directory; allowed: file path')
    original = file_state(full)
    existed = original is not None
    before, encoding = '', 'utf-8'
    if original:
        before, encoding = ((original.data.decode('utf-8', 'replace'), 'utf-8') if _is_binary(original.data)
                            else decode_file(original.data))
    guard = ''
    if existed and ctx.cfg.write_guard and ctx.facts.known.get(rel) != file_hash(full):
        # Never a refusal (it would only cost a step): the unknown content is kept as a stored
        # output, and the model is told to check what it replaced.
        why = 'changed since you read it (by the human?)' if rel in ctx.facts.known else 'not read in this run'
        ident = ctx.store.put(shown(before), f'previous content of {rel}')
        ctx.facts.stored += 1
        guard = (f'\nNote: {rel} was {why}; the previous content is stored as {ident} '
                 f"(read_output(id='{ident}')) – check the diff below that nothing important was lost.")
    sent = len(a['content'])
    a = {**a, 'content': _plain_content(rel, a['content'], notes := [])}
    content = a['content']
    if before and '\r' not in content and split_eol(before)[1]:
        content = join_eol(content, True)  # an existing CRLF file stays CRLF
    if before.startswith(BOM) and not content.startswith(BOM):
        content = BOM + content
        notes.append('its byte order mark was kept')
    old = split_eol(before)[0]
    try:
        data = encode_file(content, encoding)
        if encoding != 'utf-8':
            notes.append(f'its encoding {encoding} was kept')
    except UnicodeEncodeError:
        data = content.encode()
        notes.append(f'the file was {encoding} encoded, the new content has characters that encoding lacks: it is UTF-8 now')
    folder = next((ctx.ws.rel(p) for p in reversed(full.parents) if not p.exists()), '')
    if folder:
        notes.append(f'new directory {folder}/')
    guard += f'\nNote: {"; ".join(notes)}.' if notes else ''
    after = FileState(data, original.mode if original else None)
    changes = commit(ctx, 'write_file', [Mutation(full, rel, original, after, sent)])
    facts = edit_facts(ctx, rel, old, a['content'])
    if not existed:
        # H2: a new file is not echoed back (the model just wrote it): its size, syntax and outline.
        return f'{new_file_summary(rel, a["content"], full)}{guard}{facts}{changes.warning}'
    kind = 'changed' if before else 'created'
    hint = rewrite_hint(rel, old, changes[rel], advice=not ctx.rewrite_hint_shown)
    if hint and not ctx.rewrite_hint_shown:
        ctx.rewrite_hint_shown = True
    return (f'{rel} {kind} ({len(a["content"])} characters).{guard}{_note_syntax(full, before)}'
            f'{hint}{facts}\n{rewrite_diff(ctx, rel, old, a["content"])}{changes.warning}')


PROSE = ('.md', '.mdx', '.markdown', '.rst', '.txt', '.adoc', '.log')  # code fences and numbered lines may belong there


def _plain_content(rel: str, content: str, notes: list) -> str:
    """The content without what a model put around it: a code fence, the line numbers of read_file."""
    if not rel.lower().endswith(PROSE):
        if (m := _FENCED.fullmatch(content)) and '```' not in m.group(1):
            content = m.group(1) + '\n'
            notes.append('written without the code fence around the content')
        if content.count('\n') and (plain := strip_line_numbers(content, strict=True)) is not None:
            content = plain
            notes.append('written without the line number prefixes')
    if '\n' not in content.strip() and content.count('\\n') > 1:
        notes.append(f'the content is one line with {content.count(chr(92) + "n")}× the two characters \\n – if line breaks were '
                     'meant, write the file again with real ones')
    return content


# P3: a rewritten existing file is not echoed back whole either (the model just wrote it): a diff up to this many
# lines comes as it is, a larger one as its overview (files, +/−, hunks) with the call that shows it.
REWRITE_DIFF_LINES = 60


def rewrite_diff(ctx: ToolContext, rel: str, before: str, after: str) -> str:
    diff = _diff(rel, before, after)
    if diff.count('\n') < REWRITE_DIFF_LINES:
        return diff
    ident = ctx.store.put(diff, f'diff of this call for {rel}')
    ctx.facts.stored += 1
    return (diff_overview(diff).split('\n', 1)[1]
            + f"\n(Full diff of this call: read_output(id={ident!r}))")


@dataclass(frozen=True)
class FileState:
    data: bytes
    mode: Optional[int]  # None only for a new file, whose create mode follows umask


def file_state(path: Path) -> Optional[FileState]:
    # The workspace already resolved the path. Detect a replacement by a symlink.
    if path.resolve() != path:
        raise ToolError(f'{path}: path changed during planning.')
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        with os.fdopen(fd, 'rb') as stream:
            mode = os.fstat(stream.fileno()).st_mode
            if not stat.S_ISREG(mode):
                raise ToolError(f'{path}: a regular file is expected')
            return FileState(stream.read(), stat.S_IMODE(mode))
    except FileNotFoundError:
        return None


def edit_state(path: Path, rel: str) -> FileState:
    original = file_state(path)
    if original is None:
        raise ToolError(f'{rel}: file does not exist.')
    return original


@dataclass
class Mutation:
    path: Path
    rel: str
    before: Optional[FileState]
    after: Optional[FileState]
    sent: int = 0


def _changed_lines(before: str, after: str) -> tuple[int, int, int]:
    ops = difflib.SequenceMatcher(None, split_lines(before), split_lines(after)).get_opcodes()
    added = removed = changed = 0
    for tag, i1, i2, j1, j2 in ops:
        if tag != 'equal':
            added += j2 - j1
            removed += i2 - i1
            changed += max(i2 - i1, j2 - j1)
    return added, removed, changed


def _stage(path: Path, state: FileState) -> FileState:
    with path.open('xb') as stream:
        stream.write(state.data)
        stream.flush()
        if state.mode is not None:
            os.fchmod(stream.fileno(), state.mode)
        return FileState(state.data, stat.S_IMODE(os.fstat(stream.fileno()).st_mode))


def commit(ctx: ToolContext, tool: str, plan: list[Mutation]) -> dict[str, int]:
    """Stage final contents and backups before checking and committing each path."""
    staging: list[Path] = []
    directories: list[Path] = []
    staged = []
    applied = []
    failed = []
    cleanup = []
    error = None
    interruption = None
    preserved = set()

    class Changes(dict):
        warning = ''

    changes = Changes()
    known_before = dict(ctx.facts.known)
    mutations_before = len(ctx.mutations)

    def check(m):
        if file_state(m.path) != m.before:
            raise ToolError('original state changed since planning')

    try:
        for m in plan:
            if m.path.resolve() != m.path:
                raise ToolError('path changed during planning')
            if m.before == m.after:
                continue
            missing = []
            for parent in m.path.parents:
                if parent.exists():
                    break
                missing.append(parent)
            for parent in reversed(missing):
                try:
                    parent.mkdir()
                except FileExistsError:
                    continue
                directories.append(parent)
            work = Path(tempfile.mkdtemp(prefix='.kcode-', dir=m.path.parent))
            staging.append(work)
            written = _stage(work / 'after', m.after) if m.after is not None else None
            if m.before is not None:
                _stage(work / 'before', m.before)
            staged.append((m, work, written))
        for m in plan:
            check(m)
        with _sigint_deferred():  # Ctrl-C between a replace and its record would hide the path from the rollback
            for m, work, written in staged:
                check(m)
                if written is None:
                    m.path.unlink()
                else:
                    os.replace(work / 'after', m.path)
                applied.append((m, work, written))
        for m in plan:
            if m.before is None and m.after is None:
                continue
            if m.before != m.after:
                ctx.read_register.invalidate(m.rel)
            if m.after is None:
                ctx.facts.known.pop(m.rel, None)
            else:
                ctx.facts.known[m.rel] = hashlib.sha1(m.after.data).hexdigest()
            before, after = (state.data.decode('utf-8', 'replace') if state else '' for state in (m.before, m.after))
            added, removed, changes[m.rel] = _changed_lines(before, after)
            ctx.mutations.append({'tool': tool, 'path': m.rel, 'kind': 'deleted' if m.after is None else
                                  ('existing' if m.before is not None else 'new'), 'sent_chars': m.sent,
                                  'added': added, 'removed': removed})
        if ctx.journal is not None:
            for m, _work, written in applied:
                ctx.journal(m.path, m.before, written)
    except BaseException as err:
        ctx.facts.known.clear()
        ctx.facts.known.update(known_before)
        del ctx.mutations[mutations_before:]
        if not isinstance(err, (OSError, ToolError)):
            interruption = err
        error = f'{tool}: write failed ({err or type(err).__name__})'
        # What is applied is read from the files, not only from the list: an interrupt (TUI: an asynchronous
        # one) right after a replace/unlink and before its record leaves that path in its planned state.
        recorded = {id(entry[0]) for entry in applied}
        for m, work, written in staged:
            if id(m) in recorded:
                continue
            try:
                now = file_state(m.path)
            except (OSError, ToolError):
                continue
            if (written is None and now is None and m.before is not None) or (written is not None and now == written):
                applied.append((m, work, written))
        preserved.update(work for _, work, _ in applied)  # every backup stays until its path is restored
        for entry, work, written in reversed(applied):
            try:
                if file_state(entry.path) != written:
                    raise ToolError('path changed after writing')
                if entry.before is None:
                    entry.path.unlink()
                else:
                    os.replace(work / 'before', entry.path)
                preserved.discard(work)
            except BaseException as rollback_error:  # also a second Ctrl-C: the backup stays, named below
                if not isinstance(rollback_error, (OSError, ToolError)) and interruption is None:
                    interruption = rollback_error
                failed.append(f'{entry.rel} ({rollback_error or type(rollback_error).__name__}; backup: {work / "before"})')
    finally:
        for work in reversed(staging):
            if work in preserved:
                continue
            try:
                shutil.rmtree(work)
            except OSError as err:
                cleanup.append(f'{work} ({err})')
        if error:
            for parent in reversed(directories):
                try:
                    parent.rmdir()
                except OSError as err:
                    cleanup.append(f'{parent} ({err})')
    if error:
        message = error
        if failed:
            message += '; partial rollback, not restored: ' + ', '.join(failed) + '.'
        else:
            message += '; all changes of this call rolled back.' if applied else '; nothing written.'
        if cleanup:
            message += ' Cleanup failed: ' + ', '.join(cleanup) + '.'
        if interruption is not None:
            interruption.add_note(message)
            raise interruption
        raise ToolError(message)

    if cleanup:
        changes.warning = '\nWarning: cleanup failed: ' + ', '.join(cleanup) + '.'
    return changes


class _sigint_deferred:
    """In the main thread, SIGINT waits until the block is done (it is delivered right after); elsewhere a no-op."""

    def __enter__(self):
        import signal
        import threading
        self.old = None
        if threading.current_thread() is threading.main_thread() and hasattr(signal, 'pthread_sigmask'):
            self.old = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGINT})
        return self

    def __exit__(self, *exc):
        if self.old is not None:
            import signal
            signal.pthread_sigmask(signal.SIG_SETMASK, self.old)
        return False


SYNTAX_CHECKED = ('.py', '.pyi', '.json', '.toml', '.sh', '.bash')


def new_file_summary(rel: str, content: str, full: Path) -> str:
    """'new, 120 lines, syntax ok' plus the outline of the new file (H2; read_file shows the content)."""
    from .codetools import outline_entries
    lines = len(split_lines(content))
    problem = syntax_problem(full)
    suffix = full.suffix.lower()
    checked = suffix in SYNTAX_CHECKED or (suffix in ('.yaml', '.yml') and _has_yaml())
    syntax = f', WARNING syntax error: {problem}' if problem else (', syntax ok' if checked else '')
    entries, _method = outline_entries(content, suffix)
    outline = ('\nOutline (line[-end] symbol):\n' + '\n'.join(entries)) if entries else ''
    return f'{rel} created: {lines} lines, {len(content)} characters{syntax}.{outline}'


def _has_yaml() -> bool:
    import importlib.util
    return importlib.util.find_spec('yaml') is not None


def edit_facts(ctx: 'ToolContext', rel: str, before: str, after: Optional[str]) -> str:
    """H5: what the edit introduced according to the AST (and ruff), '' when nothing."""
    from .facts import edit_facts as facts
    return facts(rel, before, after, ctx.ws.repo, ctx.ws.confine)


REWRITE_MIN_LINES = 30   # a file this long rewritten for a small change gets the edit hint
REWRITE_SHARE = 0.4      # "small": at most this share of its lines changed


def rewrite_hint(rel: str, before: str, changed: int, advice: bool = True) -> str:
    """An existing file rewritten as a whole although only a part changed: name the numbers (feedback, never a
    refusal; the advice itself is said before, at the first read of a long file: prompt.EDIT_HINT)."""
    old = split_lines(before)
    if len(old) < REWRITE_MIN_LINES:
        return ''
    if not changed or changed > len(old) * REWRITE_SHARE:
        return ''
    from .prompt import REWRITE_FACT, REWRITE_NUMBERS
    return (REWRITE_FACT if advice else REWRITE_NUMBERS).format(rel=rel, lines=len(old), changed=changed)


INDENT_NOTE = 'matched with different whitespace/indentation; indentation adjusted'


def apply_edit(content: str, old: str, new: str, replace_all: bool, rel: str, tool: str = 'edit_file') -> tuple[str, str]:
    """``new`` instead of ``old``; returns (updated, note) or raises ToolError with the exact text to use.

    Exact text first; then old_string without copied line numbers; then line by line up to blanks and typographic
    characters, where unchanged lines keep the file's text and the indentation is translated (textedit)."""
    if not old:
        raise ToolError(f'{tool}: old_string got ""; allowed: existing text (for new files write_file)')
    starts = [m.start() for m in re.finditer(re.escape(old), content)]
    if old == new:  # nothing to change: a success without a write, as long as the text is there
        lines, target = split_lines(content), split_lines(old.strip('\n'))
        if starts or _match_lines(lines, target) or _match_lines(lines, target, _typographic):
            return content, ' (old_string and new_string equal: nothing to change)'
        raise ToolError(f'{tool}: old_string not found in {rel} (old_string and new_string are equal).'
                        f'{_closest(content, old, rel)}')
    plain = strip_line_numbers(old)
    if not starts and plain is not None:
        numbered = has_numbered_lines(content)
        if (plain := strip_line_numbers(old, strict=numbered)) is not None and plain.strip():
            updated, note = apply_edit(content, plain, strip_some_line_numbers(new, strict=numbered), replace_all, rel, tool)
            return updated, ' (line number prefixes removed)' + note
    if plain is None and (unnumbered := strip_line_numbers(new, strict=True)) is not None:
        updated, note = apply_edit(content, old, unnumbered, replace_all, rel, tool)
        return updated, ' (line number prefixes removed from new_string)' + note
    if not starts:
        return _edit_quoted(content, old, new, replace_all, rel, tool)
    if len(starts) > 1 and not replace_all:
        first = [content.count('\n', 0, start) for start in starts]
        where = ', '.join(str(n + 1) for n in first[:20]) + (
            f' (+{len(first) - 20} more lines; read_file(path={rel!r}, offset=...) lists them)' if len(first) > 20 else '')
        raise ToolError(f'{tool}: old_string occurs {len(starts)}× (lines {where}); nothing changed. Matches (line before, match, '
                        f'line after):\n{hit_excerpts(content, first, old.count(chr(10)) + 1, rel)}\n'
                        'Allowed: extend old_string by a neighbouring line that occurs only at the intended place '
                        '(keep it short), or replace_all=true')
    if '\n' in new.strip('\n') and '\n' not in old.strip('\n') and old[0] in ' \t' and old.strip() \
            and any(content[start - 1:start] in (' ', '\t') for start in starts if start) \
            and _match_lines(split_lines(content), [old.strip('\n')]):
        return _edit_quoted(content, old, new, replace_all, rel, tool)  # a line with a part of its indentation only
    note = _inside_words(content, old, starts, replace_all, rel, tool)
    if old.endswith('\n') and new and new[-1] not in '\n \t':  # else the next line would hang on the new text
        new += '\n'
        note += ' (the line break at the end of old_string kept; to join lines, quote both in old_string)'
    out, done, shown_indent = [], 0, False
    for start in starts:
        begin, text, line, stop = start, new, content.rfind('\n', 0, start) + 1, start + len(old)
        lead, rest = content[line:start], content[stop:].partition('\n')[0]
        if not new and old.endswith('\n') and not lead.strip(' \t'):
            begin = max(line, done)  # a deleted line goes with its indentation, not the next line's
        elif (kept := _next_line_indent(lead, old, new, rest)) is not None and line >= done:
            begin, text = line, kept + new.lstrip(' \t')
        elif (lead and not lead.strip(' \t') and old[0] not in ' \t\n' and new.startswith(lead) and new.strip() != old.strip()
              and line >= done):
            begin, shown_indent = line, True  # only new_string has the indentation of the file: not a second time
        end = content.find('\n', start)
        if '\n' in new and end > 0 and content[end - 1] == '\r':  # a CRLF line in a file with mixed line ends
            text = new.replace('\n', '\r\n')
        out += [content[done:begin], text]
        done = stop
    text = ''.join(out) + content[done:]
    if shown_indent:
        note += f' ({INDENT_NOTE})'
    elif '\n' in new.rstrip('\n') and '\r' not in content and old[0] not in ' \t\n':
        text, more = _below_unindented(content, text, starts, old, new, rel, tool)
        note += more
    return text, note


def _next_line_indent(lead: str, old: str, new: str, rest: str) -> Optional[str]:
    """``old`` begins behind the indentation ``lead`` of its first line and ``new`` with a later line of ``old`` that stands
    further left ("return x\\ndef g():" without the return): the indentation of that line, not ``lead``. A line that
    ends up empty has none; one that goes on behind the quote (``rest``) keeps its own."""
    first, *later = old.split('\n')
    head = new.split('\n', 1)[0].strip()
    if not lead or lead.strip(' \t') or head == first.strip():
        return None
    if head:
        kept = next((indent_of(line) for line in later if line.strip() == head), lead)
    else:
        kept = lead if rest.strip() and '\n' not in new else ''
    return kept if len(kept) < len(lead) else None


_TOP_LEVEL = re.compile(r'(?:async def|def|class) \w|@\w|if __name__\b')


def _below_unindented(content: str, text: str, starts: list[int], old: str, new: str, rel: str, tool: str) -> tuple[str, str]:
    """``old`` quoted from the first letter on, without the indentation its line has in the file: do the lines after the
    first of ``new`` lack it too? In Python and YAML the only valid reading counts, and a call with two is refused;
    in other files the text is taken as written (``text``)."""
    suffix = Path(rel).suffix.lower()
    leads = [content[content.rfind('\n', 0, start) + 1:start] for start in starts]
    leads = ['' if lead.strip(' \t') else lead for lead in leads]
    if suffix not in ('.py', '.pyi', '.yaml', '.yml') or not any(leads):
        return text, ''
    first, *rest = new.split('\n')
    out, done = [], 0
    for start, lead in zip(starts, leads):
        out += [content[done:start], '\n'.join([first, *(lead + line if line.strip() else line for line in rest)])]
        done = start + len(old)
    moved = ''.join(out) + content[done:]
    if (suffix.startswith('.py') or _has_yaml()) and not syntax_problem_text(content, suffix, rel):
        if syntax_problem_text(moved, suffix, rel):
            return text, ''
        if syntax_problem_text(text, suffix, rel):
            return moved, f' ({INDENT_NOTE})'
    lead = max(leads, key=len)
    if '\n' in old.strip('\n') or not any(line.strip() and len(indent_of(line)) < len(lead) for line in rest):
        return text, ''  # the quote's own further lines, or the new ones, show the file's indentation
    lines, at = content.split('\n'), content.count('\n', 0, starts[leads.index(lead)])
    if suffix.startswith('.py') and _same_program(text, moved):  # inside brackets: only the look differs
        return moved, f' ({INDENT_NOTE})'
    following = next(line for line in rest if line.strip())
    if suffix.startswith('.py') and not rest[0].strip() and _TOP_LEVEL.match(following) and not _in_class(lines, at):
        return text, ''  # a new function below this one
    raise ToolError(f'{tool}: old_string is quoted without the indentation it has in line {at + 1} of {rel}, so the level of the new '
                    f'lines is not clear; nothing changed. {_exact_lines([lines[at]])}')


def _same_program(a: str, b: str) -> bool:
    try:
        return ast.dump(ast.parse(shown(a))) == ast.dump(ast.parse(shown(b)))
    except (SyntaxError, ValueError):
        return False


def _in_class(lines: list[str], at: int) -> bool:
    depth = len(indent_of(lines[at]))
    for line in reversed(lines[:at]):
        if line.strip() and len(indent_of(line)) < depth:
            depth = len(indent_of(line))
            if line.lstrip().startswith('class '):
                return True
    return False


def _inside_words(content: str, old: str, starts: list[int], replace_all: bool, rel: str, tool: str) -> str:
    """The match lies inside a longer number ("80" in 8080): refused; inside a longer word: said."""
    cut = cut_words(content, old, starts)
    if not cut:
        return ''
    start, end = cut[0][0], cut[0][0] + len(old)
    if not replace_all and (content[max(start - 1, 0):start].isdigit() and old[0].isdigit()
                            or content[end:end + 1].isdigit() and old[-1].isdigit()):
        line = content.count('\n', 0, cut[0][0]) + 1
        raise ToolError(f'{tool}: old_string occurs in {rel} only as a part of {cut[0][1]!r} (line {line}); nothing changed. '
                        f'Allowed: old_string with the whole number:\n{split_lines(content)[line - 1]}')
    places = ', '.join(f'line {content.count(chr(10), 0, start) + 1} {word!r}' for start, word in cut[:8])
    return (f' (note: {len(cut)} of {len(starts)} replaced place(s) lie inside a longer word: {places}'
            + (' …' if len(cut) > 8 else '') + ' – check that they were meant)')


def _edit_quoted(content: str, old: str, new: str, replace_all: bool, rel: str, tool: str) -> tuple[str, str]:
    """``old`` does not occur verbatim: compare whole lines up to blanks, then up to typographic characters."""
    lines, ended = content.split('\n'), content.endswith('\n')
    if ended:
        lines.pop()
    target, fresh = old.split('\n'), new.split('\n') if new else []

    def blank(part: list[str]) -> int:
        return sum(not line.strip() for line in part)
    if len(target) > 1 and not target[-1].strip():  # behind the line break at the end: no line of its own, nor in the new text
        target.pop()
        if fresh and not fresh[-1].strip():
            fresh.pop()
    elif len(fresh) > 1 and not fresh[-1].strip() and blank(target) < blank(fresh):  # else a blank line of the quote stays
        fresh.pop()
    elif not new:
        fresh = ['']

    def find() -> tuple[list, str]:
        for norm, note in ((str.strip, f' ({INDENT_NOTE})'),
                           (_typographic, ' (matched only after normalizing typographic characters like “” –; changed lines '
                                          'have the characters of new_string; indentation adjusted)')):
            if hits := _match_lines(lines, target, norm):
                return hits, note
        return [], ''
    windows, note = find()
    if not windows:  # blank lines around the quoted text that the file does not have there
        for at in (0, -1):
            while target and not target[at].strip():
                target.pop(at)
                if fresh and not fresh[at].strip():
                    fresh.pop(at)
        windows, note = find()
    if not windows:
        done = new.strip('\n')
        at = content.find(done) if len(done.strip()) >= 8 else -1
        applied = (f' new_string already stands in line {content.count(chr(10), 0, at) + 1}: if this edit was made before, '
                   'nothing is left to do.' if at >= 0 else '')
        raise ToolError(f'{tool}: old_string not found in {rel}.{applied}{_closest(content, old, rel)}\n'
                        f'Copy the text exactly from read_file (without the line number prefix).')
    if len(windows) > 1 and not replace_all:
        where = ', '.join(str(s + 1) for s, _ in windows[:8])
        raise ToolError(f'{tool}: old_string matches only with different whitespace, and then {len(windows)}× (lines {where}); '
                        f'nothing changed. Matches:\n{hit_excerpts(content, [s for s, _ in windows], len(target), rel)}\n'
                        'Allowed: a unique, exact old_string (extend it by a neighbouring line)')
    updated, unit = list(lines), indent_unit(lines)
    for start, end in reversed(windows):
        block = replace_lines(lines[start:end], target, fresh, unit)
        if block is None:
            raise ToolError(f'{tool}: old_string matches lines {start + 1}–{end} of {rel} only without their indentation, and '
                            f'where the changed lines belong is not clear from it; nothing changed. '
                            + _exact_lines(lines[start:end]))
        updated[start:end] = block
    text = '\n'.join(updated) + ('\n' if ended and updated else '')
    suffix = Path(rel).suffix.lower()
    if (problem := syntax_problem_text(text, suffix, rel)) and not syntax_problem_text(content, suffix, rel):
        start, end = windows[0]
        raise ToolError(f'{tool}: old_string matches lines {start + 1}–{end} of {rel} only with different whitespace, and with '
                        f'the adjusted new_string the file has a syntax error ({problem}); nothing changed. '
                        + _exact_lines(lines[start:end]))
    return text, note


def _exact_lines(lines: list[str]) -> str:
    return ('Repeat with exactly this text as old_string and new_string indented the same way:\n'
            + shown('\n'.join(line.rstrip('\r') for line in lines)))


HITS_SHOWN = 5


def hit_excerpts(content: str, starts: list[int], span: int, rel: str = '') -> str:
    """The places of a repeated old_string with a neighbour line each side (0-based start lines), so a short
    unique anchor can be picked without reading the file again."""
    lines = split_lines(shown(content))
    out = []
    cut_any = False
    for start in starts[:HITS_SHOWN]:
        rows = range(max(start - 1, 0), min(start + span + 1, len(lines)))
        rendered = []
        for n in rows:
            line = lines[n]
            if len(line) > 160:
                cut_any = True
            rendered.append(f'{n + 1:>5}{"*" if start <= n < start + span else " "}| '
                            + line[:160] + ('…' if len(line) > 160 else ''))
        out.append('\n'.join(rendered))
    more = ''
    if len(starts) > HITS_SHOWN:
        listed = starts[HITS_SHOWN:HITS_SHOWN + 20]
        rest = len(starts) - HITS_SHOWN
        more = f'\n… {rest} more (lines {", ".join(str(s + 1) for s in listed)}'
        if rest > len(listed):
            more += f', … +{rest - len(listed)} more'
        more += ')'
    if cut_any:
        more += (f'\n(lines cut at 160 chars; full lines: read_file(path={rel!r}, offset=<line>))'
                 if rel else '\n(lines cut at 160 chars)')
    return '\n  --\n'.join(out) + more


def _lf(text: str) -> str:
    return text.replace('\r\n', '\n')


def existing(ctx: ToolContext, path: str, reading: bool = False) -> Path:
    """An existing path of a tool call; a missing one is refused with the path that was probably meant. ``reading``:
    a foreign beginning (the repository's own name, "a/" of a diff, a container's root), backslashes or a line number
    behind the path are read as that path – only for tools that change nothing (the permission rules see the call's path)."""
    try:
        return ctx.ws.resolve(path, must_exist=True)
    except PathError as err:
        text = re.sub(r'(?<=\w)(:\d+)+$', '', path.strip().replace('\\', '/'))
        parts = [p for p in text.split('/') if p not in ('', '.')]
        if re.fullmatch(r'[Tt]\d+', text) and text.upper() in ctx.store.ids():
            raise ToolError(f'{text!r} is no file but the id of a stored output: read_output(id={text.upper()!r})') from None
        if not parts or '..' in parts or os.path.exists(os.path.expanduser(path.strip())):
            raise
        foreign = len(parts) - 1 if text.startswith('/') else int(parts[0] in (ctx.ws.repo.name, 'a', 'b') and len(parts) > 1)
        hit = next((t for i in range(len(parts)) if (ctx.ws.repo / (t := '/'.join(parts[i:]))).exists()
                    and (i <= foreign or len(parts) - i > 1)), '')
        if hit and reading and len(parts) - hit.count('/') - 1 <= foreign:
            return ctx.ws.resolve(hit, must_exist=True)
        near = [hit] if hit else _nearest_files(ctx, parts[-1])
        if not near:
            raise
        raise ToolError(f'{str(err).split(" Find existing")[0]} Did you mean ' + ' or '.join(f'path={f!r}' for f in near) + '?') from None


def _nearest_files(ctx: ToolContext, name: str) -> list[str]:
    """Files of the repository with this name (any case), else with the most similar names."""
    from .codetools import repo_files
    by_name: dict[str, list[str]] = {}
    for rel in repo_files(ctx):
        by_name.setdefault(rel.rsplit('/', 1)[-1].lower(), []).append(rel)
    names = [name.lower()] if name.lower() in by_name else difflib.get_close_matches(name.lower(), by_name, n=3, cutoff=0.7)
    return [rel for n in names for rel in by_name[n]][:4]


def t_edit_file(ctx: ToolContext, a: dict) -> str:
    planned = ctx.ws.resolve(a['path'])
    if not a['old_string'] and a['new_string'] and (not planned.exists() or planned.is_file() and not planned.stat().st_size):
        return t_write_file(ctx, {'path': a['path'], 'content': a['new_string']})  # nothing to replace: a new file is meant
    full = existing(ctx, a['path'])
    rel = ctx.ws.rel(full)
    file = TextFile.load(full, rel, edit_state(full, rel))
    updated, note = apply_edit(file.content, _lf(a['old_string']), _lf(a['new_string']), bool(a.get('replace_all')), rel)
    if updated == file.content:
        return f'{rel} unchanged{note}.'
    return save_edit(ctx, 'edit_file', file, updated, len(a['old_string']) + len(a['new_string']), f'{rel} changed{note}.')


def save_edit(ctx: ToolContext, tool: str, file: TextFile, updated: str, sent: int, head: str) -> str:
    """Write an edited file; the answer: ``head``, syntax, facts and the diff."""
    changes = commit(ctx, tool, [Mutation(file.path, file.rel, file.original, file.state(tool, updated), sent)])
    kept = f' ({file.encoding} kept)' if file.encoding != 'utf-8' else ''
    return (f'{head}{kept}{_note_syntax(file.path, file.content)}{edit_facts(ctx, file.rel, file.content, updated)}\n'
            f'{_diff(file.rel, file.content, updated, brief=True)}{changes.warning}')


def t_symbol(ctx: ToolContext, a: dict, root: Path) -> str:
    """search with symbol=NAME: where a name is defined and where it is used (no context blocks)."""
    from .codetools import symbol_rows
    asked = a['symbol'].strip()
    name = re.split(r'\.|::|->|#', asked.removesuffix('()'))[-1]  # Invoice.total, shop::Cart, total(): the last name
    if not re.fullmatch(r'[A-Za-z_$][\w$]*', name):
        raise ToolError(f'search: symbol got {asked!r}; allowed: an identifier (e.g. "parse_row", "Invoice"), '
                        'for text/regex pattern=')
    defs, refs, method = symbol_rows(ctx, root, name, a.get('glob') or '')
    if not defs and not refs:
        return f'Symbol {name!r}: 0 hits under {ctx.ws.rel(root)}'
    rows = ([f'definition {d}' for d in defs] + [f'reference {r}' for r in refs])
    offset, limit = a.get('offset', 1), a.get('limit', 100)
    if offset > len(rows):
        raise ToolError(f'search: offset got {offset}; allowed: 1–{len(rows)}')
    page = rows[offset - 1: offset - 1 + limit]
    more = len(rows) - (offset - 1 + len(page))
    nxt = _call('search', a, ('symbol', 'path', 'glob', 'limit'), offset=offset + len(page))
    return (f'Symbol {name!r}{f" (of {asked})" if asked != name else ""}: {len(defs)} definitions, {len(refs)} references ({method}); entries '
            f'{offset}–{offset + len(page) - 1} of {len(rows)}:\n' + '\n'.join(page)
            + (f'\n… {more} more: {nxt}' if more > 0 else ''))


def t_search(ctx: ToolContext, a: dict) -> str:
    root = existing(ctx, a.get('path', '.'), reading=True)
    if a.get('symbol'):
        return t_symbol(ctx, a, root)
    if not a.get('pattern'):
        raise ToolError('search: pattern or symbol missing; pattern = regex/text, symbol = name of a function/class/'
                        'variable (definitions and references)')
    pattern = a['pattern']
    offset, limit = a.get('offset', 1), a.get('limit', SEARCH_LIMIT)
    fixed = bool(a.get('fixed'))
    hits, warning, bad = _hits(ctx, root, a, pattern, fixed)
    note = ''
    if bad:  # "def total(" is no regex: the text itself is meant
        note = f' [no valid regular expression ({bad}): searched as literal text]'
        a = {**a, 'fixed': True}
        hits, warning, _ = _hits(ctx, root, a, pattern, True)
    elif not hits and not fixed and r'\|' in pattern:  # grep's alternation
        other = pattern.replace(r'\|', '|')
        if (found := _hits(ctx, root, a, other, False))[0]:
            hits, warning, _ = found
            note = f' [0 hits for {pattern!r}; searched {other!r}, alternatives are written with | here]'
            a = {**a, 'pattern': other}
    if not hits and not fixed and not bad and re.search(r'[$^*+?()\[\]{}|.\\]', pattern):
        if (found := _hits(ctx, root, a, pattern, True))[0]:
            hits, warning, _ = found
            note = ' [0 hits as a regular expression: searched as literal text]'
            a = {**a, 'fixed': True}
    total = len(hits)
    if total == 0:
        return (f'No hits for {pattern!r} under {ctx.ws.rel(root)}' + (f' in files {a["glob"]!r}' if a.get('glob') else '')
                + f'{note} (files excluded by .gitignore are not searched){warning}')
    if offset > total:
        raise ToolError(f'search: offset got {offset}; allowed: 1–{total}')
    page = hits[offset - 1: offset - 1 + limit]
    more = total - (offset - 1 + len(page))
    nxt = _call('search', a, ('pattern', 'path', 'glob', 'ignore_case', 'fixed', 'limit'), offset=offset + len(page))
    tail = f'\n… {more} more: {nxt}' if more > 0 else ''
    cut_note = ('\n(long lines cut at 300 characters; full line: read_file(path=..., offset=<line>) at that '
                'file:line)' if any(hit.endswith(_CUT) for hit in page) else '')
    return (f'Hits {offset}–{offset + len(page) - 1} of {total} (file:line:text){note}:\n' + '\n'.join(page)
            + tail + warning + cut_note)


_CUT = ' …[cut]'


def _globs(value: str) -> list[str]:
    """The file filters of ``glob``: "*.py,*.js" as two, "./src/*.py" without the dot."""
    parts = re.findall(r'(?:[^,{]|\{[^}]*\}?)+', value or '')
    return [p.strip().removeprefix('./') for p in parts if p.strip()]


def _hits(ctx: ToolContext, root: Path, a: dict, pattern: str, fixed: bool) -> tuple[list[str], str, str]:
    """(file:line:text in a fixed order, warning, why ``pattern`` is no regular expression)."""
    globs, warning = _globs(a.get('glob') or ''), ''
    several = '\n' in pattern or not fixed and r'\n' in pattern  # a hit may reach over the end of a line
    if shutil.which('rg'):
        cmd = ['rg', '--line-number', '--no-heading', '--with-filename', '--color=never', '--hidden', '--glob', '!.git']
        cmd += ['-i'] if a.get('ignore_case') else []
        cmd += ['-F'] if fixed else []
        cmd += ['-U'] if several else []
        for value in globs:
            cmd += ['--glob', value]
        proc = subprocess.run([*cmd, '-e', pattern, str(root)], capture_output=True, cwd=ctx.ws.repo)
        error = proc.stderr.decode('utf-8', 'replace').strip()
        if proc.returncode != 2 or proc.stdout:
            if proc.returncode == 2:  # some files unreadable: keep the hits, name the problem
                warning = f'\n(note: {error.splitlines()[0][:200]})'
            prefix = str(ctx.ws.repo) + '/'
            rows = [row.removesuffix('\r') for row in rows_text(proc.stdout).split('\n') if row]
            return sorted((_short_hit(row.removeprefix(prefix)) for row in rows), key=_hit_key), warning, ''
        if 'look-around' not in error and 'backreferences' not in error:
            if 'regex parse error' in error:
                return [], '', error.rsplit('error: ', 1)[-1].splitlines()[0]
            raise ToolError(f'search: {error[:300]}')
        # look-around: ripgrep's default engine has none, Python's has
    try:
        rx = re.compile(re.escape(pattern) if fixed else pattern,
                        (re.I if a.get('ignore_case') else 0) | (re.M if several else 0))
    except re.error as err:
        return [], '', str(err)
    from .codetools import files_below
    hits: list[str] = []
    for rel in files_below(ctx, ctx.ws.rel(root), globs):
        data = (ctx.ws.repo / rel).read_bytes()
        if not _is_binary(data):
            text = shown(decode_file(data)[0])
            touched = {n for m in rx.finditer(text) for n in range(  # every line of the hit, as ripgrep -U
                text.count('\n', 0, m.start()), text.count('\n', 0, max(m.start(), m.end() - 1)) + 1)} if several else ()
            hits += [_short_hit(f'{rel}:{n}:{line}') for n, line in enumerate(split_lines(text), 1)
                     if (n - 1 in touched if several else rx.search(line))]
    return sorted(hits, key=_hit_key), '', ''


def _short_hit(hit: str) -> str:
    head = len(':'.join(hit.split(':', 2)[:2])) + 1
    return hit if len(hit) <= head + 300 else hit[:head + 300] + _CUT


def _shq(text: str) -> str:
    return shlex.quote(text)


def _call(name: str, a: dict, keys: tuple, **changed) -> str:
    """The exact next call of a paged result: every option of this call kept, only the cursor changed."""
    args = {k: a[k] for k in keys if a.get(k) not in (None, '', False)}
    args.update(changed)
    return f'{name}(' + ', '.join(f'{k}={v!r}' for k, v in args.items()) + ')'


def _hit_key(hit: str) -> tuple:
    path, _, rest = hit.partition(':')
    number, _, _ = rest.partition(':')
    return (path, int(number) if number.isdigit() else 0)


_ESCAPES = re.compile(r'\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[()][A-Z0-9]|[=>78M])')
_EDITOR = re.compile(r'\s*(?:cd\s+[^;&|]+&&\s*)?(?:vi|vim|nvim|view)\s+(?!.*(?:^|\s)(?:-c|-e|-es|-s|-S|\+\S*|--version|--help|--headless)(?:\s|$))[^;&|]*$')


def terminal_text(output: str) -> str:
    """What a terminal shows: no color/cursor codes, and of a line rewritten with CR (progress bars) the last state."""
    if '\x1b' in output:
        output = _ESCAPES.sub('', output)
    return re.sub(r'[^\n]*\r(?!\n|\Z)', '', output.replace('\r\n', '\n')) if '\r' in output else output


def t_shell(ctx: ToolContext, a: dict) -> str:
    command = a['command']
    if _EDITOR.match(command):  # would sit there until the time limit: nobody can type into it
        raise ToolError(f'shell: {command!r} opens a full-screen editor, which needs a human at a terminal; nothing run. '
                        'Allowed: read_file to read, edit_file/write_file to change the file')
    refusal = ctx.shell.check(command)
    if refusal:
        raise ToolError(refusal)
    before = take_snapshot(ctx.ws) if ctx.baseline is not None else None
    separate = {'separate': True} if a.get('separate_stderr') else {}
    result = ctx.shell.run(command, a.get('timeout_s'), handover=ctx.procs is not None, **separate)
    result.output = terminal_text(result.output)
    result.stderr = result.stderr and terminal_text(result.stderr)
    if result.background is not None:
        from .procs import handed_over
        return handed_over(ctx, result)
    merged = result if result.stderr is None else dataclasses.replace(
        result, output=f'{result.output.rstrip()}\n{result.stderr}'.strip('\n'))
    note = record_shell_tests(ctx, command, merged, before)
    # H: the exit code on top, then a Python traceback condensed (exception + innermost repo frame)
    from .facts import traceback_fact
    fact = traceback_fact(merged.output, ctx.ws.repo)
    note += f'\nFact: {fact}' if fact else ''
    if re.fullmatch(r'\s*cd\s+[^\s;&|]+\s*;?\s*', command) and not result.exit_code:
        note += '\nFact: cd holds only inside its own command; every call starts in the repository root (cd dir && command)'
    if result.stderr is not None:
        out, err = result.output.rstrip(), result.stderr.rstrip()
        body = f'stdout:\n{out or "(empty)"}\n\nstderr:\n{err or "(empty)"}'
    else:
        body = result.output.rstrip()  # size handling (store + preview) is the loop's one job
    return (f'exit {result.exit_code}{note}\n{body}' if body else f'exit {result.exit_code} (no output){note}')


def record_shell_tests(ctx: 'ToolContext', command: str, result, before: Optional[dict] = None) -> str:
    """H1: a test run through the shell is a test run (one test truth): recorded like run_tests when the
    command runs tests and its output has a summary line kcode can read; else nothing."""
    from . import facts
    if result.interrupted or result.timed_out:
        return ''
    default = ctx.test_command or detect_test_command(ctx.ws.repo)
    if not facts.is_test_command(command, default):
        return ''
    counts, summary = facts.read_run(result.output)
    if facts.wrong_call(result.output, counts):
        return ' · no test ran: pytest refused the call'
    if not counts:
        return ''
    own = command.strip() == default.strip()
    configured = bool(default.strip()) and (own or command.strip().startswith(default.strip() + ' '))
    partial = not own and (bool(_SELECTOR_ARG.search(facts.runner_args(command))) or facts.cargo_filter(command)
                           or (not configured and facts.cd_before_runner(command)))
    exit_code = result.exit_code
    red = facts.counts_red(counts)
    if red and exit_code == 0:  # `pytest | tail`, `; echo $?`, `|| true`: the shell says 0, the summary says red
        exit_code = 1
    snapshot, during = tested_state(ctx, before)
    failed = facts.parse_failures(result.output)
    status = facts.run_status(exit_code, counts)
    record_test_run(ctx, TestRun(ctx.facts.step, command, exit_code, dict(snapshot), summary, partial=partial,
                                 counts=counts, failed=[list(f) for f in failed], source='shell', status=status), before)
    note = (f' · recorded as test run: {summary}' + (' (selection)' if partial else '')
            + (' · summary line red, recorded as red' if exit_code != result.exit_code else '')
            + (during_note(during) if during else ''))
    if failed:
        note += '\n' + failure_block(ctx, result.output, failed)
    return note


def failure_block(ctx: 'ToolContext', output: str, failed: list) -> str:
    """The failed tests with their cause and (failure_facts) file:line, plus the L2 fact."""
    from . import facts
    text = facts.failures_text(failed, facts.failure_locations(output, failed, ctx.ws.repo))
    known = red_before_text(ctx, failed)
    return text + (f'\n{known}' if known else '')


_PYTEST: dict = {}  # interpreter -> (has pytest, checked at)


def tested_state(ctx: 'ToolContext', before: Optional[dict]) -> tuple[dict, list[str]]:
    """(the file state a test run proves, files that existed and changed while it ran). A file created during the
    run is its artefact (coverage, cache) and part of the proved state; a file that existed and changed may have
    changed after the tests ran: then the run proves only the state before it, so the final check asks for a new run
    (which, with nothing changing any more, holds)."""
    after = take_snapshot(ctx.ws)
    if before is None:
        return after, []
    moved = sorted(p for p in set(before) | set(after) if before.get(p) != after.get(p))
    if not moved:
        return after, []
    tracked = set(git(ctx.ws, 'ls-files', '-z', '--', *moved).stdout.split('\0')) if moved else set()
    during = [p for p in moved if p in before or p in tracked]
    if not during:
        return after, []
    state = dict(before)
    state.update({p: after[p] for p in moved if p not in during and p in after})
    return state, during


def during_note(during: list[str]) -> str:
    return (f'\nWarning: changed during the run: {path_list(during, 10)} – the run proves the state before; '
            'test again after the change.')


def record_test_run(ctx: 'ToolContext', run: TestRun, before: dict) -> None:
    """One test truth: every run (run_tests or the shell) goes here. A run over the task's start state (``before`` =
    the snapshot when it started equals the task's baseline) adds its failed ids to ``red_before`` (L2)."""
    run.epoch = ctx.facts.epoch
    ctx.facts.tests.append(run)
    if ctx.baseline is not None and before == ctx.baseline:
        ids = [str(f[0]) for f in run.failed]
        ctx.facts.red_before = list(dict.fromkeys([*(ctx.facts.red_before or []), *ids]))


def red_before_text(ctx: 'ToolContext', failed: list) -> str:
    """'of these red before the first change already: …' for the failures of a run (L2)."""
    known = [str(f[0]) for f in failed if str(f[0]) in (ctx.facts.red_before or [])]
    if not known:
        return ''
    return (f'of these red before this task\'s first change already ({len(known)} of {len(failed)}): '
            + ', '.join(known[:10]) + (' …' if len(known) > 10 else ''))


def has_pytest(python: str, repo: Path) -> bool:
    """Whether ``python`` can import pytest (checked outside the repo: a local ``pytest/`` folder is
    no installation). A yes is kept; a no only for a few seconds (the model may install it)."""
    key = str(repo / python) if '/' in python and not os.path.isabs(python) else python
    exe = key if '/' in key else shutil.which(python, path=user_path()) or python  # the one the shell runs
    known = _PYTEST.get(exe)
    if known and (known[0] or time.monotonic() - known[1] < 5):
        return known[0]
    if exe != sys.executable and ('/' in key or exe != (shutil.which(python) or python)):
        # An environment's interpreter is writable from the sandbox (repo, ~/.cache; an activated one is also on
        # PATH): never run it outside, look for the installed package instead.
        env = Path(exe).parent.parent
        ok = any(globmod.glob(str(env / lib / 'python*' / 'site-packages' / name))
                 for lib in ('lib', 'lib64') for name in ('pytest', 'pytest-*.dist-info'))
    else:  # python3 on PATH / kcode's own interpreter: not writable from the sandbox
        try:
            ok = subprocess.run([exe, '-E', '-c', 'import importlib.util, sys; '
                                 'sys.exit(0 if importlib.util.find_spec("pytest") else 1)'],
                                cwd='/', capture_output=True, timeout=60).returncode == 0
        except (OSError, subprocess.SubprocessError):
            ok = False
    _PYTEST[exe] = (ok, time.monotonic())
    return ok


def _poetry_python(repo: Path) -> str:
    """The Poetry environment outside the project (``~/.cache/pypoetry/virtualenvs/<name>-<hash>-py*``)."""
    text = _safe_read(repo / 'pyproject.toml')
    if '[tool.poetry' not in text and not (repo / 'poetry.lock').exists():
        return ''
    try:
        import tomllib
        data = tomllib.loads(text)
        name = (data.get('project') or {}).get('name') or ((data.get('tool') or {}).get('poetry') or {}).get('name') or ''
    except ValueError:
        return ''
    if not name:
        return ''
    import base64
    sanitized = re.sub(r'[ $`!*@"\\\r\n\t]', '_', name.lower())[:42]
    digest = base64.urlsafe_b64encode(hashlib.sha256(str(repo).encode()).digest()).decode()[:8]
    root = os.environ.get('POETRY_VIRTUALENVS_PATH') or os.path.expanduser('~/.cache/pypoetry/virtualenvs')
    hits = sorted(globmod.glob(os.path.join(root, f'{globmod.escape(sanitized)}-{digest}-py*', 'bin', 'python')))
    return hits[-1] if hits else ''


def project_python(repo: Path) -> tuple[str, str]:
    """(interpreter for the project's tests, where it comes from). Order: the project's own
    environment (.venv, venv, env – also what uv and in-project Poetry create, UV_PROJECT_ENVIRONMENT),
    a Poetry environment outside the project, then python3 and kcode's own interpreter if they have pytest."""
    uv_env = os.environ.get('UV_PROJECT_ENVIRONMENT', '')
    for rel in ([uv_env] if uv_env else []) + ['.venv', 'venv', 'env']:
        py = (Path(rel) if os.path.isabs(rel) else repo / rel) / 'bin' / 'python'
        if os.access(py, os.X_OK):
            shown = str(py) if os.path.isabs(rel) else f'{rel}/bin/python'
            return shown, f'project environment {rel}/'
    poetry = _poetry_python(repo)
    if poetry:
        return poetry, 'Poetry environment'
    if has_pytest('python3', repo):
        return 'python3', 'system Python'
    if sys.executable and has_pytest(sys.executable, repo):
        return sys.executable, 'kcode\'s Python (no project environment found)'
    return 'python3', 'system Python'


def _is_pytest_project(repo: Path) -> bool:
    if ((repo / 'pytest.ini').exists() or (repo / 'conftest.py').exists()
            or 'pytest' in _safe_read(repo / 'pyproject.toml') or 'pytest' in _safe_read(repo / 'setup.cfg')
            or 'pytest' in _safe_read(repo / 'tox.ini')):
        return True
    if any(re.search(r'^\s*(?:async )?def test_', _safe_read(path), re.M)  # a small project: tests beside the code
           for path in sorted([*repo.glob('test_*.py'), *repo.glob('*_test.py')])[:50]):
        return True
    # A folder tests/ alone is no sign of pytest when the project names another runner (package.json, Cargo, Go):
    # only Python files in it are.
    tests = repo / 'tests'
    if not tests.is_dir():
        return False
    other = (repo / 'Cargo.toml').exists() or (repo / 'go.mod').exists() or bool(_npm_test(repo))
    return not other or any(tests.rglob('*.py'))


def _npm_test(repo: Path) -> str:
    pkg = _safe_read(repo / 'package.json')
    if pkg:
        try:
            if (json.loads(pkg).get('scripts') or {}).get('test'):
                return 'npm test --silent'
        except (json.JSONDecodeError, AttributeError):
            pass
    return ''


def detect_test_command(repo: Path) -> str:
    if _is_pytest_project(repo):
        return f'{project_python(repo)[0]} -m pytest -q'
    if _npm_test(repo):
        return _npm_test(repo)
    if (repo / 'Cargo.toml').exists():
        return 'cargo test'
    if (repo / 'go.mod').exists():
        return 'go test ./...'
    if re.search(r'^test:', _safe_read(repo / 'Makefile'), re.M):
        return 'make test'
    return ''


def missing_test_setup(repo: Path) -> str:
    """For a detected pytest command: why it cannot run (pytest missing in the interpreter), with
    the exact command that installs it in the project's environment; '' when it can run."""
    if not _is_pytest_project(repo):
        return ''
    python, origin = project_python(repo)
    if has_pytest(python, repo):
        return ''
    if origin.startswith(('project environment', 'Poetry')):
        return (f'pytest is missing in the {origin} ({python}). Install it in this environment: '
                f'"{python} -m pip install pytest" (with uv: "uv pip install --python {python} pytest"; '
                'the project\'s dependencies likewise, e.g. -e . or -r requirements.txt).')
    return ('No project environment (.venv) found and python3 has no pytest. Create and install: '
            '"python3 -m venv .venv && .venv/bin/python -m pip install pytest" (if the venv module is missing: '
            '"uv venv .venv && uv pip install --python .venv/bin/python pytest"; the project\'s dependencies '
            'likewise, e.g. -e . or -r requirements.txt) – then run_tests uses .venv/bin/python automatically.')


def _safe_read(path: Path) -> str:
    try:
        return path.read_text(encoding='utf-8', errors='replace')
    except OSError:
        return ''


_SELECTOR_ARG = re.compile(r'(^|\s)(-k|-m|--deselect|-run|--testNamePattern|-t|--lf|--last-failed|--sw|--stepwise)(\s|=|$)|::|(^|\s)[\w./-]+\.(py|ts|js|tsx|jsx)(\s|$)'
                           r'|(^|\s)\.?/?[\w-]+/[\w./-]*(\s|$)')


def is_selection(a: dict, default_command: str) -> bool:
    """A run counts as partial when it picks tests: select, a selector in args, or a selector in an own command
    (e.g. "pytest tests/test_x.py", "go test -run X"). An own command without a selector runs its runner's whole
    suite, also when it is another runner than the detected one (a full Go suite is no part of a pytest default)."""
    from .facts import cargo_filter, runner_args
    if a.get('args') and _SELECTOR_ARG.search(a['args']):
        return True
    own = (a.get('command') or '').strip()
    if cargo_filter(f'{own or default_command} {a.get("args") or ""}'):
        return True
    if not own or own == default_command.strip():
        return False
    return bool(_SELECTOR_ARG.search(runner_args(own) or ''))


_COMPOSITE = re.compile(r'[;&|]|\$\(|`')


def with_selection(command: str, select: str) -> str:
    """Run only some tests: pytest/cargo/others take the selector as argument, npm after "--",
    go as package path or -run regex."""
    parts = _selected(select)
    quoted = ' '.join(shlex.quote(part) for part in parts)
    if 'pytest' in command and len(parts) == 1 and re.fullmatch(r'[A-Za-z_]\w*', parts[0]):
        return f'{command} -k {quoted}'  # a bare name is a test name, no file
    if command.startswith('npm ') or command.startswith(('pnpm ', 'yarn ')):
        return f'{command} -- {quoted}'
    if command.startswith('go test'):
        if select.startswith('.') or '/' in select and not re.match(r'(Test|Benchmark|Example|Fuzz)', select):
            return command.replace('./...', quoted, 1) if './...' in command else f'{command} {quoted}'
        return f'{command} -run {quoted}'
    return f'{command} {quoted}'


def _check_selection(ctx: ToolContext, select: str) -> None:
    """A pytest selection naming a file that does not exist is refused before the run: no red run for a typo."""
    for part in _selected(select):
        path = part.split('::', 1)[0]
        if path.startswith('-') or (ctx.ws.repo / path).exists() or not re.search(r'[/.]', path) or ' ' in path:
            continue
        names = path.split('.')
        for n in range(len(names), 0, -1):  # unittest style: tests.test_cart.TestCart.test_total
            if (ctx.ws.repo / (file := '/'.join(names[:n]) + '.py')).is_file():
                raise ToolError(f'run_tests: select got {part!r}; nothing run. Allowed: '
                                f'select={"::".join([file, *names[n:]])!r}')
        near = [f for f in _nearest_files(ctx, path.rsplit('/', 1)[-1]) if not f.endswith('conftest.py')]
        raise ToolError(f'run_tests: select got {part!r}: {path} does not exist; nothing run. '
                        + ('Did you mean ' + ' or '.join(f'select={f!r}' for f in near) + '?' if near else
                           'Allowed: a test file, file::test or a test name (without select: all tests)'))


def _selected(select: str) -> list[str]:
    """The tests of ``select``; a parametrized test id may hold blanks and quotes: tests/test_x.py::test_a[it's a b]."""
    try:
        return re.findall(r'(?:[^\s\[]|\[[^\]]*\])+', select) if '[' in select else shlex.split(select)
    except ValueError:
        return [select]


def t_run_tests(ctx: ToolContext, a: dict) -> str:
    base = a.get('command') or ctx.test_command or detect_test_command(ctx.ws.repo)
    if not base:
        raise ToolError('run_tests: no test command detected (no pytest/package.json/Cargo.toml/go.mod/Makefile test); '
                        'allowed: pass command="<test command>"')
    if not a.get('command') and not ctx.test_command:
        problem = missing_test_setup(ctx.ws.repo)
        if problem:  # a clear setup step instead of a red run (and no home-made pytest shim)
            raise ToolError(f'run_tests: nothing run ({base}). {problem}')
    if a.get('args') and 'pytest' in base and re.search(r'(^|\s)-q(\s|$)', base):
        a = {**a, 'args': re.sub(r'(^|\s)-q(?=\s|$)', '', a['args']).strip()}  # a second -q hides the counts
    command = f'{base} {a["args"]}' if a.get('args') else base
    select = (a.get('select') or '').strip()
    if select:
        if 'pytest' in command and not _COMPOSITE.search(command):
            _check_selection(ctx, select)
        command = with_selection(command, select)
    refusal = ctx.shell.check(command)
    if refusal:
        raise ToolError(refusal)
    before = take_snapshot(ctx.ws)
    start = time.monotonic()
    result = ctx.shell.run(command, a.get('timeout_s'), handover=ctx.procs is not None)
    if result.background is not None:  # not a test run (yet): no test truth from a running command
        from .procs import handed_over
        return handed_over(ctx, result, 'run_tests')
    seconds = time.monotonic() - start
    output = terminal_text(result.output).rstrip()
    partial = bool(select) or is_selection(a, ctx.test_command or detect_test_command(ctx.ws.repo))
    from . import facts
    counts, summary = facts.read_run(output)
    if facts.wrong_call(output, counts):
        return (f'No test ran: pytest refused the call (exit {result.exit_code}): {command}\n(not counted as a test run; correct '
                f'the option or path it names)\n\nOutput:\n{output}')
    status = facts.run_status(result.exit_code, counts, result.interrupted, result.timed_out)
    snapshot, during = tested_state(ctx, before)
    composite = not partial and bool(_COMPOSITE.search(command))
    failed = facts.parse_failures(output) if status == 'rot' else []
    record_test_run(ctx, TestRun(ctx.facts.step, command, result.exit_code, dict(snapshot), summary, partial=partial,
                                 counts=counts, failed=[list(f) for f in failed], status=status, scope_unknown=composite), before if ctx.baseline is not None else None)
    head = f'Tests {facts.STATUS_TEXT[status]} (exit {result.exit_code}, {seconds:.1f}s): {command}'
    if partial:
        head += '\n(selection – does not count as a full test run)'
    elif composite:
        head += '\n(composite command: which tests ran cannot be read – counts as a full run, named in the report)'
    if status == 'rot' and result.exit_code == 0:
        head += '\n(summary line red, exit 0 – recorded as red)'
    head += '\n' + test_facts_line(ctx, counts, summary)
    if during:
        head += during_note(during)
    if failed:
        head += '\n' + failure_block(ctx, output, failed)
    return f'{head}\n\nOutput:\n{green_output(ctx, output, command) if status == "gruen" else output}'


# P3: a green run whose counts kcode read needs no progress dots or test-by-test listing in the context: the end of the
# output (summary, warnings) inline, the whole output stored with the call that reads it.
GREEN_TAIL_LINES = 15


def green_output(ctx: 'ToolContext', output: str, command: str) -> str:
    lines = split_lines(output)
    if len(lines) <= GREEN_TAIL_LINES * 2:
        return output
    ident = ctx.store.put(output, f'run_tests {command}'[:120])
    ctx.facts.stored += 1
    return (f'[green, numbers above; the first {len(lines) - GREEN_TAIL_LINES} of {len(lines)} lines stored as {ident}: '
            f"read_output(id='{ident}')]\n" + '\n'.join(lines[-GREEN_TAIL_LINES:]))


def test_facts_line(ctx: 'ToolContext', counts: dict, summary: str = '') -> str:
    """'Facts: 45 passed · 42 tests at start · new test functions +3 (tests/test_x.py +3)' (H1)."""
    from . import facts
    parts = [facts.counts_text(counts) if counts else f'Summary: {summary.strip()[:200] or "not readable"}']
    start = ctx.facts.tests_at_start
    if start is not None:
        parts.append(f'{start} tests at start')
    parts.append(facts.added_text(facts.added_tests(ctx.ws, changed_files(ctx.ws), ctx.facts.tests_before)))
    return 'Facts: ' + ' · '.join(parts)


def t_git_status(ctx: ToolContext, a: dict) -> str:
    proc = git(ctx.ws, 'status', '--short', '-uall' if ctx.ws.shadow else '--branch', *([] if ctx.ws.shadow else ['-uall']))
    if proc.returncode:
        raise ToolError(f'git_status: {proc.stderr.strip()[:300]}')
    if ctx.ws.shadow:  # a folder without Git: the base is the state at the start of the task
        return '## Folder without Git – changes since the task started (shadow copy)\n' + (proc.stdout.strip() or '(clean)')
    return proc.stdout.strip() or '(clean)'


def t_git_diff(ctx: ToolContext, a: dict) -> str:
    path = a.get('path')
    scope, wrong = git_path(ctx, path) if path else ('', None)
    args = ['diff', '--no-color', '--no-ext-diff', '--no-textconv', *([] if os.path.isabs(scope) else ['--relative'])]
    if a.get('staged'):
        args.append('--cached')
    args += ['--', scope] if path else []
    proc = git(ctx.ws, *args)
    if proc.returncode:
        raise git_failed(ctx, 'git_diff', proc, args)
    text = proc.stdout

    def in_scope(rel: str) -> bool:
        return not scope or scope == '.' or rel == scope or rel.startswith(scope.rstrip('/') + '/')

    untracked = [p for p in changed_files(ctx.ws) if not a.get('staged')  # in the index are no untracked files
                 and in_scope(p) and git(ctx.ws, 'ls-files', '--error-unmatch', p).returncode]
    for rel in untracked:  # new files appear as a whole-file diff, so they can be checked too
        full = ctx.ws.repo / rel
        if full.is_file():
            data = full.read_bytes()
            text += (f'(new binary file {rel})' if _is_binary(data) else
                     _diff(rel, '', decode_file(data)[0]).replace(f'--- a/{rel}', '--- /dev/null', 1)) + '\n'
    if not text.strip():
        if wrong:
            raise wrong
        return '(no diff)'
    if (not path and 'offset' not in a and 'limit' not in a
            and len(text) > max(2000, ctx.inline_chars // 3)):
        return diff_overview(text, bool(a.get('staged')))  # H2: a large diff first as an overview
    offset, limit = a.get('offset', 1), a.get('limit', 600)
    page, first, last, total = page_lines(text, offset, limit, ctx.inline_chars - 300,
                                          rest='; full line: shell (same command | sed -n "{line}p")')
    if offset > total:
        raise ToolError(f'git_diff: offset got {offset}; allowed: 1–{total}')
    more = total - last
    tail = f'\n… {more} more lines: ' + _call('git_diff', a, ('path', 'staged', 'limit'), offset=last + 1) if more > 0 else ''
    return f'Diff lines {first}–{last} of {total}:\n{page}{tail}'


_HUNK = re.compile(r'^@@ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@')


def diff_overview(text: str, staged: bool = False) -> str:
    """Files, +/− and the hunks with their line ranges (new side) of a unified diff; the content then per
    file (git_diff(path=…)) or page by page (git_diff(offset=…)). Hunk bodies are walked by their counts,
    so a removed line that starts with "--" is never taken for a header."""
    files: list[dict] = []
    lines = split_lines(text)

    def new_entry(path: str = '') -> dict:
        files.append({'path': path, 'add': 0, 'del': 0, 'hunks': [], 'new': False, 'deleted': False, 'pair': False})
        return files[-1]
    i = 0
    while i < len(lines):
        line = lines[i]
        if line.startswith('diff --git '):
            new_entry(line.split(' b/', 1)[-1])
        elif line.startswith('--- ') and i + 1 < len(lines) and lines[i + 1].startswith('+++ '):
            entry = files[-1] if files and not files[-1]['pair'] else new_entry()  # a diff without git header
            plus = lines[i + 1][4:]
            entry['pair'], entry['new'] = True, entry['new'] or line == '--- /dev/null'
            entry['deleted'] = entry['deleted'] or plus == '/dev/null'
            entry['path'] = line[4:].removeprefix('a/') if plus == '/dev/null' else plus.removeprefix('b/')
            i += 1
        elif files and line.startswith(('rename to ', 'new file mode', 'deleted file mode')):
            entry = files[-1]
            if line.startswith('rename to '):
                entry['path'] = line[len('rename to '):]
            entry['new'] = entry['new'] or line.startswith('new file')
            entry['deleted'] = entry['deleted'] or line.startswith('deleted file')
        elif files and _HUNK.match(line):
            m = _HUNK.match(line)
            old_left, start, new_left = int(m.group(1) or 1), int(m.group(2)), int(m.group(3) or 1)
            entry = files[-1]
            entry['hunks'].append(f'{start}–{start + new_left - 1}' if new_left > 1 else str(start))
            while (old_left > 0 or new_left > 0) and i + 1 < len(lines):
                i += 1
                body = lines[i]
                if body.startswith('+'):
                    entry['add'] += 1
                    new_left -= 1
                elif body.startswith('-'):
                    entry['del'] += 1
                    old_left -= 1
                elif not body.startswith('\\'):
                    old_left -= 1
                    new_left -= 1
        i += 1
    rows = []
    for f in files:
        kind = ' (new)' if f['new'] else ' (deleted)' if f['deleted'] else ''
        hunks = ', '.join(f['hunks'][:12]) + (f', … {len(f["hunks"]) - 12} more' if len(f['hunks']) > 12 else '')
        rows.append(f'- {f["path"]}{kind}: +{f["add"]} −{f["del"]}'
                    + (f' · hunks at line {hunks}' if hunks and not f['new'] and not f['deleted'] else ''))
    adds, dels = sum(f['add'] for f in files), sum(f['del'] for f in files)
    total = text.count('\n') + (0 if text.endswith('\n') else 1)
    head = (f'Diff{" (staged)" if staged else ""}: {len(files)} files, +{adds} −{dels} ({total} lines) – overview. '
            'Content: git_diff(path=…) per file or git_diff(offset=1) page by page.')
    return head + '\n' + '\n'.join(rows)


def t_read_output(ctx: ToolContext, a: dict) -> str:
    """A stored output, page by page; the page fits what is left of the step's budget (``ctx.turn_room``), and a
    line longer than a page goes on with ``col`` – the same id always gives the same text, nothing is skipped."""
    try:
        ident = ctx.store.normalize(a['id'])
        text = ctx.store.get(ident)
    except KeyError as err:
        raise ToolError(f'read_output: {err.args[0]}') from None
    room = max(500, min(ctx.inline_chars, ctx.turn_room or ctx.inline_chars) - 300)
    offset, limit, col = a.get('offset', 1), a.get('limit', 200), a.get('col', 1)
    lines = split_lines(text)
    total = len(lines)
    if offset > max(total, 1):
        raise ToolError(f'read_output: offset got {offset}; allowed: 1–{total}')
    label = ctx.store.label(ident)
    if a.get('pattern'):
        return _output_hits(ident, label, lines, a['pattern'], offset, limit, room)
    if col > 1:  # the rest of one long line
        line = lines[offset - 1] if lines else ''
        if col > len(line) + 1:
            raise ToolError(f'read_output: col got {col}; line {offset} has {len(line)} characters')
        part = line[col - 1:col - 1 + room]
        end = col - 1 + len(part)
        nxt = (f"read_output(id='{ident}', offset={offset}, col={end + 1})" if end < len(line) else
               f"read_output(id='{ident}', offset={offset + 1})" if offset < total else '')
        return (f'{ident} ({label}) line {offset}, characters {col}–{end} of {len(line)}:\n{part}'
                + (f'\n… continue: {nxt}' if nxt else ''))
    page, first, last, total = page_lines(text, offset, limit, room,
                                          rest=f", rest: read_output(id='{ident}', offset={{line}}, col={{col}})")
    more = total - last
    tail = f"\n… {more} more lines: read_output(id='{ident}', offset={last + 1})" if more > 0 else ''
    return f'{ident} ({label}) lines {first}–{last} of {total}:\n{page}{tail}'


def _output_hits(ident: str, label: str, lines: list[str], pattern: str, offset: int, limit: int, room: int) -> str:
    """read_output with pattern: the matching lines (regex) from line ``offset`` on, as line:text."""
    read_as = ''
    try:
        rx = re.compile(pattern)
    except re.error as err:
        rx, read_as = re.compile(re.escape(pattern)), f' [no valid regular expression ({err}): searched as literal text]'
    hits = [n for n in range(offset, len(lines) + 1) if rx.search(lines[n - 1])]
    total = sum(1 for line in lines if rx.search(line))
    if not hits:
        return f'{ident} ({label}): no hits for {pattern!r}' + (f' from line {offset}' if offset > 1 else '') + read_as
    out, used = [], 0
    cut_lines = False
    for n in hits[:limit]:
        raw = lines[n - 1]
        if len(raw) > 300:
            cut_lines = True
        row = f'{n}:{raw[:300]}' + ('…' if len(raw) > 300 else '')
        if out and used + len(row) + 1 > room:
            break
        out.append(row)
        used += len(row) + 1
    rest = len(hits) - len(out)
    nxt = (f"\n… {rest} more hits: read_output(id='{ident}', pattern={pattern!r}, "
           f"offset={hits[len(out)]})" if rest > 0 else '')
    full = (f"\n(long lines cut at 300 characters; full line: read_output(id='{ident}', offset=<line>))"
            if cut_lines else '')
    return (f'{ident} ({label}): {total} matching lines for {pattern!r}{read_as} (line:text; surroundings with '
            f"read_output(id='{ident}', offset=<line>)):\n" + '\n'.join(out) + nxt + full)


def t_notes_write(ctx: ToolContext, a: dict) -> str:
    saved = ctx.notepad.write(a.get('text'))
    facts = ctx.progress() if ctx.progress is not None else ''
    return saved + (f'\n\n{facts}' if facts and not saved.startswith('Nothing') else '')


def t_finish(ctx: ToolContext, a: dict) -> str:
    """The final check answers; the finish counts as accepted only when it says so (ctx.finish_request is set by
    the check, after it ran – a check that fails never leaves an unchecked finish behind)."""
    if ctx.finish_answer is None:
        ctx.finish_request = a
        return 'Completion accepted.'
    return ctx.finish_answer(a)


_PAGE = {'offset': {'type': 'integer', 'minimum': 1, 'description': 'First line/hit (1-based).'},
         'limit': {'type': 'integer', 'minimum': 1, 'description': 'Number of lines/hits.'}}


def build_registry(cfg: Any = None, browser: bool = False, search: bool = False, mcp: Any = None,
                   github: bool = False) -> Registry:
    """The tool list of a run. It is fixed at the start and never changes during the run (stable
    prompt prefix for caching): optional groups (browser, web_search, web_fetch, MCP tools loaded at the start)
    are in or out for the whole run."""
    from . import browser as br, codetools as ct, procs as pr, web as wb
    s = {'type': 'string'}
    b = {'type': 'boolean'}
    path = {**s, 'description': 'Path relative to the repository.'}
    snap = {'snapshot': {'type': 'boolean', 'description': 'Show a new snapshot afterwards (default true).'}}
    viewport = {'viewport': {**s, 'pattern': br.VIEWPORT,
                             'description': 'Window size WIDTHxHEIGHT, e.g. "390x844" (phone); applies from now on.'}}
    ref = {**s, 'description': 'Element ref from the snapshot, e.g. "e5".'}
    tools = [
        Tool('read_file', 'Read a text file page by page with line numbers (default 400 lines). '
             'The answer names the next page.',
             _props(['path'], path=path, **_PAGE), t_read_file),
        Tool('write_file', ('Create a new file or replace a file whose content mostly changes. For '
             'changes to existing files use edit_file/multi_edit/apply_patch (targeted, shorter). Answer: new file – '
             'lines, syntax, outline; else the diff.'),
             _props(['path', 'content'], path=s, content={**s, 'description': 'Complete new content.'}),
             t_write_file, mutates=True),
        Tool('edit_file', 'Replace text in a file. old_string: text from the file (without line numbers), unique '
             'or replace_all=true. Different indentation or typographic characters are tolerated if the match '
             'is then unique (the answer says so). Answer: diff and any syntax errors.',
             _props(['path', 'old_string', 'new_string'], path=s, old_string=s, new_string=s,
                    replace_all={'type': 'boolean', 'description': 'Replace all occurrences (default false).'}),
             t_edit_file, mutates=True),
        Tool('multi_edit', 'Several replacements in ONE file in order, all or nothing (if one fails, '
             'nothing is written). Each like edit_file; edits may also be a JSON list in text.',
             _props(['path', 'edits'], path=s, edits={'type': 'array', 'items': {
                 'type': 'object', 'properties': {'old_string': s, 'new_string': s, 'replace_all': b},
                 'required': ['old_string', 'new_string']}}), ct.t_multi_edit, mutates=True),
        Tool('apply_patch', 'Apply a unified diff (like git diff: "--- a/path", "+++ b/path", "@@ … @@", lines with " ", "-", "+") '
             'to one or more files. Line numbers may be off or missing, the context must match. '
             'New file: "--- /dev/null"; delete: "+++ /dev/null". All or nothing.',
             _props(['patch'], patch=s), ct.t_apply_patch, mutates=True),
        Tool('search', 'Regex search in the repository (ripgrep). Result: file:line:text, paged (50). With symbol '
             'instead of pattern: where a name is defined and used (Python by AST, else patterns).',
             _props([], pattern=s, symbol={**s, 'description': 'Name of a function/class/variable: definitions '
                                                              'and references as file:line.'},
                    path={**s, 'description': 'Directory/file, default ".".'},
                    glob={**s, 'description': 'File filter, e.g. "*.py".'},
                    ignore_case={'type': 'boolean'}, fixed={'type': 'boolean', 'description': 'Literal instead of regex.'},
                    **_PAGE), t_search),
        Tool('glob', 'Find files by pattern (.gitignore respected, tracked + new files), paged (200). '
             'A pattern without "/" matches the file name ("*.py"), with "/" the path ("src/**/*.ts", "**/test_*.py").',
             _props([], pattern={**s, 'description': 'Glob, default "**/*".'}, path=s,
                    sort={'type': 'string', 'enum': ['name', 'mtime'], 'description': 'mtime = most recently changed first.'},
                    include_ignored={'type': 'boolean', 'description': 'Also files excluded by .gitignore.'},
                    **_PAGE), ct.t_glob),
        Tool('outline', 'Outline of a file: classes, functions, methods with lines (Python by AST, else '
             'ctags or patterns). Quick overview before read_file.',
             _props(['path'], path=path, **_PAGE), ct.t_outline),
        Tool('shell', 'Shell command in the repository (sandbox). Large outputs are stored and shown as '
             'head/tail plus a read_output pointer. Normal work in the repository runs without asking; '
             'deleting outside the repo, discarding changes (git reset --hard/clean/checkout --/stash), '
             'commit/push and sudo need the human\'s approval or permission. No fixed time limit: a command '
             'runs until it ends, stdin is empty, prompts end at once; if it still runs after a few minutes, '
             'it goes on as a background process (P<n>) and you get control back (proc_logs/proc_stop).'
             ' For servers/watchers proc_start. For file contents and targeted changes read_file/edit_file are usually '
             'better (line numbers, pages, diff), search with search/glob; the shell is for everything else, also '
             'bytes, line lengths and the project\'s usual bulk operations.',
             _props(['command'], command=s, timeout_s={'type': 'integer', 'minimum': 1,
                                                        'description': 'Optional time limit in seconds (default: none).'},
                    separate_stderr={'type': 'boolean', 'description': 'Show stdout and stderr separately '
                                                                       '(default: together, in order).'}),
             t_shell, mutates=True),
        Tool('run_tests', 'Run tests (command from config or auto-detected; without select the full run). '
             'Answer: green/red, numbers, failed tests, output.',
             _props([], command={**s, 'description': 'Own test command (optional).'},
                    select={**s, 'description': 'Only these tests: file or test id, e.g. "tests/test_x.py::test_a" '
                                                '(pytest), test name (cargo/go -run), path (npm/jest).'},
                    args={**s, 'description': 'Extra options, e.g. "-x -q".'},
                    timeout_s={'type': 'integer', 'minimum': 1}), t_run_tests, mutates=True),
        Tool('diagnostics', 'Linters/type checkers for changed (or given) files: built-in syntax check plus '
             'installed ruff, pyright, mypy, eslint, tsc, cargo check, go vet, shellcheck (auto-detected).',
             _props([], paths={'type': 'array', 'items': s, 'description': 'Files/directories; default: changed ones.'},
                    checkers={'type': 'array', 'items': s, 'description': 'Only these, e.g. ["ruff"].'},
                    timeout_s={'type': 'integer', 'minimum': 1}), ct.t_diagnostics, mutates=True),
        Tool('proc_start', 'Start a background process (dev server, watcher), output to a log. wait_for waits for '
             'a log line (regex) or "port:3000". Runs until proc_stop or the end of the run.',
             _props(['command'], command=s, cwd={**s, 'description': 'Subdirectory (optional).'},
                    wait_for=s, timeout_s={'type': 'integer', 'minimum': 1, 'description': 'For wait_for (default 60).'}),
             pr.t_proc_start, mutates=True),
        Tool('proc_logs', 'Status and log of a background process (without id: list). Without offset the last lines, '
             'with offset page by page; wait_for as in proc_start, "exit" waits for the end.',
             _props([], id={**s, 'description': 'e.g. "P1".'}, wait_for=s,
                    timeout_s={'type': 'integer', 'minimum': 1}, **_PAGE), pr.t_proc_logs),
        Tool('proc_stop', 'Stop a background process (exactly this process group).',
             _props(['id'], id=s), pr.t_proc_stop, mutates=True),
        Tool('git_status', 'Short status of the working tree (changed and new files).', _props([]), t_git_status),
        Tool('git_diff', 'Diff of the working tree incl. new files, paged (600 lines)'
             + '; a large diff without path comes first as an overview (files, +/−, hunks).',
             _props([], path=s, staged={'type': 'boolean'}, **_PAGE), t_git_diff),
        Tool('git_log', 'Commit history (short: hash date author subject), optionally for a path, with search in the subject.',
             _props([], path=s, rev={**s, 'description': 'Start, e.g. "main" or "HEAD~20..HEAD".'},
                    grep={**s, 'description': 'Text in the commit subject.'}, stat={'type': 'boolean'}, **_PAGE), ct.t_git_log),
        Tool('git_show', 'Show a commit (message, stat, patch), optionally only for one path; '
             'file_content=true shows the file in that version.',
             _props([], rev={**s, 'description': 'Default HEAD.'}, path=s, file_content={'type': 'boolean'}, **_PAGE),
             ct.t_git_show),
        Tool('git_blame', 'Who last changed which lines (commit, author, date).',
             _props(['path'], path=s, start_line={'type': 'integer', 'minimum': 1},
                    end_line={'type': 'integer', 'minimum': 1}, rev=s, **_PAGE), ct.t_git_blame),
        Tool('read_output', 'Read a stored output (id T<n>) page by page; with pattern only the matching lines.',
             _props(['id'], id={**s, 'description': 'e.g. "T3".'}, **_PAGE,
                    pattern={**s, 'description': 'Regex: only matching lines with line number (from offset).'},
                    col={'type': 'integer', 'minimum': 1, 'description': 'First character in line offset (very long lines).'}),
             t_read_output),
    ]
    if cfg is None or cfg.web:
        tools.append(Tool('web_fetch', 'Fetch a web page (http/https) as readable Markdown text (HTML→Markdown, JSON, '
                          'text). Long pages: head + read_output pointer. For JavaScript pages browser_open.',
                          _props(['url'], url=s, refresh={'type': 'boolean', 'description': 'Bypass the run cache.'}),
                          wb.t_web_fetch))
    if github:
        from . import github as gh
        tools.append(Tool('github', 'GitHub via gh: facts on branch/PR/CI/issues/reviews (read) and create/comment on a PR '
                          '(publishes – asks the human). Branch, commit, push via git in the shell.',
                          gh.tool_schema(), gh.t_github))
    if search:
        tools.append(Tool('web_search', 'Web search; result: title, URL, snippet. Then read pages with web_fetch.',
                          _props(['query'], query=s, count={'type': 'integer', 'minimum': 1}), wb.t_web_search))
    if browser:
        _bt = br.on_browser_thread
        tools += [
            Tool('browser_open', 'Open a page in the browser (http(s), e.g. a local dev server, or file:// in the repo); '
                 'also "back", "forward", "reload". Answer: status, new console errors, '
                 + 'layout facts (overflow, clipped elements, overlaps), '
                 + 'snapshot with refs.',
                 _props(['url'], url=s, wait_until={'type': 'string', 'enum': ['load', 'domcontentloaded', 'networkidle', 'commit']},
                        **viewport, **snap), _bt(br.t_browser_open)),
            Tool('browser_snapshot', 'Accessibility tree of the page as compact text with element refs ([ref=e5]); '
                 'with ref only that part.', _props([], ref=ref), _bt(br.t_browser_snapshot)),
            Tool('browser_click', 'Click an element by ref.',
                 _props(['ref'], ref=ref, double={'type': 'boolean'},
                        button={'type': 'string', 'enum': ['left', 'right', 'middle']}, **snap), _bt(br.t_browser_click)),
            Tool('browser_type', 'Type text into an input field (ref); replaces the content (clear=false appends); '
                 'submit=true presses Enter afterwards.',
                 _props(['ref', 'text'], ref=ref, text=s, submit={'type': 'boolean'}, clear={'type': 'boolean'},
                        slowly={'type': 'boolean', 'description': 'Type character by character (for key handlers).'}, **snap),
                 _bt(br.t_browser_type)),
            Tool('browser_select', 'Select option(s) in a select list (ref) (value or label).',
                 _props(['ref', 'values'], ref=ref, values={'type': 'array', 'items': s}, **snap), _bt(br.t_browser_select)),
            Tool('browser_press', 'Press a key, e.g. "Enter", "Escape", "Tab", "Control+A" (optionally on an element).',
                 _props(['key'], key=s, ref=ref, **snap), _bt(br.t_browser_press)),
            Tool('browser_wait', 'Wait until text is visible/gone, a selector exists, a URL is reached, a load state, or seconds.',
                 _props([], text=s, text_gone=s, selector={**s, 'description': 'CSS selector.'}, url=s,
                        load={'type': 'string', 'enum': ['load', 'domcontentloaded', 'networkidle']},
                        seconds={'type': 'integer', 'minimum': 1}, timeout_s={'type': 'integer', 'minimum': 1}, **snap),
                 _bt(br.t_browser_wait)),
            Tool('browser_screenshot', 'Save a screenshot as a file (full page or element ref)'
                 + (' and show it to the model.' if cfg is not None and cfg.vision else '; check content with browser_snapshot.'),
                 _props([], full_page={'type': 'boolean'}, ref=ref, **viewport), _bt(br.t_browser_screenshot)),
            Tool('browser_console', 'Collected console errors/warnings, page errors, failed requests and '
                 'HTTP errors of the browser session.',
                 _props([], kinds={'type': 'array', 'items': {'type': 'string', 'enum': [
                     'error', 'warning', 'pageerror', 'requestfailed', 'http', 'dialog', 'blocked']}}),
                 _bt(br.t_browser_console)),
            Tool('browser_eval', 'Evaluate a JavaScript expression in the page (e.g. "document.title" or '
                 '"() => localStorage.length"); with ref: the function gets the element ("el => el.value"). Result as JSON.',
                 _props(['expression'], expression=s, ref=ref), _bt(br.t_browser_eval)),
        ]
    tools += [
        Tool('notes_write', 'Rewrite your own notepad (working state as Markdown) in full; it survives every '
             'context boundary verbatim. Keep results and decisions (values, file:line), not just "file read". '
             'Answer: saved plus the system facts (changed files, tests).',
             _props(['text'], text={**s, 'description': 'The whole working state (replaces the previous one).'}), t_notes_write,
             loose=frozenset({'text'})),
        Tool('finish', 'Finish the work. The answer is the result of the final check.',
             _props(['summary', 'result'],
                    summary={**s, 'description': 'Honest report: what was done, how it was checked.'},
                    result={'type': 'string', 'enum': list(RESULTS),
                            'description': '; '.join(f'{value} = {meaning}' for value, meaning in RESULTS.items()) + '.'},
                    changed_files={'type': 'array', 'items': {'type': 'string'},
                                   'description': 'Exactly the files this task changed, created or deleted '
                                                  '(paths relative to the repository as in git_status), not those of earlier '
                                                  'tasks of the session. Empty for no_change_needed.'},
                    blockers={'type': 'array', 'items': {'type': 'string'},
                              'description': 'Only what leaves the task undone or needs the human '
                                             '(decision, permission, missing information; red tests). Every entry '
                                             'makes the task open. Leave empty when done.'},
                    hints={'type': 'array', 'items': {'type': 'string'},
                           'description': 'Hints that do not block completion: observations, side issues '
                                          '(e.g. favicon 404), environment problems that existed before.'}),
             t_finish, prepare=read_finish),
    ]
    for remote in (mcp.tools if mcp is not None else []):
        tools.append(Tool(remote.wire, remote.description, remote.parameters, _mcp_handler(mcp, remote),
                          mutates=True, free_args=remote.parameters.get('additionalProperties') is not False,
                          readonly=getattr(remote, 'readonly', False)))
    return Registry(tools)


def _mcp_handler(hub: Any, remote: Any) -> Callable[[ToolContext, dict], str]:
    def call(ctx: ToolContext, a: dict) -> str:
        try:
            return hub.call(remote.server, remote.name, a)
        except RuntimeError as err:
            raise ToolError(str(err)) from None
    return call
