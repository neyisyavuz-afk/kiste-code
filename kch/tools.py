"""The coding tools: one registry, precise schemas, small paged results, correcting errors.

Rules every tool follows:
* Results are small and paged (``offset``/``limit``); a short view names how much more there is
  and the exact next call (``… weitere 120: search(..., offset=51)``).
* A refusal or error names the value received and what is allowed, so the model can correct
  instead of trying again blindly.
* File access stays inside the repository (``Workspace``); risky shell commands need a human.

The registry pattern (name -> schema + handler, argument validation before dispatch) follows
Hermes-Agent ``tools/registry.py``, reduced to what a coding run needs.
"""
from __future__ import annotations

import dataclasses
import difflib
import glob as globmod
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from .notepad import Notepad
from .sandbox import Shell, Workspace, git_guard
from .storage import OutputStore, page_lines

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
    changed_during: list = field(default_factory=list)  # files that existed and changed while the run ran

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
    refused: list = field(default_factory=list)   # actions kch refused (permissions), named in the report
    red_before: Optional[list] = None             # L2: failed test ids of runs before the task's first change
    probes: list = field(default_factory=list)    # P1: checks beyond the test suite (browser layout), see Probe
    epoch: int = 0                                # the running task's epoch (TestRun.epoch); kch counts it up per task

    def task_tests(self) -> list:
        """The test runs of the running task: a green run of an earlier task never proves this one."""
        return [t for t in self.tests if getattr(t, 'epoch', 0) == self.epoch]


def file_hash(path: Path) -> str:
    try:
        return hashlib.sha1(path.read_bytes()).hexdigest()
    except (FileNotFoundError, IsADirectoryError):
        return 'deleted'


def git(ws: Workspace, *args: str) -> subprocess.CompletedProcess:
    # Before git reads .git/config: entries that execute programs (planted from inside the sandbox,
    # also delayed by a background process) are removed; core.fsmonitor is off in any case.
    git_guard(ws.repo).check()
    return subprocess.run(['git', '-c', 'core.quotepath=off', '-c', 'core.fsmonitor=false', *args], cwd=ws.repo,
                          capture_output=True, text=True, errors='replace', env=git_env(ws))


def git_env(ws: Workspace) -> Optional[dict]:
    """Environment of a git call: the shadow Git of a folder without its own, else the process's own."""
    return {**os.environ, **ws.git_env} if ws.git_env else None


_ARTIFACT_PARTS = {'__pycache__', '.pytest_cache', '.mypy_cache', '.ruff_cache'}
# Environments and caches inside the repository are never a change of the project, also without a
# .gitignore: git status does not even list them (a venv or node_modules has thousands of files).
EMPTY_TREE = '4b825dc642cb6eb9a060e54bf8d69288fbee4904'  # base of a task that starts before the first commit
ENV_DIRS = ('.venv', 'venv', 'node_modules', '__pycache__', '.mypy_cache', '.pytest_cache', '.ruff_cache',
            '.tox', '.nox', '.eggs')
ENV_PATHSPEC = ['.'] + [f':(exclude,glob)**/{d}/**' for d in ENV_DIRS]
# Build output: ignored while untracked, unless the directory holds versioned files (then it is source).
BUILD_DIRS = {'dist', 'build', 'target', '.next', '.nuxt', '.turbo', '.parcel-cache', '.gradle', 'htmlcov'}


def _is_build_artifact(path: str) -> bool:
    """Interpreter caches a test run leaves behind are no change of the run (even without .gitignore)."""
    parts = path.split('/')
    return path.endswith(('.pyc', '.pyo')) or any(p in _ARTIFACT_PARTS for p in parts)


class _UntrackedFilter:
    """Untracked paths inside an environment (any directory with a pyvenv.cfg, a *.egg-info) or an
    unversioned build directory."""

    def __init__(self, ws: Workspace):
        self.ws = ws
        self.cache: dict[str, bool] = {}

    def _dir_is_env(self, prefix: str) -> bool:
        if prefix not in self.cache:
            name = prefix.rsplit('/', 1)[-1]
            full = self.ws.repo / prefix
            env = (full / 'pyvenv.cfg').is_file() or name.endswith('.egg-info')
            if not env and name in BUILD_DIRS:
                env = not git(self.ws, 'ls-files', '-z', '--', prefix).stdout
            self.cache[prefix] = env
        return self.cache[prefix]

    def skip(self, path: str) -> bool:
        parts = path.split('/')[:-1]
        return any(self._dir_is_env('/'.join(parts[:i + 1])) for i in range(len(parts)))


def changed_files(ws: Workspace, committed: bool = True) -> list[str]:
    """Changed, staged, deleted and untracked files (respecting .gitignore; environments and caches
    never count). ``committed``: also files the current task changed in commits since its start
    (``ws.base_commit``), so a commit the human asked for still counts as the task's change."""
    proc = git(ws, 'status', '--porcelain=v1', '-uall', '-z', '--', *ENV_PATHSPEC)
    paths: list[str] = []
    items = proc.stdout.split('\0')
    untracked = _UntrackedFilter(ws)
    i = 0
    while i < len(items):
        item = items[i]
        if len(item) > 3:
            status, path = item[:2], item[3:]
            if not _is_build_artifact(path) and not (status == '??' and untracked.skip(path)):
                paths.append(path)
            if status[0] in 'RC':
                i += 1  # skip the source path of a rename/copy
        i += 1
    if committed and ws.base_commit:
        diff = git(ws, 'diff', '--name-only', '-z', '--no-renames', ws.base_commit, '--', *ENV_PATHSPEC)
        if diff.returncode == 0:
            paths += [p for p in diff.stdout.split('\0') if p and not _is_build_artifact(p)]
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
    return (int(count) if count.isdigit() else 0), sorted(p for p in files if p)


PATHS_SHOWN = 30  # paths named in a fact line; the count is always exact


def path_list(paths, shown: int = PATHS_SHOWN, empty: str = 'nichts') -> str:
    """A count plus the first ``shown`` paths, e.g. "3 Dateien: a.py, b.py, c.py"."""
    paths = sorted(paths)
    if not paths:
        return empty
    head = ', '.join(paths[:shown])
    noun = 'Datei' if len(paths) == 1 else 'Dateien'
    if len(paths) <= shown:
        return f'{len(paths)} {noun}: {head}'
    return f'{len(paths)} {noun}, die ersten {shown}: {head} (+{len(paths) - shown} weitere, git_status zeigt alle)'


def take_snapshot(ws: Workspace) -> dict:
    return {p: file_hash(ws.repo / p) for p in changed_files(ws)}


@dataclass
class Probe:
    """A verification entry beside the test runs (P1): what was checked, its scope, the result and the file state
    it holds for – read by the final check, the boundary facts and the report from this one place."""
    step: int
    kind: str          # browser
    target: str        # URL (browser)
    scope: str         # viewport WxH (browser)
    result: str        # the facts in one line, e.g. "kein Überlauf · Überlappungen: keine"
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
    read_candidate: Optional[tuple] = None
    read_seen: dict = field(default_factory=dict)  # P3 measurement: (path, offset, limit) -> hash of every read answer
    reread: bool = False                           # this read_file gave content again that was read before unchanged
    edit_hint_shown: bool = False                  # P2: the edit advice of a long file's first read (per segment)
    turn_room: int = 0                             # characters left of the step's budget for this result (Agent)
    mutations: list = field(default_factory=list)  # P2: trace records of the file changes of the current call
    baseline: Optional[dict] = None  # snapshot at the task's start (Agent): a test run on it is "before the first change"
    progress: Optional[Callable[[], str]] = None        # the system facts next to the notepad (Agent)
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

    def schema(self) -> dict:
        return {'type': 'function', 'function': {
            'name': self.name, 'description': self.description, 'parameters': self.parameters}}


def _props(required: list[str] | None = None, **props: dict) -> dict:
    return {'type': 'object', 'properties': props, 'required': required or [],
            'additionalProperties': False}


_TYPE_NAMES = {'string': 'Text', 'integer': 'ganze Zahl', 'boolean': 'true/false',
               'array': 'Liste', 'object': 'Objekt'}


def _coerce_arg(tool: str, name: str, value: Any, spec: dict) -> Any:
    if not isinstance(spec, dict):  # a boolean schema (MCP): anything goes
        return value
    kind = spec.get('type')
    if isinstance(kind, list):  # union: accept as is
        return value
    if kind == 'integer':
        if isinstance(value, bool) or not isinstance(value, (int, str, float)):
            raise ToolError(f'{tool}: {name} erhalten {value!r}; erlaubt: ganze Zahl')
        try:
            number = float(str(value).strip()) if not isinstance(value, int) else value
        except ValueError:
            raise ToolError(f'{tool}: {name} erhalten {value!r}; erlaubt: ganze Zahl') from None
        if isinstance(number, float):
            if not number.is_integer():  # never rounded silently: 2.5 lines is no line number
                raise ToolError(f'{tool}: {name} erhalten {value!r}; erlaubt: ganze Zahl (ohne Nachkommastellen)')
            number = int(number)
        low = spec.get('minimum')
        if low is not None and number < low:
            raise ToolError(f'{tool}: {name} erhalten {number}; erlaubt: ≥ {low}')
        return number
    if kind == 'boolean':
        if isinstance(value, bool):
            return value
        text = str(value).strip().lower()
        if text in ('true', '1', 'ja', 'yes'):
            return True
        if text in ('false', '0', 'nein', 'no'):
            return False
        raise ToolError(f'{tool}: {name} erhalten {value!r}; erlaubt: true oder false')
    if kind == 'string':
        if isinstance(value, (dict, list)):
            raise ToolError(f'{tool}: {name} erhalten {type(value).__name__}; erlaubt: Text')
        value = str(value)
        if 'enum' in spec and value not in spec['enum']:
            raise ToolError(f'{tool}: {name} erhalten {value!r}; erlaubt: {", ".join(map(str, spec["enum"]))}')
        return value
    if kind == 'array' and isinstance(value, str):
        try:
            parsed = json.loads(value)
            if isinstance(parsed, list):
                return parsed
        except json.JSONDecodeError:
            pass
        return [value]
    return value


# Parameter names models trained on other harnesses write instead of ours (taken as ours when
# the tool has no such parameter and ours is not given); tool names they invent get a suggestion.
PARAM_ALIASES = {'file_path': 'path', 'filepath': 'path', 'file': 'path', 'filename': 'path',
                 'absolute_path': 'path', 'target_file': 'path', 'old_str': 'old_string', 'old_text': 'old_string',
                 'new_str': 'new_string', 'new_text': 'new_string', 'cmd': 'command', 'regex': 'pattern',
                 'query': 'pattern', 'open_points': 'blockers', 'state': 'text', 'notes': 'text'}
TOOL_SUGGESTIONS = {'bash': 'shell', 'run_shell_command': 'shell', 'execute_command': 'shell', 'terminal': 'shell',
                    'run_command': 'shell', 'grep': 'search', 'grep_search': 'search', 'list_files': 'glob',
                    'list_directory': 'glob', 'ls': 'glob', 'find_files': 'glob', 'view': 'read_file',
                    'cat': 'read_file', 'open_file': 'read_file', 'str_replace': 'edit_file',
                    'str_replace_editor': 'edit_file', 'replace': 'edit_file', 'create_file': 'write_file',
                    'patch': 'apply_patch', 'todo_write': 'notes_write', 'attempt_completion': 'finish',
                    'task_complete': 'finish'}


# Invented tools whose nearest name would mislead (notes_read → notes_write would replace the notes): the fact instead.
TOOL_FACTS = {'notes_read': ' Der Notizblock hat kein Lesewerkzeug: er steht nach jeder Kontextgrenze wörtlich im Kontext '
                            '(notes_write ersetzt ihn ganz; ältere Werkzeugausgaben: read_output).'}


def _suggest(name: str, choices) -> str:
    if name.lower() in TOOL_FACTS:
        return TOOL_FACTS[name.lower()]
    choices = list(choices)
    hit = TOOL_SUGGESTIONS.get(name.lower())
    close = [hit] if hit in choices else difflib.get_close_matches(name, choices, n=2, cutoff=0.6)
    return f' Meintest du {" oder ".join(close)}?' if close else ''


class Registry:
    def __init__(self, tools: list[Tool]):
        self.tools = {t.name: t for t in tools}

    def schemas(self) -> list[dict]:
        return [t.schema() for t in self.tools.values()]

    def parse(self, name: str, raw_args: str) -> tuple[Tool, dict]:
        tool = self.tools.get(name)
        if tool is None:
            raise ToolError(f'Unbekanntes Werkzeug {name!r};{_suggest(name, self.tools)} erlaubt: {", ".join(self.tools)}')
        try:
            args = json.loads(raw_args, strict=False) if raw_args and raw_args.strip() else {}
        except json.JSONDecodeError as err:
            near = raw_args[max(0, err.pos - 30):err.pos + 30]
            raise ToolError(f'{name}: Argumente sind kein gültiges JSON (Zeichen {err.pos + 1}, nahe {near!r}): '
                            f'{err.msg}. Nichts ausgeführt. Erlaubt: ein JSON-Objekt mit '
                            f'{", ".join(tool.parameters["properties"])}') from None
        if not isinstance(args, dict):
            raise ToolError(f'{name}: Argumente erhalten {type(args).__name__}; erlaubt: JSON-Objekt')
        props = tool.parameters['properties']
        if name == 'notes_write':
            args = _old_notes_args(args)
        for key in [k for k in args if k not in props]:
            alias = PARAM_ALIASES.get(key)
            if alias in props and alias not in args:
                args[alias] = args.pop(key)
            elif alias in props and isinstance(args[alias], list) and isinstance(args[key], list):
                args[alias] = args[alias] + args.pop(key)  # both given (open_points + blockers): one list
        unknown = [k for k in args if k not in props]
        if unknown and not tool.free_args:
            hints = [f'{k} -> {m[0]}' for k in unknown if (m := difflib.get_close_matches(k, props, n=1, cutoff=0.6))]
            raise ToolError(f'{name}: unbekannte Parameter {", ".join(unknown)}; erlaubt: {", ".join(props)}'
                            + (f' (Meintest du {", ".join(hints)}?)' if hints else ''))
        missing = [k for k in tool.parameters.get('required', []) if k not in args or args[k] is None]
        if missing:
            needs = ', '.join(f'{k} ({_TYPE_NAMES.get(t, "Wert") if isinstance(t := (props[k] or {}).get("type") if isinstance(props[k], dict) else None, str) else "Wert"})'
                              for k in missing)
            raise ToolError(f'{name}: Pflichtparameter fehlt: {needs}')
        clean = {k: v if k in tool.loose else _coerce_arg(name, k, v, props.get(k, {}))
                 for k, v in args.items() if v is not None}
        return tool, clean


def _old_notes_args(args: dict) -> dict:
    """notes_write of 0.3 (state={…}, add=[…], retire=[…]): the sections of ``state`` are replaced or added in
    the text and ``add`` goes to "## Notizen" – the rest of the notes stays (notepad.OldSections); ``retire``
    has no place in a text notepad and is dropped. The call works instead of failing."""
    state = args.get('state')
    if 'add' not in args and 'retire' not in args and not isinstance(state, dict):
        return args
    from .notepad import OldSections
    args = dict(args)
    args.pop('retire', None)
    added = args.pop('add', None)
    items = added if isinstance(added, list) else ([] if added is None else [added])
    lines = [item if isinstance(item, str) else json.dumps(item, ensure_ascii=False) for item in items]
    if isinstance(state, dict) and 'text' not in args:
        args.pop('state')
        args['text'] = OldSections(state, lines)
    elif lines:
        key = 'text' if 'text' in args or not any(k in args for k in ('state', 'notes')) else \
            ('state' if 'state' in args else 'notes')
        base = args.get(key)
        args[key] = '\n'.join(([base.rstrip()] if isinstance(base, str) and base.strip() else []) + lines)
    return args


# ---- helpers -----------------------------------------------------------------------------------
def _diff(rel: str, before: str, after: str) -> str:
    lines = list(difflib.unified_diff(before.splitlines(keepends=True), after.splitlines(keepends=True),
                                      f'a/{rel}', f'b/{rel}', n=2))
    if not lines:
        return '(keine Änderung)'
    text = ''.join(l if l.endswith('\n') else l + '\n' for l in lines)
    return text.rstrip('\n')


def syntax_problem(path: Path) -> Optional[str]:
    """A deterministic syntax check for files whose format the standard library can parse."""
    if not path.is_file():
        return None
    try:
        text = path.read_text(encoding='utf-8')
    except UnicodeDecodeError:
        return None
    return syntax_problem_text(text, path.suffix.lower(), str(path))


def syntax_problem_text(text: str, suffix: str, name: str = '<text>') -> Optional[str]:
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
        return f'Zeile {err.lineno}: {err.msg}'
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
        return f'\nHinweis: Syntaxfehler bestand schon vor dieser Änderung: {problem}'
    return f'\nACHTUNG Syntaxfehler: {problem}'


def _read_text(full: Path, rel: str) -> str:
    """Read text for display, replacing undecodable bytes."""
    if full.is_dir():
        raise ToolError(f'path {rel!r} ist ein Verzeichnis; erlaubt: Datei. Inhalt mit glob(path={rel!r})')
    return _decode_text(full.read_bytes(), rel, for_edit=False)


def _decode_text(data: bytes, rel: str, for_edit: bool = True) -> str:
    if b'\0' in data[:8192]:
        raise ToolError(f'{rel!r} ist eine Binärdatei ({len(data)} Bytes); erlaubt: Textdateien')
    try:
        return data.decode('utf-8')
    except UnicodeDecodeError as err:
        if for_edit:
            raise ToolError(f'{rel!r} ist nicht UTF-8 kodiert (Byte {err.start}); nichts geändert. edit_file bearbeitet nur '
                            'UTF-8 (andere Bytes würden zerstört). Alternative: write_file mit dem vollständigen neuen Inhalt '
                            'oder Umwandeln per shell (z. B. iconv).') from None
        return data.decode('utf-8', 'replace')


def is_utf8(full: Path) -> bool:
    try:
        full.read_bytes().decode('utf-8')
        return True
    except (UnicodeDecodeError, OSError):
        return False


def split_eol(content: str) -> tuple[str, bool]:
    """(content with LF line ends, whether the file is purely CRLF). Models write LF; matching and
    replacing happen on LF text, the file keeps its CRLF (mixed files stay as they are)."""
    crlf = '\r\n' in content and content.count('\r\n') == content.count('\n')
    return (content.replace('\r\n', '\n') if crlf else content), crlf


def join_eol(text: str, crlf: bool) -> str:
    return text.replace('\r\n', '\n').replace('\n', '\r\n') if crlf else text


# Typographic variants a model (or a copied doc) writes instead of ASCII; from Hermes-Agent
# ``tools/fuzzy_match.py`` UNICODE_MAP (MIT).
UNICODE_MAP = {'\u201c': '"', '\u201d': '"', '\u2018': "'", '\u2019': "'", '\u2014': '--', '\u2013': '-',
               '\u2026': '...', '\u00a0': ' ', '\u2212': '-', '\u202f': ' ', '\u3000': ' ',
               **{chr(c): ' ' for c in range(0x2000, 0x200b)}}


def _unicode_ascii(text: str) -> str:
    for char, repl in UNICODE_MAP.items():
        text = text.replace(char, repl)
    return text


def _match_lines(content: str, old: str, norm=str.strip) -> list[tuple[int, int]]:
    """Line windows equal to ``old`` when each line is compared after ``norm`` (default: strip)."""
    lines = content.splitlines()
    target = [norm(l) for l in old.strip('\n').splitlines()]
    if not target or not any(target):
        return []
    n = len(target)
    return [(i, i + n) for i in range(len(lines) - n + 1)
            if [norm(l) for l in lines[i:i + n]] == target]


def _closest(content: str, old: str) -> str:
    lines = content.splitlines()
    want = old.strip('\n').splitlines()
    n = max(1, len(want))
    if not lines or len(lines) > 20000:
        return ''
    best, best_i = 0.0, 0
    joined = '\n'.join(want)
    for i in range(0, max(1, len(lines) - n + 1)):
        ratio = difflib.SequenceMatcher(None, joined, '\n'.join(lines[i:i + n])).quick_ratio()
        if ratio > best:
            best, best_i = ratio, i
    if best < 0.4:
        return ''
    excerpt = '\n'.join(f'{best_i + k + 1:>5}| {l}' for k, l in enumerate(lines[best_i:best_i + n][:15]))
    return f' Ähnlichste Stelle ab Zeile {best_i + 1} (Ähnlichkeit {best:.2f}):\n{excerpt}'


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
    return (f'{header}\n{head}\n…[gekürzt: {total - shown + (1 if partial else 0)} weitere Zeilen; vollständig als '
            f'{ident} gespeichert. Weiter mit {nxt}]')


# ---- handlers ----------------------------------------------------------------------------------
def t_read_file(ctx: ToolContext, a: dict) -> str:
    full = ctx.ws.resolve(a['path'], must_exist=True)
    rel = ctx.ws.rel(full)
    text = _read_text(full, rel)
    ctx.facts.known[rel] = file_hash(full)
    total = text.count('\n') + (0 if text.endswith('\n') or not text else 1)
    offset, limit = a.get('offset', 1), a.get('limit', DEFAULT_READ_LIMIT)
    if total == 0:
        return f'{rel}: leere Datei'
    if offset > total:
        raise ToolError(f'read_file: offset erhalten {offset}; erlaubt: 1–{total} ({rel} hat {total} Zeilen)')
    key, digest = (rel, offset, limit), file_hash(full)
    known = ctx.reads.get(key)
    if known and known[0] == digest:
        return f'{known[2]}: unverändert seit Schritt {known[1]}, die Antwort von damals steht oben im Verlauf.'
    ctx.read_candidate = (key, digest)
    ctx.reread = ctx.read_seen.get(key) == digest  # P3 measurement: the same content again (left the context)
    ctx.read_seen[key] = digest
    page, first, last, _ = page_lines(text, offset, limit, ctx.inline_chars - 400, line_overhead=7,
                                      rest=f"; Rest per shell: sed -n '{{line}}p' {_shq(rel)} | cut -c{{col}}-")
    numbered = '\n'.join(f'{first + i:>5}| {line}' for i, line in enumerate(page.split('\n')))
    head = f'{rel} Zeilen {first}–{last} von {total}'
    if ctx.read_candidate is not None:
        ctx.read_candidate = (*ctx.read_candidate, head)
    if total >= REWRITE_MIN_LINES and not ctx.edit_hint_shown:
        from .prompt import EDIT_HINT  # P2: said before a change of a long file, not only after a rewrite
        ctx.edit_hint_shown = True
        head += ' ' + EDIT_HINT
    if '\ufffd' in page and not is_utf8(full):
        head += ' (Hinweis: Datei ist nicht UTF-8, unlesbare Bytes als \ufffd gezeigt; nicht mit edit_file bearbeitbar)'
    more = total - last
    tail = f'\n… weitere {more} Zeilen: read_file(path={rel!r}, offset={last + 1})' if more > 0 else ''
    return f'{head}\n{numbered}{tail}'


def t_write_file(ctx: ToolContext, a: dict) -> str:
    full = ctx.ws.resolve(a['path'])
    rel = ctx.ws.rel(full)
    if full.is_dir():
        raise ToolError(f'path {rel!r} ist ein Verzeichnis; erlaubt: Dateipfad')
    original = file_state(full)
    existed = original is not None
    before = original.data.decode('utf-8', 'replace') if original else ''
    guard = ''
    if existed and ctx.cfg.write_guard and ctx.facts.known.get(rel) != file_hash(full):
        # Never a refusal (it would only cost a step): the unknown content is kept as a stored
        # output, and the model is told to check what it replaced.
        why = 'seit deinem Lesen geändert (vom Menschen?)' if rel in ctx.facts.known else 'in diesem Lauf nicht gelesen'
        ident = ctx.store.put(before, f'vorheriger Inhalt von {rel}')
        ctx.facts.stored += 1
        guard = (f'\nHinweis: {rel} war {why}; der vorherige Inhalt liegt als {ident} '
                 f"(read_output(id='{ident}')) – Diff unten prüfen, ob nichts Wichtiges verloren ging.")
    content = a['content']
    if before and '\r' not in content and split_eol(before)[1]:
        content = join_eol(content, True)  # an existing CRLF file stays CRLF
    old = split_eol(before)[0]
    after = FileState(content.encode(), original.mode if original else None)
    changes = commit(ctx, 'write_file', [Mutation(full, rel, original, after, len(a['content']))])
    facts = edit_facts(ctx, rel, old, a['content'])
    if not existed:
        # H2: a new file is not echoed back (the model just wrote it): its size, syntax and outline.
        return f'{new_file_summary(rel, a["content"], full)}{facts}{changes.warning}'
    kind = 'geändert' if before else 'neu angelegt'
    return (f'{rel} {kind} ({len(a["content"])} Zeichen).{guard}{_note_syntax(full, before)}'
            f'{rewrite_hint(rel, old, changes[rel])}{facts}\n{rewrite_diff(ctx, rel, old, a["content"])}{changes.warning}')


# P3: a rewritten existing file is not echoed back whole either (the model just wrote it): a diff up to this many
# lines comes as it is, a larger one as its overview (files, +/−, hunks) with the call that shows it.
REWRITE_DIFF_LINES = 60


def rewrite_diff(ctx: ToolContext, rel: str, before: str, after: str) -> str:
    diff = _diff(rel, before, after)
    if diff.count('\n') < REWRITE_DIFF_LINES:
        return diff
    ident = ctx.store.put(diff, f'Diff dieses Aufrufs für {rel}')
    ctx.facts.stored += 1
    return (diff_overview(diff).split('\n', 1)[1]
            + f"\n(Vollständiger Diff dieses Aufrufs: read_output(id={ident!r}))")


@dataclass(frozen=True)
class FileState:
    data: bytes
    mode: Optional[int]  # None only for a new file, whose create mode follows umask


def file_state(path: Path) -> Optional[FileState]:
    # The workspace already resolved the path. Detect a replacement by a symlink.
    if path.resolve() != path:
        raise ToolError(f'{path}: Pfad wurde während der Planung geändert.')
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        with os.fdopen(fd, 'rb') as stream:
            mode = os.fstat(stream.fileno()).st_mode
            if not stat.S_ISREG(mode):
                raise ToolError(f'{path}: erwartet wird eine reguläre Datei')
            return FileState(stream.read(), stat.S_IMODE(mode))
    except FileNotFoundError:
        return None


def edit_state(path: Path, rel: str) -> FileState:
    original = file_state(path)
    if original is None:
        raise ToolError(f'{rel}: Datei existiert nicht.')
    return original


@dataclass
class Mutation:
    path: Path
    rel: str
    before: Optional[FileState]
    after: Optional[FileState]
    sent: int = 0


def _changed_lines(before: str, after: str) -> tuple[int, int, int]:
    ops = difflib.SequenceMatcher(None, before.splitlines(), after.splitlines()).get_opcodes()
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
            raise ToolError('Ausgangsstand hat sich seit der Planung geändert')

    try:
        for m in plan:
            if m.path.resolve() != m.path:
                raise ToolError('Pfad wurde während der Planung geändert')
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
            work = Path(tempfile.mkdtemp(prefix='.kch-', dir=m.path.parent))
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
        error = f'{tool}: Schreiben fehlgeschlagen ({err or type(err).__name__})'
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
                    raise ToolError('Pfad wurde nach dem Schreiben geändert')
                if entry.before is None:
                    entry.path.unlink()
                else:
                    os.replace(work / 'before', entry.path)
                preserved.discard(work)
            except BaseException as rollback_error:  # also a second Ctrl-C: the backup stays, named below
                if not isinstance(rollback_error, (OSError, ToolError)) and interruption is None:
                    interruption = rollback_error
                failed.append(f'{entry.rel} ({rollback_error or type(rollback_error).__name__}; Sicherung: {work / "before"})')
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
        message = error or f'{tool}: Dateiänderungen geschrieben'
        if failed:
            message += '; Teil-Rollback, nicht wiederhergestellt: ' + ', '.join(failed) + '.'
        elif error:
            message += '; alle Änderungen dieses Aufrufs zurückgenommen.' if applied else '; nichts geschrieben.'
        if cleanup:
            message += ' Aufräumen fehlgeschlagen: ' + ', '.join(cleanup) + '.'
        if interruption is not None:
            interruption.add_note(message)
            raise interruption
        raise ToolError(message)

    if cleanup:
        changes.warning = '\nWarnung: Aufräumen fehlgeschlagen: ' + ', '.join(cleanup) + '.'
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
    """'neu, 120 Zeilen, Syntax ok' plus the outline of the new file (H2; read_file shows the content)."""
    from .codetools import outline_entries
    lines = content.count('\n') + (0 if content.endswith('\n') or not content else 1)
    problem = syntax_problem(full)
    suffix = full.suffix.lower()
    checked = suffix in SYNTAX_CHECKED or (suffix in ('.yaml', '.yml') and _has_yaml())
    syntax = f', ACHTUNG Syntaxfehler: {problem}' if problem else (', Syntax ok' if checked else '')
    entries, _method = outline_entries(content, suffix)
    outline = ('\nGliederung (zeile[-ende] symbol):\n' + '\n'.join(entries)) if entries else ''
    return f'{rel} neu angelegt: {lines} Zeilen, {len(content)} Zeichen{syntax}.{outline}'


def _has_yaml() -> bool:
    import importlib.util
    return importlib.util.find_spec('yaml') is not None


def edit_facts(ctx: 'ToolContext', rel: str, before: str, after: Optional[str]) -> str:
    """H5: what the edit introduced according to the AST (and ruff), '' when nothing."""
    from .facts import edit_facts as facts
    return facts(rel, before, after, ctx.ws.repo)


REWRITE_MIN_LINES = 30   # a file this long rewritten for a small change gets the edit hint
REWRITE_SHARE = 0.4      # "small": at most this share of its lines changed


def rewrite_hint(rel: str, before: str, changed: int) -> str:
    """An existing file rewritten as a whole although only a part changed: name the numbers (feedback, never a
    refusal; the advice itself is said before, at the first read of a long file: prompt.EDIT_HINT)."""
    old = before.splitlines()
    if len(old) < REWRITE_MIN_LINES:
        return ''
    if not changed or changed > len(old) * REWRITE_SHARE:
        return ''
    from .prompt import REWRITE_FACT
    return REWRITE_FACT.format(rel=rel, lines=len(old), changed=changed)


def apply_edit(content: str, old: str, new: str, replace_all: bool, rel: str, tool: str = 'edit_file') -> tuple[str, str]:
    """One exact replacement (whitespace-tolerant fallback); returns (updated, note) or raises ToolError."""
    if not old:
        raise ToolError(f'{tool}: old_string erhalten ""; erlaubt: vorhandener Text (für neue Dateien write_file)')
    if old == new:  # nothing to change: a success without a write, as long as the text is there
        if old in content or _match_lines(content, old) or _match_lines(content, old, lambda l: _unicode_ascii(l).strip()):
            return content, ' (old_string und new_string gleich: nichts zu ändern)'
        raise ToolError(f'{tool}: old_string nicht gefunden in {rel} (old_string und new_string sind gleich).'
                        f'{_closest(content, old)}')
    count = content.count(old)
    if count > 1 and not replace_all:
        starts = [content.count('\n', 0, m.start()) for m in re.finditer(re.escape(old), content)]
        where = ', '.join(str(n + 1) for n in starts[:20]) + (' …' if len(starts) > 20 else '')
        raise ToolError(f'{tool}: old_string kommt {count}× vor (Zeilen {where}); nichts geändert. Fundstellen (Zeile davor, Treffer, '
                        f'Zeile danach):\n{hit_excerpts(content, starts, old.count(chr(10)) + 1)}\n'
                        'Erlaubt: old_string um eine Nachbarzeile erweitern, die nur an der gemeinten Stelle steht '
                        '(kurz halten), oder replace_all=true')
    if count:
        return (content.replace(old, new) if replace_all else content.replace(old, new, 1)), ''
    windows = _match_lines(content, old)
    note = ' (Treffer mit abweichenden Leerzeichen/Einrückung; Einrückung angepasst)'
    if not windows:
        windows = _match_lines(content, old, lambda l: _unicode_ascii(l).strip())
        note = ' (Treffer erst nach Angleichen typografischer Zeichen wie „“ – \u00a0; Einrückung angepasst)'
    if len(windows) != 1:
        if len(windows) > 1:
            where = ', '.join(str(s + 1) for s, _ in windows[:8])
            raise ToolError(f'{tool}: old_string passt nur mit abweichenden Leerzeichen und dann '
                            f'{len(windows)}× (Zeilen {where}); erlaubt: eindeutiger, exakter old_string')
        raise ToolError(f'{tool}: old_string nicht gefunden in {rel}.{_closest(content, old)}\n'
                        f'Text exakt aus read_file übernehmen (ohne Zeilennummern-Präfix).')
    start, end = windows[0]
    lines = content.splitlines(keepends=True)
    file_indent = re.match(r'\s*', lines[start]).group(0)
    old_first = next(l for l in old.strip('\n').splitlines() if l.strip())
    old_indent = re.match(r'\s*', old_first).group(0)
    new_lines = new.strip('\n').splitlines()
    if file_indent != old_indent:
        new_lines = [file_indent + l[len(old_indent):] if l.startswith(old_indent) else l
                     for l in new_lines]
    ending = '\n' if lines[end - 1].endswith('\n') else ''
    updated = ''.join(lines[:start]) + '\n'.join(new_lines) + ending + ''.join(lines[end:])
    return updated, note


HITS_SHOWN = 5


def hit_excerpts(content: str, starts: list[int], span: int) -> str:
    """The places of a repeated old_string with a neighbour line each side (0-based start lines), so a short
    unique anchor can be picked without reading the file again."""
    lines = content.splitlines()
    out = []
    for start in starts[:HITS_SHOWN]:
        rows = range(max(start - 1, 0), min(start + span + 1, len(lines)))
        out.append('\n'.join(f'{n + 1:>5}{"*" if start <= n < start + span else " "}| {lines[n][:160]}' for n in rows))
    more = f'\n… {len(starts) - HITS_SHOWN} weitere (Zeilen {", ".join(str(s + 1) for s in starts[HITS_SHOWN:][:20])})' \
        if len(starts) > HITS_SHOWN else ''
    return '\n  --\n'.join(out) + more


def _lf(text: str) -> str:
    return text.replace('\r\n', '\n')


def t_edit_file(ctx: ToolContext, a: dict) -> str:
    full = ctx.ws.resolve(a['path'], must_exist=True)
    rel = ctx.ws.rel(full)
    original = edit_state(full, rel)
    raw = _decode_text(original.data, rel)
    content, crlf = split_eol(raw)
    updated, note = apply_edit(content, _lf(a['old_string']), _lf(a['new_string']), bool(a.get('replace_all')), rel)
    if updated == content:
        return f'{rel} unverändert{note}.'
    after = FileState(join_eol(updated, crlf).encode(), original.mode)
    changes = commit(ctx, 'edit_file', [Mutation(full, rel, original, after,
                                       len(a['old_string']) + len(a['new_string']))])
    return (f'{rel} geändert{note}.{_note_syntax(full, content)}{edit_facts(ctx, rel, content, updated)}\n'
            f'{_diff(rel, content, updated)}{changes.warning}')


def _walk(root: Path, base: Path):
    for path in sorted(root.rglob('*')):
        rel_parts = path.relative_to(base).parts
        if any(p in _SKIP_DIRS for p in rel_parts):
            continue
        try:
            path.resolve().relative_to(base)
        except ValueError:
            continue  # a symlink pointing outside the repository is not listed
        if path.is_file():
            yield path


def t_symbol(ctx: ToolContext, a: dict, root: Path) -> str:
    """search with symbol=NAME: where a name is defined and where it is used (no context blocks)."""
    from .codetools import symbol_rows
    name = a['symbol'].strip()
    if not re.fullmatch(r'[A-Za-z_$][\w$]*', name):
        raise ToolError(f'search: symbol erhalten {name!r}; erlaubt: ein Bezeichner (z. B. "parse_row", "Invoice"), '
                        'für Text/Regex pattern=')
    defs, refs, method = symbol_rows(ctx, root, name, a.get('glob') or '')
    if not defs and not refs:
        return f'Symbol {name!r}: 0 Treffer unter {ctx.ws.rel(root)}'
    rows = ([f'Definition {d}' for d in defs] + [f'Referenz {r}' for r in refs])
    offset, limit = a.get('offset', 1), a.get('limit', 100)
    if offset > len(rows):
        raise ToolError(f'search: offset erhalten {offset}; erlaubt: 1–{len(rows)}')
    page = rows[offset - 1: offset - 1 + limit]
    more = len(rows) - (offset - 1 + len(page))
    nxt = _call('search', a, ('symbol', 'path', 'glob', 'limit'), offset=offset + len(page))
    return (f'Symbol {name!r}: {len(defs)} Definitionen, {len(refs)} Referenzen ({method}); Einträge '
            f'{offset}–{offset + len(page) - 1} von {len(rows)}:\n' + '\n'.join(page)
            + (f'\n… weitere {more}: {nxt}' if more > 0 else ''))


def t_search(ctx: ToolContext, a: dict) -> str:
    root = ctx.ws.resolve(a.get('path', '.'), must_exist=True)
    if a.get('symbol'):
        return t_symbol(ctx, a, root)
    if not a.get('pattern'):
        raise ToolError('search: pattern oder symbol fehlt; pattern = Regex/Text, symbol = Name einer Funktion/Klasse/'
                        'Variablen (Definitionen und Referenzen)')
    pattern = a['pattern']
    offset, limit = a.get('offset', 1), a.get('limit', SEARCH_LIMIT)
    warning = ''
    if not a.get('fixed'):
        try:
            re.compile(pattern)
        except re.error as err:
            raise ToolError(f'search: pattern {pattern!r} ist kein gültiger regulärer Ausdruck ({err}); '
                            'erlaubt: Regex oder fixed=true für wörtliche Suche')
    if shutil.which('rg'):
        cmd = ['rg', '--line-number', '--no-heading', '--color=never', '--max-columns=300',
               '--max-columns-preview', '--hidden', '--glob', '!.git']
        if a.get('ignore_case'):
            cmd.append('-i')
        if a.get('fixed'):
            cmd.append('-F')
        if a.get('glob'):
            cmd += ['--glob', a['glob']]
        cmd += ['-e', pattern, str(root)]
        proc = subprocess.run(cmd, capture_output=True, text=True, errors='replace', cwd=ctx.ws.repo)
        if proc.returncode == 2 and not proc.stdout:
            raise ToolError(f'search: {proc.stderr.strip()[:300]}')
        if proc.returncode == 2:  # some files unreadable: keep the hits, name the problem
            warning = f'\n(Hinweis: {proc.stderr.strip().splitlines()[0][:200]})'
        prefix = str(ctx.ws.repo) + '/'
        hits = [l[len(prefix):] if l.startswith(prefix) else l for l in proc.stdout.splitlines()]
    else:
        flags = re.I if a.get('ignore_case') else 0
        rx = re.compile(re.escape(pattern) if a.get('fixed') else pattern, flags)
        hits = []
        for path in _walk(root if root.is_dir() else root.parent, ctx.ws.repo):
            if root.is_file() and path != root:
                continue
            if a.get('glob') and not path.match(a['glob']):
                continue
            try:
                for n, line in enumerate(path.read_text(encoding='utf-8').splitlines(), 1):
                    if rx.search(line):
                        hits.append(f'{ctx.ws.rel(path)}:{n}:{line[:300]}')
            except (UnicodeDecodeError, OSError):
                continue
    hits.sort(key=_hit_key)  # ripgrep searches in parallel: a fixed order keeps offset paging consistent
    total = len(hits)
    if total == 0:
        return f'Keine Treffer für {pattern!r} unter {ctx.ws.rel(root)}{warning}'
    if offset > total:
        raise ToolError(f'search: offset erhalten {offset}; erlaubt: 1–{total}')
    page = hits[offset - 1: offset - 1 + limit]
    more = total - (offset - 1 + len(page))
    nxt = _call('search', a, ('pattern', 'path', 'glob', 'ignore_case', 'fixed', 'limit'), offset=offset + len(page))
    tail = f'\n… weitere {more}: {nxt}' if more > 0 else ''
    return (f'Treffer {offset}–{offset + len(page) - 1} von {total} (datei:zeile:text):\n' + '\n'.join(page)
            + tail + warning)


def _shq(text: str) -> str:
    import shlex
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


def t_shell(ctx: ToolContext, a: dict) -> str:
    command = a['command']
    refusal = ctx.shell.check(command)
    if refusal:
        raise ToolError(refusal)
    before = take_snapshot(ctx.ws) if ctx.baseline is not None else None
    separate = {'separate': True} if a.get('separate_stderr') else {}
    result = ctx.shell.run(command, a.get('timeout_s'), handover=ctx.procs is not None, **separate)
    if result.background is not None:
        from .procs import handed_over
        return handed_over(ctx, result)
    merged = result if result.stderr is None else dataclasses.replace(
        result, output=f'{result.output.rstrip()}\n{result.stderr}'.strip('\n'))
    note = record_shell_tests(ctx, command, merged, before)
    # H: the exit code on top, then a Python traceback condensed (exception + innermost repo frame)
    from .facts import traceback_fact
    fact = traceback_fact(merged.output, ctx.ws.repo)
    note += f'\nFakt: {fact}' if fact else ''
    if result.stderr is not None:
        out, err = result.output.rstrip(), result.stderr.rstrip()
        body = f'stdout:\n{out or "(leer)"}\n\nstderr:\n{err or "(leer)"}'
    else:
        body = result.output.rstrip()  # size handling (store + preview) is the loop's one job
    return (f'exit {result.exit_code}{note}\n{body}' if body else f'exit {result.exit_code} (keine Ausgabe){note}')


def record_shell_tests(ctx: 'ToolContext', command: str, result, before: Optional[dict] = None) -> str:
    """H1: a test run through the shell is a test run (one test truth): recorded like run_tests when the
    command runs tests and its output has a summary line kch can read; else nothing."""
    from . import facts
    if result.interrupted or result.timed_out:
        return ''
    default = ctx.test_command or detect_test_command(ctx.ws.repo)
    if not facts.is_test_command(command, default):
        return ''
    counts, summary = facts.read_run(result.output)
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
                                 counts=counts, failed=[list(f) for f in failed], source='shell', status=status,
                                 changed_during=during), before)
    note = (f' · als Testlauf erfasst: {summary}' + (' (Teilauswahl)' if partial else '')
            + (' · Summenzeile rot, als rot erfasst' if exit_code != result.exit_code else '')
            + (during_note(during) if during else ''))
    if failed:
        note += '\n' + failure_block(ctx, result.output, failed)
    return note


def failure_block(ctx: 'ToolContext', output: str, failed: list) -> str:
    """The failed tests with their cause and (failure_facts) datei:zeile, plus the L2 fact."""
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
    return (f'\nAchtung: während des Laufs geändert: {path_list(during, 10)} – der Lauf belegt den Stand davor; '
            'nach der Änderung erneut testen.')


def record_test_run(ctx: 'ToolContext', run: TestRun, before: dict) -> None:
    """One test truth: every run (run_tests or the shell) goes here. A run over the task's start state (``before`` =
    the snapshot when it started equals the task's baseline) adds its failed ids to ``red_before`` (L2)."""
    run.epoch = ctx.facts.epoch
    ctx.facts.tests.append(run)
    if ctx.baseline is not None and before == ctx.baseline:
        ids = [str(f[0]) for f in run.failed]
        ctx.facts.red_before = list(dict.fromkeys([*(ctx.facts.red_before or []), *ids]))


def red_before_text(ctx: 'ToolContext', failed: list) -> str:
    """'davon schon vor der ersten Änderung rot: …' for the failures of a run (L2)."""
    known = [str(f[0]) for f in failed if str(f[0]) in (ctx.facts.red_before or [])]
    if not known:
        return ''
    return (f'davon schon vor der ersten Änderung dieses Auftrags rot ({len(known)} von {len(failed)}): '
            + ', '.join(known[:10]) + (' …' if len(known) > 10 else ''))


def has_pytest(python: str, repo: Path) -> bool:
    """Whether ``python`` can import pytest (checked outside the repo: a local ``pytest/`` folder is
    no installation). A yes is kept; a no only for a few seconds (the model may install it)."""
    key = str(repo / python) if '/' in python and not os.path.isabs(python) else python
    known = _PYTEST.get(key)
    if known and (known[0] or time.monotonic() - known[1] < 5):
        return known[0]
    if '/' in key and key != sys.executable:
        # An environment's interpreter is writable from the sandbox (repo, ~/.cache): never run it
        # outside, look for the installed package instead.
        env = Path(key).parent.parent
        ok = any(globmod.glob(str(env / lib / 'python*' / 'site-packages' / name))
                 for lib in ('lib', 'lib64') for name in ('pytest', 'pytest-*.dist-info'))
    else:  # python3 on PATH / kch's own interpreter: not writable from the sandbox
        exe = key if '/' in key else (shutil.which(python) or python)
        try:
            ok = subprocess.run([exe, '-c', 'import importlib.util, sys; sys.exit(0 if importlib.util.find_spec("pytest") else 1)'],
                                cwd='/', capture_output=True, timeout=60).returncode == 0
        except (OSError, subprocess.SubprocessError):
            ok = False
    _PYTEST[key] = (ok, time.monotonic())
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
    a Poetry environment outside the project, then python3 and kch's own interpreter if they have pytest."""
    uv_env = os.environ.get('UV_PROJECT_ENVIRONMENT', '')
    for rel in ([uv_env] if uv_env else []) + ['.venv', 'venv', 'env']:
        py = (Path(rel) if os.path.isabs(rel) else repo / rel) / 'bin' / 'python'
        if os.access(py, os.X_OK):
            shown = str(py) if os.path.isabs(rel) else f'{rel}/bin/python'
            return shown, f'Projektumgebung {rel}/'
    poetry = _poetry_python(repo)
    if poetry:
        return poetry, 'Poetry-Umgebung'
    if has_pytest('python3', repo):
        return 'python3', 'System-Python'
    if sys.executable and has_pytest(sys.executable, repo):
        return sys.executable, 'Python von kch (keine Projektumgebung gefunden)'
    return 'python3', 'System-Python'


def _is_pytest_project(repo: Path) -> bool:
    if ((repo / 'pytest.ini').exists() or (repo / 'conftest.py').exists()
            or 'pytest' in _safe_read(repo / 'pyproject.toml') or 'pytest' in _safe_read(repo / 'setup.cfg')
            or 'pytest' in _safe_read(repo / 'tox.ini')):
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
    if origin.startswith(('Projektumgebung', 'Poetry')):
        return (f'pytest fehlt in der {origin} ({python}). Installieren in dieser Umgebung: '
                f'"{python} -m pip install pytest" (mit uv: "uv pip install --python {python} pytest"; '
                'Abhängigkeiten des Projekts ebenso, z. B. -e . oder -r requirements.txt).')
    return ('Keine Projektumgebung (.venv) gefunden und python3 hat kein pytest. Anlegen und installieren: '
            '"python3 -m venv .venv && .venv/bin/python -m pip install pytest" (fehlt das venv-Modul: '
            '"uv venv .venv && uv pip install --python .venv/bin/python pytest"; Abhängigkeiten des Projekts '
            'ebenso, z. B. -e . oder -r requirements.txt) – danach nutzt run_tests .venv/bin/python automatisch.')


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
    import shlex
    quoted = ' '.join(shlex.quote(part) for part in shlex.split(select))
    if command.startswith('npm ') or command.startswith(('pnpm ', 'yarn ')):
        return f'{command} -- {quoted}'
    if command.startswith('go test'):
        if select.startswith(('./', '.')) or '/' in select:
            return command.replace('./...', quoted, 1) if './...' in command else f'{command} {quoted}'
        return f'{command} -run {quoted}'
    return f'{command} {quoted}'


def t_run_tests(ctx: ToolContext, a: dict) -> str:
    base = a.get('command') or ctx.test_command or detect_test_command(ctx.ws.repo)
    if not base:
        raise ToolError('run_tests: kein Testbefehl erkannt (kein pytest/package.json/Cargo.toml/go.mod/Makefile-test); '
                        'erlaubt: command="<testbefehl>" angeben')
    if not a.get('command') and not ctx.test_command:
        problem = missing_test_setup(ctx.ws.repo)
        if problem:  # a clear setup step instead of a red run (and no home-made pytest shim)
            raise ToolError(f'run_tests: nichts ausgeführt ({base}). {problem}')
    command = f'{base} {a["args"]}' if a.get('args') else base
    select = (a.get('select') or '').strip()
    if select:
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
    output = result.output.rstrip()
    partial = bool(select) or is_selection(a, ctx.test_command or detect_test_command(ctx.ws.repo))
    from . import facts
    counts, summary = facts.read_run(output)
    status = facts.run_status(result.exit_code, counts, result.interrupted, result.timed_out)
    snapshot, during = tested_state(ctx, before)
    composite = not partial and bool(_COMPOSITE.search(command))
    failed = facts.parse_failures(output) if status == 'rot' else []
    record_test_run(ctx, TestRun(ctx.facts.step, command, result.exit_code, dict(snapshot), summary, partial=partial,
                                 counts=counts, failed=[list(f) for f in failed], status=status, scope_unknown=composite,
                                 changed_during=during), before if ctx.baseline is not None else None)
    head = f'Tests {facts.STATUS_TEXT[status]} (exit {result.exit_code}, {seconds:.1f}s): {command}'
    if partial:
        head += '\n(Teilauswahl – zählt nicht als ganzer Testlauf)'
    elif composite:
        head += '\n(zusammengesetzter Befehl: welche Tests liefen, ist nicht lesbar – zählt als ganzer Lauf, im Bericht benannt)'
    if status == 'rot' and result.exit_code == 0:
        head += '\n(Summenzeile rot, exit 0 – als rot erfasst)'
    head += '\n' + test_facts_line(ctx, counts, summary)
    if during:
        head += during_note(during)
    if failed:
        head += '\n' + failure_block(ctx, output, failed)
    return f'{head}\n\nAusgabe:\n{green_output(ctx, output, command) if status == "gruen" else output}'


# P3: a green run whose counts kch read needs no progress dots or test-by-test listing in the context: the end of the
# output (summary, warnings) inline, the whole output stored with the call that reads it.
GREEN_TAIL_LINES = 15


def green_output(ctx: 'ToolContext', output: str, command: str) -> str:
    lines = output.splitlines()
    if len(lines) <= GREEN_TAIL_LINES * 2:
        return output
    ident = ctx.store.put(output, f'run_tests {command}'[:120])
    ctx.facts.stored += 1
    return (f'[grün, Zahlen oben; die ersten {len(lines) - GREEN_TAIL_LINES} von {len(lines)} Zeilen gespeichert als {ident}: '
            f"read_output(id='{ident}')]\n" + '\n'.join(lines[-GREEN_TAIL_LINES:]))


def test_facts_line(ctx: 'ToolContext', counts: dict, summary: str = '') -> str:
    """'Fakten: 45 passed · beim Start 42 Tests · neue Testfunktionen +3 (tests/test_x.py +3)' (H1)."""
    from . import facts
    parts = [facts.counts_text(counts) if counts else f'Zusammenfassung: {summary.strip()[:200] or "nicht lesbar"}']
    start = ctx.facts.tests_at_start
    if start is not None:
        parts.append(f'beim Start {start} Tests')
    parts.append(facts.added_text(facts.added_tests(ctx.ws, changed_files(ctx.ws))))
    return 'Fakten: ' + ' · '.join(parts)


def t_git_status(ctx: ToolContext, a: dict) -> str:
    proc = git(ctx.ws, 'status', '--short', '-uall' if ctx.ws.shadow else '--branch', *([] if ctx.ws.shadow else ['-uall']))
    if proc.returncode:
        raise ToolError(f'git_status: {proc.stderr.strip()[:300]}')
    if ctx.ws.shadow:  # a folder without Git: the base is the state at the start of the task
        return '## Ordner ohne Git – Änderungen seit Auftragsbeginn (Schattenkopie)\n' + (proc.stdout.strip() or '(sauber)')
    return proc.stdout.strip() or '(sauber)'


def t_git_diff(ctx: ToolContext, a: dict) -> str:
    args = ['diff', '--no-color', '--no-ext-diff', '--no-textconv']
    if a.get('staged'):
        args.append('--cached')
    path = a.get('path')
    if path:
        args += ['--', ctx.ws.rel(ctx.ws.resolve(path))]
    proc = git(ctx.ws, *args)
    if proc.returncode:
        raise ToolError(f'git_diff: {proc.stderr.strip()[:300]}')
    text = proc.stdout
    scope = ctx.ws.rel(ctx.ws.resolve(path)) if path else ''

    def in_scope(rel: str) -> bool:
        return not scope or scope == '.' or rel == scope or rel.startswith(scope.rstrip('/') + '/')

    untracked = [p for p in changed_files(ctx.ws)
                 if in_scope(p) and git(ctx.ws, 'ls-files', '--error-unmatch', p).returncode]
    for rel in untracked:  # new files appear as a whole-file diff, so they can be checked too
        full = ctx.ws.repo / rel
        if full.is_file():
            try:
                text += _diff(rel, '', full.read_text(encoding='utf-8')).replace(f'--- a/{rel}', '--- /dev/null', 1) + '\n'
            except UnicodeDecodeError:
                text += f'(neue Binärdatei {rel})\n'
    if not text.strip():
        return '(kein Diff)'
    if (not path and 'offset' not in a and 'limit' not in a
            and len(text) > max(2000, ctx.inline_chars // 3)):
        return diff_overview(text, bool(a.get('staged')))  # H2: a large diff first as an overview
    offset, limit = a.get('offset', 1), a.get('limit', 600)
    page, first, last, total = page_lines(text, offset, limit, ctx.inline_chars - 300)
    if offset > total:
        raise ToolError(f'git_diff: offset erhalten {offset}; erlaubt: 1–{total}')
    more = total - last
    tail = f'\n… weitere {more} Zeilen: ' + _call('git_diff', a, ('path', 'staged', 'limit'), offset=last + 1) if more > 0 else ''
    return f'Diff Zeilen {first}–{last} von {total}:\n{page}{tail}'


_HUNK = re.compile(r'^@@ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@')


def diff_overview(text: str, staged: bool = False) -> str:
    """Files, +/− and the hunks with their line ranges (new side) of a unified diff; the content then per
    file (git_diff(path=…)) or page by page (git_diff(offset=…)). Hunk bodies are walked by their counts,
    so a removed line that starts with "--" is never taken for a header."""
    files: list[dict] = []
    lines = text.splitlines()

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
        kind = ' (neu)' if f['new'] else ' (gelöscht)' if f['deleted'] else ''
        hunks = ', '.join(f['hunks'][:12]) + (f', … {len(f["hunks"]) - 12} weitere' if len(f['hunks']) > 12 else '')
        rows.append(f'- {f["path"]}{kind}: +{f["add"]} −{f["del"]}'
                    + (f' · Hunks bei Zeile {hunks}' if hunks and not f['new'] and not f['deleted'] else ''))
    adds, dels = sum(f['add'] for f in files), sum(f['del'] for f in files)
    total = text.count('\n') + (0 if text.endswith('\n') else 1)
    head = (f'Diff{" (staged)" if staged else ""}: {len(files)} Dateien, +{adds} −{dels} ({total} Zeilen) – Übersicht. '
            'Inhalt gezielt: git_diff(path=…) je Datei oder git_diff(offset=1) seitenweise.')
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
    lines = text.splitlines()
    total = len(lines)
    if offset > max(total, 1):
        raise ToolError(f'read_output: offset erhalten {offset}; erlaubt: 1–{total}')
    label = ctx.store.label(ident)
    if a.get('pattern'):
        return _output_hits(ident, label, lines, a['pattern'], offset, limit, room)
    if col > 1:  # the rest of one long line
        line = lines[offset - 1] if lines else ''
        if col > len(line) + 1:
            raise ToolError(f'read_output: col erhalten {col}; Zeile {offset} hat {len(line)} Zeichen')
        part = line[col - 1:col - 1 + room]
        end = col - 1 + len(part)
        nxt = (f"read_output(id='{ident}', offset={offset}, col={end + 1})" if end < len(line) else
               f"read_output(id='{ident}', offset={offset + 1})" if offset < total else '')
        return (f'{ident} ({label}) Zeile {offset}, Zeichen {col}–{end} von {len(line)}:\n{part}'
                + (f'\n… weiter: {nxt}' if nxt else ''))
    page, first, last, total = page_lines(text, offset, limit, room,
                                          rest=f", Rest: read_output(id='{ident}', offset={{line}}, col={{col}})")
    more = total - last
    tail = f"\n… weitere {more} Zeilen: read_output(id='{ident}', offset={last + 1})" if more > 0 else ''
    return f'{ident} ({label}) Zeilen {first}–{last} von {total}:\n{page}{tail}'


def _output_hits(ident: str, label: str, lines: list[str], pattern: str, offset: int, limit: int, room: int) -> str:
    """read_output with pattern: the matching lines (regex) from line ``offset`` on, as zeile:text."""
    try:
        rx = re.compile(pattern)
    except re.error as err:
        raise ToolError(f'read_output: pattern {pattern!r} ist kein gültiger regulärer Ausdruck ({err})') from None
    hits = [n for n in range(offset, len(lines) + 1) if rx.search(lines[n - 1])]
    total = sum(1 for line in lines if rx.search(line))
    if not hits:
        return f'{ident} ({label}): keine Treffer für {pattern!r}' + (f' ab Zeile {offset}' if offset > 1 else '')
    out, used = [], 0
    for n in hits[:limit]:
        row = f'{n}:{lines[n - 1][:300]}'
        if out and used + len(row) + 1 > room:
            break
        out.append(row)
        used += len(row) + 1
    rest = len(hits) - len(out)
    nxt = (f"\n… weitere {rest} Treffer: read_output(id='{ident}', pattern={pattern!r}, "
           f"offset={hits[len(out)]})" if rest > 0 else '')
    return (f'{ident} ({label}): {total} Trefferzeilen für {pattern!r} (zeile:text; Umgebung mit '
            f"read_output(id='{ident}', offset=<zeile>)):\n" + '\n'.join(out) + nxt)


def t_notes_write(ctx: ToolContext, a: dict) -> str:
    saved = ctx.notepad.write(a.get('text'))
    facts = ctx.progress() if ctx.progress is not None else ''
    return saved + (f'\n\n{facts}' if facts and not saved.startswith('Nichts') else '')


def t_finish(ctx: ToolContext, a: dict) -> str:
    """The final check answers; the finish counts as accepted only when it says so (ctx.finish_request is set by
    the check, after it ran – a check that fails never leaves an unchecked finish behind)."""
    if ctx.finish_answer is None:
        ctx.finish_request = a
        return 'Abschluss angenommen.'
    return ctx.finish_answer(a)


_PAGE = {'offset': {'type': 'integer', 'minimum': 1, 'description': 'Erste Zeile/erster Treffer (1-basiert).'},
         'limit': {'type': 'integer', 'minimum': 1, 'description': 'Anzahl Zeilen/Treffer.'}}


def build_registry(cfg: Any = None, browser: bool = False, search: bool = False, mcp: Any = None,
                   github: bool = False) -> Registry:
    """The tool list of a run. It is fixed at the start and never changes during the run (vLLM
    prefix cache): optional groups (browser, web_search, web_fetch, MCP tools loaded at the start)
    are in or out for the whole run."""
    from . import browser as br, codetools as ct, procs as pr, web as wb
    s = {'type': 'string'}
    b = {'type': 'boolean'}
    path = {**s, 'description': 'Pfad relativ zum Repository.'}
    snap = {'snapshot': {'type': 'boolean', 'description': 'Danach neuen Snapshot zeigen (Standard true).'}}
    viewport = {'viewport': {**s, 'description': 'Fenstergröße BREITExHÖHE, z. B. "390x844" (Handy); gilt ab jetzt.'}}
    ref = {**s, 'description': 'Element-ref aus dem Snapshot, z. B. "e5".'}
    tools = [
        Tool('read_file', 'Textdatei seitenweise mit Zeilennummern lesen (Standard 400 Zeilen). '
             'Die Antwort nennt die nächste Seite.',
             _props(['path'], path=path, **_PAGE), t_read_file),
        Tool('write_file', ('Neue Datei anlegen oder eine Datei ersetzen, deren Inhalt sich größtenteils ändert. Für '
             'Änderungen an bestehenden Dateien edit_file/multi_edit/apply_patch nutzen (gezielt, kürzer). Antwort: neue Datei – '
             'Zeilen, Syntax, Gliederung; sonst der Diff.'),
             _props(['path', 'content'], path=s, content={**s, 'description': 'Vollständiger neuer Inhalt.'}),
             t_write_file, mutates=True),
        Tool('edit_file', 'Text in einer Datei ersetzen. old_string: Text aus der Datei (ohne Zeilennummern), eindeutig '
             'oder replace_all=true. Abweichende Einrückung oder typografische Zeichen werden toleriert, wenn der Treffer '
             'dann eindeutig ist (die Antwort sagt es). Antwort: Diff und ggf. Syntaxfehler.',
             _props(['path', 'old_string', 'new_string'], path=s, old_string=s, new_string=s,
                    replace_all={'type': 'boolean', 'description': 'Alle Vorkommen ersetzen (Standard false).'}),
             t_edit_file, mutates=True),
        Tool('multi_edit', 'Mehrere Ersetzungen in EINER Datei nacheinander, alles oder nichts (schlägt eine fehl, '
             'wird nichts geschrieben). Jede wie edit_file.',
             _props(['path', 'edits'], path=s, edits={'type': 'array', 'items': {
                 'type': 'object', 'properties': {'old_string': s, 'new_string': s, 'replace_all': b},
                 'required': ['old_string', 'new_string']}}), ct.t_multi_edit, mutates=True),
        Tool('apply_patch', 'Unified diff (wie git diff: "--- a/pfad", "+++ b/pfad", "@@ … @@", Zeilen mit " ", "-", "+") '
             'auf eine oder mehrere Dateien anwenden. Zeilennummern dürfen ungenau sein, der Kontext muss stimmen. '
             'Neue Datei: "--- /dev/null"; löschen: "+++ /dev/null". Alles oder nichts.',
             _props(['patch'], patch=s), ct.t_apply_patch, mutates=True),
        Tool('search', 'Regex-Suche im Repository (ripgrep). Ergebnis: datei:zeile:text, seitenweise (50). Mit symbol '
             'statt pattern: wo ein Name definiert und verwendet wird (Python per AST, sonst Muster).',
             _props([], pattern=s, symbol={**s, 'description': 'Name einer Funktion/Klasse/Variablen: Definitionen '
                                                              'und Referenzen als datei:zeile.'},
                    path={**s, 'description': 'Verzeichnis/Datei, Standard ".".'},
                    glob={**s, 'description': 'Dateifilter, z. B. "*.py".'},
                    ignore_case={'type': 'boolean'}, fixed={'type': 'boolean', 'description': 'Wörtlich statt Regex.'},
                    **_PAGE), t_search),
        Tool('glob', 'Dateien nach Muster finden (.gitignore beachtet, versionierte + neue Dateien), seitenweise (200). '
             'Muster ohne "/" gilt für den Dateinamen ("*.py"), mit "/" für den Pfad ("src/**/*.ts", "**/test_*.py").',
             _props([], pattern={**s, 'description': 'Glob, Standard "**/*".'}, path=s,
                    sort={'type': 'string', 'enum': ['name', 'mtime'], 'description': 'mtime = zuletzt geänderte zuerst.'},
                    include_ignored={'type': 'boolean', 'description': 'Auch von .gitignore ausgeschlossene Dateien.'},
                    **_PAGE), ct.t_glob),
        Tool('outline', 'Gliederung einer Datei: Klassen, Funktionen, Methoden mit Zeilen (Python per AST, sonst '
             'ctags oder Muster). Schneller Überblick vor read_file.',
             _props(['path'], path=path, **_PAGE), ct.t_outline),
        Tool('shell', 'Shell-Befehl im Repository (Sandbox). Große Ausgaben werden gespeichert und mit '
             'Anfang/Ende plus read_output-Verweis gezeigt. Normale Arbeit im Repository läuft ohne Rückfrage; '
             'Löschen außerhalb des Repos, Verwerfen von Änderungen (git reset --hard/clean/checkout --/stash), '
             'commit/push und sudo brauchen eine Freigabe oder Erlaubnis des Menschen. Ohne festes Zeitlimit: ein Befehl '
             'läuft bis zu seinem Ende, stdin ist leer, Rückfragen enden sofort; läuft er nach einigen Minuten noch, '
             'läuft er als Hintergrundprozess (P<n>) weiter und du bekommst die Kontrolle zurück (proc_logs/proc_stop).'
             ' Für Server/Watcher proc_start. Für Dateiinhalte und gezielte Änderungen sind read_file/edit_file meist '
             'besser (Zeilennummern, Seiten, Diff), suchen mit search/glob; die Shell bleibt für alles andere, auch '
             'Bytes, Zeilenlängen und projektübliche Massenoperationen.',
             _props(['command'], command=s, timeout_s={'type': 'integer', 'minimum': 1,
                                                        'description': 'Optionales Zeitlimit in Sekunden (Standard: keins).'},
                    separate_stderr={'type': 'boolean', 'description': 'stdout und stderr getrennt zeigen '
                                                                       '(Standard: zusammen, in Reihenfolge).'}),
             t_shell, mutates=True),
        Tool('run_tests', 'Tests ausführen (Befehl aus Konfiguration oder automatisch erkannt; ohne select der ganze Lauf). '
             'Antwort: grün/rot, Zahlen, fehlgeschlagene Tests, Ausgabe.',
             _props([], command={**s, 'description': 'Eigener Testbefehl (optional).'},
                    select={**s, 'description': 'Nur diese Tests: Datei oder Test-ID, z. B. "tests/test_x.py::test_a" '
                                                '(pytest), Testname (cargo/go -run), Pfad (npm/jest).'},
                    args={**s, 'description': 'Zusätzliche Optionen, z. B. "-x -q".'},
                    timeout_s={'type': 'integer', 'minimum': 1}), t_run_tests, mutates=True),
        Tool('diagnostics', 'Linter/Typprüfer für geänderte (oder angegebene) Dateien: eingebaute Syntaxprüfung plus '
             'vorhandene ruff, pyright, mypy, eslint, tsc, cargo check, go vet, shellcheck (automatisch erkannt).',
             _props([], paths={'type': 'array', 'items': s, 'description': 'Dateien/Verzeichnisse; Standard: geänderte.'},
                    checkers={'type': 'array', 'items': s, 'description': 'Nur diese, z. B. ["ruff"].'},
                    timeout_s={'type': 'integer', 'minimum': 1}), ct.t_diagnostics, mutates=True),
        Tool('proc_start', 'Hintergrundprozess starten (Dev-Server, Watcher), Ausgabe in ein Log. wait_for wartet auf '
             'eine Logzeile (Regex) oder "port:3000". Läuft bis proc_stop bzw. Laufende.',
             _props(['command'], command=s, cwd={**s, 'description': 'Unterverzeichnis (optional).'},
                    wait_for=s, timeout_s={'type': 'integer', 'minimum': 1, 'description': 'Für wait_for (Standard 60).'}),
             pr.t_proc_start, mutates=True),
        Tool('proc_logs', 'Status und Log eines Hintergrundprozesses (ohne id: Liste). Ohne offset die letzten Zeilen, '
             'mit offset seitenweise; wait_for wie bei proc_start, "exit" wartet auf das Ende.',
             _props([], id={**s, 'description': 'z. B. "P1".'}, wait_for=s,
                    timeout_s={'type': 'integer', 'minimum': 1}, **_PAGE), pr.t_proc_logs),
        Tool('proc_stop', 'Hintergrundprozess (genau diese Prozessgruppe) beenden.',
             _props(['id'], id=s), pr.t_proc_stop, mutates=True),
        Tool('git_status', 'Kurzstatus des Arbeitsbaums (geänderte und neue Dateien).', _props([]), t_git_status),
        Tool('git_diff', 'Diff des Arbeitsbaums inkl. neuer Dateien, seitenweise (600 Zeilen)'
             + '; ein großer Diff ohne path zuerst als Übersicht (Dateien, +/−, Hunks).',
             _props([], path=s, staged={'type': 'boolean'}, **_PAGE), t_git_diff),
        Tool('git_log', 'Commit-Historie (kurz: hash datum autor betreff), optional für einen Pfad, mit Suche im Betreff.',
             _props([], path=s, rev={**s, 'description': 'Start, z. B. "main" oder "HEAD~20..HEAD".'},
                    grep={**s, 'description': 'Text im Commit-Betreff.'}, stat={'type': 'boolean'}, **_PAGE), ct.t_git_log),
        Tool('git_show', 'Einen Commit zeigen (Nachricht, Statistik, Patch), optional nur für einen Pfad; '
             'file_content=true zeigt die Datei in dieser Version.',
             _props([], rev={**s, 'description': 'Standard HEAD.'}, path=s, file_content={'type': 'boolean'}, **_PAGE),
             ct.t_git_show),
        Tool('git_blame', 'Wer hat welche Zeilen zuletzt geändert (Commit, Autor, Datum).',
             _props(['path'], path=s, start_line={'type': 'integer', 'minimum': 1},
                    end_line={'type': 'integer', 'minimum': 1}, rev=s, **_PAGE), ct.t_git_blame),
        Tool('read_output', 'Gespeicherte Ausgabe (id T<n>) seitenweise lesen; mit pattern nur die passenden Zeilen.',
             _props(['id'], id={**s, 'description': 'z. B. "T3".'}, **_PAGE,
                    pattern={**s, 'description': 'Regex: nur passende Zeilen mit Zeilennummer (ab offset).'},
                    col={'type': 'integer', 'minimum': 1, 'description': 'Erstes Zeichen in Zeile offset (sehr lange Zeilen).'}),
             t_read_output),
    ]
    if cfg is None or cfg.web:
        tools.append(Tool('web_fetch', 'Web-Seite (http/https) als lesbaren Markdown-Text holen (HTML→Markdown, JSON, '
                          'Text). Lange Seiten: Anfang + read_output-Verweis. Für JavaScript-Seiten browser_open.',
                          _props(['url'], url=s, refresh={'type': 'boolean', 'description': 'Lauf-Cache umgehen.'}),
                          wb.t_web_fetch))
    if github:
        from . import github as gh
        tools.append(Tool('github', 'GitHub über gh: Fakten zu Branch/PR/CI/Issues/Reviews (lesen) und PR anlegen/'
                          'kommentieren (veröffentlicht – fragt den Menschen). Branch, Commit, Push über git in der Shell.',
                          gh.tool_schema(), gh.t_github))
    if search:
        tools.append(Tool('web_search', 'Websuche; Ergebnis: Titel, URL, Ausschnitt. Seiten danach mit web_fetch lesen.',
                          _props(['query'], query=s, count={'type': 'integer', 'minimum': 1}), wb.t_web_search))
    if browser:
        _bt = br.on_browser_thread
        tools += [
            Tool('browser_open', 'Seite im Browser öffnen (http(s), z. B. lokaler Dev-Server, oder file:// im Repo); '
                 'auch "back", "forward", "reload". Antwort: Status, neue Konsolenfehler, '
                 + 'Layout-Fakten (Überlauf, abgeschnittene Elemente, Überlappungen), '
                 + 'Snapshot mit refs.',
                 _props(['url'], url=s, wait_until={'type': 'string', 'enum': ['load', 'domcontentloaded', 'networkidle', 'commit']},
                        **viewport, **snap), _bt(br.t_browser_open)),
            Tool('browser_snapshot', 'Barrierefreiheitsbaum der Seite als kompakter Text mit Element-refs ([ref=e5]); '
                 'mit ref nur dieser Ausschnitt.', _props([], ref=ref), _bt(br.t_browser_snapshot)),
            Tool('browser_click', 'Element per ref anklicken.',
                 _props(['ref'], ref=ref, double={'type': 'boolean'},
                        button={'type': 'string', 'enum': ['left', 'right', 'middle']}, **snap), _bt(br.t_browser_click)),
            Tool('browser_type', 'Text in ein Eingabefeld (ref) eingeben; ersetzt den Inhalt (clear=false hängt an); '
                 'submit=true drückt danach Enter.',
                 _props(['ref', 'text'], ref=ref, text=s, submit={'type': 'boolean'}, clear={'type': 'boolean'},
                        slowly={'type': 'boolean', 'description': 'Zeichenweise tippen (für Tasten-Handler).'}, **snap),
                 _bt(br.t_browser_type)),
            Tool('browser_select', 'Option(en) in einer Auswahlliste (ref) wählen (Wert oder Beschriftung).',
                 _props(['ref', 'values'], ref=ref, values={'type': 'array', 'items': s}, **snap), _bt(br.t_browser_select)),
            Tool('browser_press', 'Taste drücken, z. B. "Enter", "Escape", "Tab", "Control+A" (optional auf ein Element).',
                 _props(['key'], key=s, ref=ref, **snap), _bt(br.t_browser_press)),
            Tool('browser_wait', 'Warten bis Text sichtbar/verschwunden, Selektor da, URL erreicht, Ladezustand oder Sekunden.',
                 _props([], text=s, text_gone=s, selector={**s, 'description': 'CSS-Selektor.'}, url=s,
                        load={'type': 'string', 'enum': ['load', 'domcontentloaded', 'networkidle']},
                        seconds={'type': 'integer', 'minimum': 1}, timeout_s={'type': 'integer', 'minimum': 1}, **snap),
                 _bt(br.t_browser_wait)),
            Tool('browser_screenshot', 'Screenshot als Datei speichern (ganze Seite oder Element-ref)'
                 + (' und dem Modell zeigen.' if cfg is not None and cfg.vision else '; Inhalt prüft man mit browser_snapshot.'),
                 _props([], full_page={'type': 'boolean'}, ref=ref, **viewport), _bt(br.t_browser_screenshot)),
            Tool('browser_console', 'Gesammelte Konsolenfehler/-warnungen, Seitenfehler, fehlgeschlagene Anfragen und '
                 'HTTP-Fehler der Browsersitzung.',
                 _props([], kinds={'type': 'array', 'items': {'type': 'string', 'enum': [
                     'error', 'warning', 'pageerror', 'requestfailed', 'http', 'dialog', 'blocked']}}),
                 _bt(br.t_browser_console)),
            Tool('browser_eval', 'JavaScript-Ausdruck in der Seite auswerten (z. B. "document.title" oder '
                 '"() => localStorage.length"); mit ref: Funktion bekommt das Element ("el => el.value"). Ergebnis als JSON.',
                 _props(['expression'], expression=s, ref=ref), _bt(br.t_browser_eval)),
        ]
    tools += [
        Tool('notes_write', 'Eigenen Notizblock (Arbeitsstand als Markdown) ganz neu schreiben; er übersteht jede '
             'Kontextgrenze wörtlich. Antwort: gespeichert plus die Systemfakten (geänderte Dateien, Tests).',
             _props(['text'], text={**s, 'description': 'Der ganze Arbeitsstand (ersetzt den bisherigen).'}), t_notes_write,
             loose=frozenset({'text'})),
        Tool('finish', 'Arbeit abschließen. Die Antwort ist das Ergebnis der Endkontrolle.',
             _props(['summary', 'result'],
                    summary={**s, 'description': 'Ehrlicher Bericht: was getan, wie geprüft.'},
                    result={'type': 'string', 'enum': ['geaendert', 'keine_aenderung_noetig', 'offen'],
                            'description': 'geaendert = dieser Auftrag hat Dateien geändert (auch per Commit); '
                                           'keine_aenderung_noetig = keine Datei geändert; offen = Auftrag nicht (ganz) '
                                           'erledigt.'},
                    changed_files={'type': 'array', 'items': {'type': 'string'},
                                   'description': 'Genau die Dateien, die dieser Auftrag geändert, angelegt oder gelöscht '
                                                  'hat (Pfade relativ zum Repository wie in git_status), nicht die früherer '
                                                  'Aufträge der Sitzung. Leer bei keine_aenderung_noetig.'},
                    blockers={'type': 'array', 'items': {'type': 'string'},
                              'description': 'Nur was den Auftrag unerledigt lässt oder den Menschen braucht '
                                             '(Entscheidung, Erlaubnis, fehlende Angabe; rote Tests). Jeder Eintrag '
                                             'macht den Auftrag offen. Leer lassen, wenn erledigt.'},
                    hints={'type': 'array', 'items': {'type': 'string'},
                           'description': 'Hinweise, die den Abschluss nicht hindern: Beobachtungen, Nebensächliches '
                                          '(z. B. favicon 404), Probleme der Umgebung, die schon vorher bestanden.'}),
             t_finish),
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
