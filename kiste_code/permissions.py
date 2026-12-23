"""Permission modes and rules: the one place that decides whether an action runs, asks or is refused.

Modes (switchable while a session runs, Shift-Tab in the TUI; ``--mode`` / ``mode`` at start):

* ``ask``  – **Ask**: every file change, every MCP call and every shell command that is not read-only
  asks the human first.
* ``auto`` – **Auto-edit** (default, the behaviour of kcode 0.2): normal repository work runs without
  asking; only risky commands ask (catalogue in ``sandbox.RISKY_PATTERNS``).
* ``all``  – **Allow all**: nothing asks – except privilege escalation (sudo, doas, pkexec, su), which
  needs a human in every mode. The hard block list and ``deny`` rules stay.
* ``plan`` – **Plan**: read and plan only. File tools refuse, shell commands run with the repository mounted
  read-only (bwrap) or – without the sandbox – only when they are known read-only commands.

Rules (``[kcode.permissions]`` with ``allow`` / ``ask`` / ``deny`` lists; precedence deny > ask > allow > mode):

* ``shell:<glob>`` – a shell command (fnmatch over the whole command), ``shell~<regex>`` a regex
  (``allow_commands`` / ``deny_commands`` of 0.2 become these), ``shell=<command>`` exactly this command.
* ``edit:<glob>`` – a file path relative to the project (``edit:docs/**``, ``edit:.env``).
* ``tool:<glob>`` – a tool name (``tool:mcp__github__*``); the GitHub tool is ``tool:github.<action>``.

Sources: the user's config file (global), the project rules kcode stores for "always in this project"
(state directory, never inside the repository), and the project's ``.kcode.toml`` which may only add ``ask``
and ``deny`` rules (a cloned repository cannot widen what kcode may do).
"""
from __future__ import annotations

import fnmatch
import hashlib
import json
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Optional

from .shellread import Command, Script, every, program, read, started

MODES = ('ask', 'auto', 'all', 'plan')
LABELS = {'ask': 'Ask', 'auto': 'Auto-edit', 'all': 'Allow all', 'plan': 'Plan'}
# Shift-Tab order in the TUI. "all" is only chosen by name (/mode all, --mode all), never on the way to another mode.
CYCLE = ('ask', 'auto', 'plan')
EDIT_TOOLS = frozenset({'write_file', 'edit_file', 'multi_edit', 'apply_patch'})

# Never run, in no mode and with no rule or grant: they destroy the machine, not a project.
HARD_BLOCK: list[tuple[re.Pattern, str]] = [
    (re.compile(r':\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:'), 'fork bomb'),
    (re.compile(r'(^|[^\w.-])mkfs(\.\w+)?\b'), 'create a filesystem (mkfs)'),
    (re.compile(r'(^|[^\w.-])dd\s+[^\n]*\bof=/dev/(sd|nvme|hd|vd|mmcblk|disk)'), 'overwrite a disk (dd)'),
    (re.compile(r'>\s*/dev/(sd|nvme|hd|vd|mmcblk)\w*'), 'overwrite a disk'),
]
# Targets whose recursive deletion is never a project's business (plus the home directory itself).
SYSTEM_DIRS = ('/', '/bin', '/boot', '/dev', '/etc', '/home', '/lib', '/lib64', '/opt', '/proc', '/root', '/sbin',
               '/srv', '/sys', '/usr', '/var', '/mnt', '/media')

# Escalation needs the human in every mode ("sudo and the like only after the human's approval").
ESCALATION = ('sudo', 'doas', 'pkexec', 'run0', 'su')
_POSITION = re.compile(r'[;&|(`{\n]|\b(?:then|do|else)\s|\s-c\s+["\']')  # where a command could begin in a text

# Read-only commands (plan mode without sandbox, and "ask" mode without a question). The first word
# decides; git only with reading forms; no output redirection, no flags that write or run programs.
READONLY = frozenset({'ls', 'cat', 'head', 'tail', 'wc', 'grep', 'egrep', 'fgrep', 'rg', 'ag', 'find', 'fd',
                      'file', 'stat', 'du', 'df', 'pwd', 'echo', 'printf', 'which', 'type', 'whereis', 'date',
                      'uname', 'id', 'whoami', 'hostname', 'cut', 'tr', 'nl', 'less', 'more',
                      'diff', 'cmp', 'basename', 'dirname', 'realpath', 'readlink', 'true', 'false', 'test',
                      'jq', 'sha1sum', 'sha256sum', 'md5sum', 'printenv', 'ps', 'free', 'uptime',
                      'od', 'hexdump', 'column', 'gh'})
GIT_READ = frozenset({'log', 'status', 'diff', 'show', 'blame', 'rev-parse', 'ls-files', 'grep', 'describe',
                      'shortlog', 'branch', 'tag', 'remote', 'config', 'cat-file', 'ls-tree', 'merge-base', 'check-ignore'})
# Assignments that cannot make a command run something else: how output looks, and a script's own (lower case)
# names – not PATH, GIT_EXTERNAL_DIFF, LD_PRELOAD, BASH_ENV …
_PLAIN_ENV = re.compile(r'(?:LC_\w+|LANG|LANGUAGE|TZ|NO_COLOR|CLICOLOR|COLUMNS|LINES|TERM|[a-z_][a-z0-9_]*)='
                        r'|(?:GIT_)?PAGER=(?:cat)?$')
_SYSTEM_BIN = re.compile(r'/(usr/)?(local/)?s?bin/[^/]+$')
GH_READ = frozenset({'view', 'list', 'status', 'checks', 'diff', 'log'})
# Options that write, or run a program named after them. The long ones also count shortened (--ext for --ext-diff).
_WRITE_LONG = ('--in-place', '--output', '--pre', '--hostname-bin', '--pager', '--open-files-in-pager', '--ext-diff',
               '--textconv', '--exec', '--exec-batch', '--compile', '--log-file', '--lesskey-file', '--lesskey-src', '--lesskey-content')
_WRITE_SHORT = {'find': r'-(delete|exec\w*|ok\w*|fprint\w*|fls)', 'fd': r'-[a-zA-Z]*[xX].*', 'less': r'-[a-zA-Z]*[oOk].*',
                'file': r'-[a-zA-Z]*C.*', 'git': r'-[a-zA-Z]*O.*', 'printf': r'-v.*'}
_HOST_READ = re.compile(r'-[fsdiIAy]+|--(fqdn|long|short|domain|ip-address|all-ip-addresses|all-fqdns)')
_BRANCH_READ = {'-l', '--list', '-v', '-vv', '-a', '-r', '--all', '--remotes', '--show-current', '--no-color'}


def _git_readonly(words: list[str]) -> bool:
    sub_i = next((i for i, w in enumerate(words[1:], 1) if not w.startswith('-')), None)
    if sub_i is None or any(w.startswith(('-c', '-C', '--config-env', '--exec-path', '--git-dir', '--work-tree')) for w in words[1:sub_i]):
        return False
    sub, rest = words[sub_i], words[sub_i + 1:]
    if sub not in GIT_READ:
        return False
    if sub == 'branch':
        return all(w in _BRANCH_READ for w in rest)
    if sub == 'tag':
        return not rest or (('-l' in rest or '--list' in rest)
                            and not any(w in ('-a', '-d', '-m', '-s', '-f', '-u', '--delete') for w in rest))
    if sub == 'remote':
        return rest in ([], ['-v'], ['--verbose']) or (len(rest) == 2 and rest[0] == 'get-url')  # show asks the server
    if sub == 'cat-file':
        return not any(shortened(w, '--filters') for w in rest)  # runs the filters of the configuration
    if sub == 'config':
        return bool(rest) and rest[0] in ('--get', '--get-all', '--list', '-l', '--get-regexp', '--show-origin')
    return True


def shortened(word: str, *options: str) -> bool:
    """One of the long ``options``, also shortened (``--forc``) or with a value: git and many others accept that."""
    word = word.split('=', 1)[0]
    return word in options or len(word) > 3 and word.startswith('--') and any(o.startswith(word) for o in options)


def does_more(head: str, args: list[str]) -> bool:
    """Options and arguments with which a command of READONLY does more than read."""
    if head == 'date':  # date 12231200, -s, --set, --s set the clock
        return any(re.match(r'-[uR]*s|--s', w) or not w.startswith(('-', '+')) and not
                   re.fullmatch(r'-[uR]*[dfr]|--(date|file|reference)', before) for before, w in zip(['', *args], args))
    if head == 'hostname':  # hostname NAME, -F file
        return not all(_HOST_READ.fullmatch(w) for w in args)
    short = _WRITE_SHORT.get(head)
    return any(shortened(w, *_WRITE_LONG) and w != '--text' or short and re.fullmatch(short, w, re.S) for w in args)


def is_readonly(command: str) -> bool:
    """A command that only reads (best effort, used where no sandbox gives the fact: plan mode without
    bwrap, and whether the mode "Ask" asks)."""
    script = read(command)
    return not script.unclear and not any(isinstance(part, str) and part.endswith('()') for part in script.parts) \
        and all(_reads(c) for c in script.commands)


def _reads(command: Command) -> bool:
    if command.inner or command.texts or not all(
            to == '/dev/null' or (re.fullmatch('[0-9]+|-', to) if op in ('>&', '<&') else op == '<' and not to.startswith('/dev/'))
            for op, to in command.redirects):
        return False
    words = list(command.words)
    while words and re.match(r'^\w+=', words[0]):
        if not _PLAIN_ENV.match(words.pop(0)):
            return False
    if not words:
        return True
    head = words[0].rsplit('/', 1)[-1]
    if '/' in words[0] and not _SYSTEM_BIN.match(words[0]):
        return False  # ./test or bin/cat is a program of the project
    if does_more(head, words[1:]):
        return False
    if head == 'git':
        return _git_readonly(words)
    if head == 'gh':
        return len(words) > 2 and words[2] in GH_READ
    return head in READONLY


# Programs that run a text they are given, and a program known only by a value or a path: $x, `…`, ./script, ". file".
_RUNS_TEXT = re.compile(r'(?<![\w./-])(?:/[\w/]*/)?(?:(?:ba|z|da|k)?sh|ssh|eval|source|sudo|doas|su|'
                        r'xargs|python[\d.]*|perl|ruby|node|php)(?![\w.-])')
_RUNS_VALUE = re.compile(r'[$`]|\.{1,2}(?:/|$)')


@lru_cache(maxsize=32)
def executed_text(command: str) -> str:
    """What the patterns for risky commands look at: every command without quotes and comments, "_" for what would look
    like an operator in a word, and the texts a program could run. Left out is what nobody runs – heredocs, what grep and
    rg only search for and echo only prints –, unless something in the command could run such a text."""
    script = read(command)
    text = _as_text(script, True)
    if _RUNS_TEXT.search(text) or any(_RUNS_VALUE.match((program(c.words) or [''])[0]) for c in every(script)):
        text = _as_text(script, False)
    text = f'{text}\n{command}' if script.unclear else text
    return re.sub(r'\s*\n\s*', '\n', re.sub(r'[^\S\n]+', ' ', text.replace('\\\n', '')))


def _as_text(script: Script, hide: bool, nested: bool = False) -> str:
    lines: list[list] = [[]]
    for part in script.parts:
        lines.append([]) if part == '\n' else lines[-1].append(part)
    out, more = [], []
    for line in lines:
        texts = []
        for i, part in enumerate(line):
            if isinstance(part, str):
                texts.append(part)
                continue
            head, run = (part.words or [''])[0], [r.source for r in part.runs]
            piped = next((p for p in line[i + 1:] if p not in (';', ')', '}')), '') == '|'
            shown = hide and not nested and (head == 'echo' and not piped or head in ('grep', 'egrep', 'fgrep', 'rg')
                                             and not does_more(head, part.words[1:]))
            texts += ['_' if shown and n else _flat(w) for n, w in enumerate(part.words)]
            texts += [f'{op} {_flat(to)}' for op, to in part.redirects]
            if not shown:  # a text with blanks could be one that is run
                more += [f'"{text}"' for w in part.words if w not in run and re.search(r'\s', text := _own_text(w))]
            more += [_as_text(s, hide, True) for s in [*part.inner, *part.runs]]
        out.append(' '.join(texts))
        more += [text for part in line if isinstance(part, Command) for text in part.unread]
    return '\n'.join([*out, *more])


def _flat(word: str) -> str:
    return re.sub(r'[\s;|&()<>`"\'\\]', '_', word) or '_'


def _own_text(word: str) -> str:
    """The word without its substitutions, whose commands are looked at by themselves."""
    for script in getattr(word, 'inner', ()):
        word = word.replace(script.source, '_')
    return word


def check_rule(rule: str) -> str:
    """The rule if valid, else ValueError with the allowed forms."""
    m = re.match(r'^(shell|edit|tool)([:~=])(.+)$', str(rule), re.S)
    if not m:
        raise ValueError(f'rule got {rule!r}; allowed: shell:<glob>, shell~<regex>, shell=<command>, '
                         'edit:<glob>, tool:<glob> (e.g. "shell:pytest*", "edit:docs/**", "tool:mcp__github__*")')
    if m.group(2) == '~':
        try:
            re.compile(m.group(3))
        except re.error as err:
            raise ValueError(f'rule {rule!r}: invalid regular expression ({err})') from None
    if m.group(1) != 'shell' and m.group(2) != ':':
        raise ValueError(f'rule {rule!r}: ~ and = exist only for shell; allowed: {m.group(1)}:<glob>')
    return str(rule)


def matches(rule: str, kind: str, subject: str) -> bool:
    m = re.match(r'^(shell|edit|tool)([:~=])(.+)$', rule, re.S)
    if not m or m.group(1) != kind:
        return False
    op, pattern = m.group(2), m.group(3)
    if op == '=':
        return subject.strip() == pattern.strip()
    if op == '~':
        return re.search(pattern, subject) is not None
    if kind == 'edit':
        subject = subject.lstrip('./') if subject.startswith('./') else subject
        return fnmatch.fnmatchcase(subject, pattern) or fnmatch.fnmatchcase(subject, pattern.rstrip('/') + '/*') \
            or (pattern.endswith('/**') and subject.startswith(pattern[:-3].rstrip('/') + '/'))
    return fnmatch.fnmatchcase(subject.strip(), pattern.strip())


def rule_for(kind: str, subject: str) -> str:
    """The rule an "always in this project" answer stores: exactly this command / path / tool."""
    if kind == 'shell':
        return f'shell={subject.strip()}'
    escaped = re.sub(r'([*?\[])', r'[\1]', subject)
    return f'{kind}:{escaped}'


def project_rules_path(state_root: Path, repo: Path) -> Path:
    key = hashlib.sha1(str(Path(repo).resolve()).encode()).hexdigest()[:16]
    return Path(state_root) / 'permissions' / f'{key}.json'


@dataclass
class Permissions:
    mode: str = 'auto'
    allow: list = field(default_factory=list)
    ask: list = field(default_factory=list)
    deny: list = field(default_factory=list)
    store: Optional[Path] = None   # project rules file (state directory) for "always in this project"
    repo: str = ''
    changed: bool = False          # the mode changed since the model was last told

    def __post_init__(self):
        if self.mode not in MODES:
            raise ValueError(f'got mode {self.mode!r}; allowed: {", ".join(MODES)} '
                             '(ask = Ask, auto = Auto-edit, all = Allow all, plan = Plan)')
        for rule in [*self.allow, *self.ask, *self.deny]:
            check_rule(rule)

    @classmethod
    def from_config(cls, cfg, repo: Optional[Path] = None) -> 'Permissions':
        """Config rules (incl. allow_commands/deny_commands as shell~ rules) plus the stored project rules."""
        conf = cfg.permissions or {}
        allow = list(conf.get('allow') or []) + [f'shell~{r}' for r in cfg.allow_commands]
        deny = list(conf.get('deny') or []) + [f'shell~{r}' for r in cfg.deny_commands]
        ask = list(conf.get('ask') or [])
        store = project_rules_path(cfg.runs_dir().parent, repo) if repo is not None else None
        if store is not None and store.is_file():
            try:
                data = json.loads(store.read_text(encoding='utf-8'))
                if data.get('repo') == str(Path(repo).resolve()):
                    allow += [r for r in data.get('allow') or [] if _valid(r)]
            except (OSError, ValueError):
                pass
        return cls(cfg.mode, allow, ask, deny, store, str(Path(repo).resolve()) if repo is not None else '')

    @property
    def label(self) -> str:
        return LABELS[self.mode]

    def set_mode(self, mode: str) -> None:
        if mode not in MODES:
            raise ValueError(f'got mode {mode!r}; allowed: {", ".join(MODES)}')
        if mode != self.mode:
            self.mode = mode
            self.changed = True

    def verdict(self, kind: str, subject: str) -> tuple[Optional[str], str]:
        """('deny' | 'ask' | 'allow' | None, the rule that decided)."""
        for name in ('deny', 'ask', 'allow'):
            for rule in getattr(self, name):
                if matches(rule, kind, subject):
                    return name, rule
        return None, ''

    def remember(self, kind: str, subject: str) -> str:
        """An "always in this project" answer: stored as an allow rule outside the repository."""
        rule = rule_for(kind, subject)
        if rule not in self.allow:
            self.allow.append(rule)
        if self.store is not None:
            try:
                data = json.loads(self.store.read_text(encoding='utf-8')) if self.store.is_file() else {}
            except (OSError, ValueError):
                data = {}
            stored = [r for r in data.get('allow') or [] if r != rule] + [rule]
            self.store.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.store.with_suffix('.tmp')
            tmp.write_text(json.dumps({'repo': self.repo, 'allow': stored}, ensure_ascii=False, indent=1),
                           encoding='utf-8')
            tmp.replace(self.store)
        return rule

    def describe(self) -> str:
        parts = [f'Mode {self.label} ({self.mode})']
        for name in ('allow', 'ask', 'deny'):
            rules = getattr(self, name)
            if rules:
                parts.append(f'{name}: ' + ', '.join(rules[:8]) + (f' (+{len(rules) - 8})' if len(rules) > 8 else ''))
        return ' · '.join(parts)


def _valid(rule) -> bool:
    try:
        check_rule(rule)
        return True
    except ValueError:
        return False


def _home() -> str:
    import os
    return os.path.realpath(os.path.expanduser('~'))


def _protected(target: str) -> bool:
    """A deletion target that is /, the home directory, a system directory or everything inside one."""
    import os
    home = _home()
    raw = re.sub(r'^(\$\{HOME\}|\$HOME|~)(?=/|$)', home, target)
    raw = re.sub(r'(/\*|/\.\*|/)+$', '', raw) or '/'
    if '$' in raw or '`' in raw:
        return False  # unknown variable: the normal check asks for it
    full = os.path.realpath(raw) if raw.startswith('/') else ''
    return bool(full) and (full in SYSTEM_DIRS or full == home or full == os.path.dirname(home))


def _recursive_deletions(command: str) -> list[str]:
    out = []
    for words in (program(c.words) for c in every(read(command))):
        if words[:1] == ['rm'] and any(re.fullmatch(r'-[a-zA-Z]*[rR][a-zA-Z]*|--recursive', w) for w in words[1:]):
            out += [w for w in words[1:] if not w.startswith('-')]
        elif words[:1] == ['find'] and '-delete' in words and not any(
                w.startswith('-') and w not in ('-delete', '-depth', '-mindepth', '-maxdepth', '-xdev', '-mount')
                for w in words[1:]):
            out += [w for w in words[1:] if not w.startswith('-')][:1]  # everything below it, unfiltered
    return out


def hard_block(command: str) -> Optional[str]:
    text = executed_text(command)
    for pattern, reason in HARD_BLOCK:
        if pattern.search(text):
            return reason
    if any(_protected(t) for t in _recursive_deletions(command)):
        return 'deleting the system or the home directory'
    return None


def escalates(command: str) -> list[str]:
    """The programs with which parts of the command run with more rights (sudo and the like)."""
    commands = [c.words for c in every(read(command))]
    commands += [part.split() for part in _POSITION.split(executed_text(command))[1:]]  # also in a text that something could run
    return sorted({name for words in commands for name, *_ in started(words) if name in ESCALATION})


def chained(command: str) -> bool:
    """More than one command, or more than its first line shows: no rule or answer for one command frees it."""
    return _chained(read(command))


def _chained(script: Script) -> bool:
    return bool(script.unclear) or len(script.parts) > 1 or any(
        c.inner or c.texts or any(map(_chained, c.runs)) for c in script.commands)
