"""Permission modes and rules: the one place that decides whether an action runs, asks or is refused.

Modes (switchable while a session runs, Shift-Tab in the TUI; ``--mode`` / ``mode`` at start):

* ``ask``  – **Fragen**: every file change, every MCP call and every shell command that is not read-only
  asks the human first.
* ``auto`` – **Auto-Bearbeiten** (default, the behaviour of kch 0.2): normal repository work runs without
  asking; only risky commands ask (catalogue in ``sandbox.RISKY_PATTERNS``).
* ``all``  – **Alles erlaubt**: nothing asks – except privilege escalation (sudo, doas, pkexec, su), which
  needs a human in every mode. The hard block list and ``deny`` rules stay.
* ``plan`` – **Plan**: read and plan only. File tools refuse, shell commands run with the repository mounted
  read-only (bwrap) or – without the sandbox – only when they are known read-only commands.

Rules (``[kch.permissions]`` with ``allow`` / ``ask`` / ``deny`` lists; precedence deny > ask > allow > mode):

* ``shell:<glob>`` – a shell command (fnmatch over the whole command), ``shell~<regex>`` a regex
  (``allow_commands`` / ``deny_commands`` of 0.2 become these), ``shell=<command>`` exactly this command.
* ``edit:<glob>`` – a file path relative to the project (``edit:docs/**``, ``edit:.env``).
* ``tool:<glob>`` – a tool name (``tool:mcp__github__*``); the GitHub tool is ``tool:github.<action>``.

Sources: the user's config file (global), the project rules kch stores for "always in this project"
(state directory, never inside the repository), and the project's ``.kch.toml`` which may only add ``ask``
and ``deny`` rules (a cloned repository cannot widen what kch may do).
"""
from __future__ import annotations

import fnmatch
import hashlib
import json
import re
import shlex
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

MODES = ('ask', 'auto', 'all', 'plan')
LABELS = {'ask': 'Fragen', 'auto': 'Auto-Bearbeiten', 'all': 'Alles erlaubt', 'plan': 'Plan'}
# Shift-Tab order in the TUI.
CYCLE = ('ask', 'auto', 'plan', 'all')
KINDS = ('shell', 'edit', 'tool')
EDIT_TOOLS = frozenset({'write_file', 'edit_file', 'multi_edit', 'apply_patch'})

# Never run, in no mode and with no rule or grant: they destroy the machine, not a project.
HARD_BLOCK: list[tuple[re.Pattern, str]] = [
    (re.compile(r':\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:'), 'Fork-Bombe'),
    (re.compile(r'(^|[^\w.-])mkfs(\.\w+)?\b'), 'Dateisystem anlegen (mkfs)'),
    (re.compile(r'(^|[^\w.-])dd\s+[^\n]*\bof=/dev/(sd|nvme|hd|vd|mmcblk|disk)'), 'Datenträger überschreiben (dd)'),
    (re.compile(r'>\s*/dev/(sd|nvme|hd|vd|mmcblk)\w*'), 'Datenträger überschreiben'),
]
# Targets whose recursive deletion is never a project's business (plus the home directory itself).
SYSTEM_DIRS = ('/', '/bin', '/boot', '/dev', '/etc', '/home', '/lib', '/lib64', '/opt', '/proc', '/root', '/sbin',
               '/srv', '/sys', '/usr', '/var', '/mnt', '/media')

# Escalation needs the human in every mode ("sudo und Ähnliches nur nach Freigabe durch den Menschen").
# Anywhere as a word (also after time/nohup/xargs/command/nice, inside bash -c "…", as /usr/bin/sudo);
# su at a command position. One pattern, used by the risk catalogue and the mode check alike.
_POSITION = r'(?:^|[;&|(`\n{]|\$\(|\b(?:then|do|else)\s|(?:^|\s)-c\s+["\']?)'
_WRAPPERS = (r'(?:\s*(?:/[\w./-]*/)?(?:time|nohup|exec|command|builtin|nice|ionice|xargs|env|timeout|stdbuf|setsid|'
             r'chrt|taskset|unbuffer|flock\s+\S+)(?:\s+-{1,2}[\w-]+(?:[= ](?!-)\S+)?)*(?:\s+\w+=\S*)*(?:\s+\d+[smhd]?)?)*')
ESCALATION = re.compile(_POSITION + _WRAPPERS + r'\s*(?:/[\w./-]*/)?(sudo|doas|pkexec|run0|su)(?=\s|$|["\';&|)])')

# Read-only commands (plan mode without sandbox, and "ask" mode without a question). The first word
# decides; git only with reading forms; no output redirection, no flags that write or run programs.
READONLY = frozenset({'ls', 'cat', 'head', 'tail', 'wc', 'grep', 'egrep', 'fgrep', 'rg', 'ag', 'find', 'fd',
                      'file', 'stat', 'du', 'df', 'pwd', 'echo', 'printf', 'which', 'type', 'whereis', 'date',
                      'uname', 'id', 'whoami', 'hostname', 'cut', 'tr', 'nl', 'less', 'more',
                      'diff', 'cmp', 'basename', 'dirname', 'realpath', 'readlink', 'true', 'false', 'test',
                      'jq', 'sha1sum', 'sha256sum', 'md5sum', 'printenv', 'ps', 'free', 'uptime',
                      'od', 'hexdump', 'column', 'gh'})
GIT_READ = frozenset({'log', 'status', 'diff', 'show', 'blame', 'rev-parse', 'ls-files', 'grep', 'describe',
                      'shortlog', 'branch', 'tag', 'remote', 'config', 'cat-file', 'ls-tree', 'merge-base'})
GH_READ = frozenset({'view', 'list', 'status', 'checks', 'diff', 'log'})
_SEGMENT = re.compile(r'\|\||&&|[;|&\n]')
_WRITE_FLAGS = re.compile(r'(^|\s)(-i\S*|--in-place\S*|-delete|-exec\S*|-execdir|-fprint\S*|-fls|-ok\S*|--pre\S*|'
                          r'--output\S*|-O\S*|--open-files-in-pager\S*|--ext-diff|--textconv)(\s|=|$)')
_SAFE_REDIRECT = re.compile(r'\d?>&\d|&?>\s*/dev/null|\d>\s*/dev/null')
_BRANCH_READ = {'-l', '--list', '-v', '-vv', '-a', '-r', '--all', '--remotes', '--show-current', '--no-color'}


def _git_readonly(words: list[str]) -> bool:
    sub_i = next((i for i, w in enumerate(words[1:], 1) if not w.startswith('-')), None)
    if sub_i is None or any(w.startswith(('-c', '-C', '--exec-path', '--git-dir', '--work-tree')) for w in words[1:sub_i]):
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
        return rest in ([], ['-v'], ['--verbose']) or (len(rest) == 2 and rest[0] in ('get-url', 'show'))
    if sub == 'config':
        return bool(rest) and rest[0] in ('--get', '--get-all', '--list', '-l', '--get-regexp', '--show-origin')
    return True


def is_readonly(command: str) -> bool:
    """A command that only reads (best effort, used where no sandbox gives the fact: plan mode without
    bwrap, and whether the mode "Fragen" asks)."""
    probe = _SAFE_REDIRECT.sub(' ', command)
    if re.search(r'[<>]\(|>|\$\(|`', probe) or '<<' in probe:
        return False
    for segment in _SEGMENT.split(probe):
        segment = segment.strip()
        if not segment:
            continue
        try:
            words = shlex.split(segment)
        except ValueError:
            return False
        while words and re.match(r'^\w+=', words[0]):
            words.pop(0)
        if not words:
            continue
        head = words[0].rsplit('/', 1)[-1]
        if _WRITE_FLAGS.search(segment):
            return False
        if head == 'git':
            if not _git_readonly(words):
                return False
            continue
        if head == 'gh':
            if len(words) < 3 or words[2] not in GH_READ:
                return False
            continue
        if head not in READONLY:
            return False
    return True


def check_rule(rule: str) -> str:
    """The rule if valid, else ValueError with the allowed forms."""
    m = re.match(r'^(shell|edit|tool)([:~=])(.+)$', str(rule), re.S)
    if not m:
        raise ValueError(f'Regel erhalten {rule!r}; erlaubt: shell:<glob>, shell~<regex>, shell=<befehl>, '
                         'edit:<glob>, tool:<glob> (z. B. "shell:pytest*", "edit:docs/**", "tool:mcp__github__*")')
    if m.group(2) == '~':
        try:
            re.compile(m.group(3))
        except re.error as err:
            raise ValueError(f'Regel {rule!r}: ungültiger regulärer Ausdruck ({err})') from None
    if m.group(1) != 'shell' and m.group(2) != ':':
        raise ValueError(f'Regel {rule!r}: ~ und = gibt es nur für shell; erlaubt: {m.group(1)}:<glob>')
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
            raise ValueError(f'mode erhalten {self.mode!r}; erlaubt: {", ".join(MODES)} '
                             '(ask = Fragen, auto = Auto-Bearbeiten, all = Alles erlaubt, plan = Plan)')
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
            raise ValueError(f'mode erhalten {mode!r}; erlaubt: {", ".join(MODES)}')
        if mode != self.mode:
            self.mode = mode
            self.changed = True

    def next_mode(self) -> str:
        return CYCLE[(CYCLE.index(self.mode) + 1) % len(CYCLE)]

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
        parts = [f'Modus {self.label} ({self.mode})']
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
    raw = target.strip().strip('"\'')
    raw = re.sub(r'^(\$\{HOME\}|\$HOME|~)(?=/|$)', home, raw)
    raw = re.sub(r'(/\*|/\.\*|/)+$', '', raw) or '/'
    if '$' in raw or '`' in raw:
        return False  # unknown variable: the normal check asks for it
    full = os.path.realpath(raw) if raw.startswith('/') else ''
    return bool(full) and (full in SYSTEM_DIRS or full == home or full == os.path.dirname(home))


def _recursive_deletions(command: str) -> list[str]:
    out = []
    for segment in re.split(r'\|\||&&|[;|&\n()`]|\$\(', command):
        try:
            words = shlex.split(segment, posix=True)
        except ValueError:
            words = segment.split()
        words = [w for w in words if w not in ('sudo', 'doas', 'command', 'nohup', 'time', 'exec', '--')]
        if not words:
            continue
        head = words[0].rsplit('/', 1)[-1]
        if head == 'rm' and any(re.fullmatch(r'-[a-zA-Z]*[rR][a-zA-Z]*|--recursive', w) for w in words[1:]):
            out += [w for w in words[1:] if not w.startswith('-')]
        elif head == 'find' and '-delete' in words and not any(
                w.startswith('-') and w not in ('-delete', '-depth', '-mindepth', '-maxdepth', '-xdev', '-mount')
                for w in words[1:]):
            out += [w for w in words[1:] if not w.startswith('-')][:1]  # everything below it, unfiltered
    return out


def hard_block(command: str) -> Optional[str]:
    for pattern, reason in HARD_BLOCK:
        if pattern.search(command):
            return reason
    home = _home()
    expanded = command.replace('"$HOME"', home).replace("'$HOME'", home)
    if any(_protected(t) for t in _recursive_deletions(expanded)):
        return 'Löschen des Systems oder des Home-Verzeichnisses'
    return None
def escalates(command: str) -> bool:
    return ESCALATION.search(command) is not None
