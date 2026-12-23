"""Model profiles: several endpoints/models in the config, one active per session.

``[models.<name>]`` (or ``[kcode.models.<name>]``) in ``~/.config/kcode/config.toml`` holds what a
served model needs: ``base_url``, ``model`` (the served id), ``context_window`` and optionally
sampling, ``extra_body``, ``headers``, ``reasoning_field``, timeouts. Every budget of a run derives
from the active profile's ``context_window`` (config.py), so a profile switch recomputes all of them.

Secrets never live in the file: ``api_key = "${VAR}"`` / ``api_key_env = "VAR"`` (and ``${VAR}``
in header values) are expanded from the environment at load time; every display masks them.

Health (``/v1/models``): reachable? model id served? the server's ``max_model_len`` against the
profile's window? the loaded checkpoint (server metadata ``root``; else ``checkpoint_file``) against the
profile's ``checkpoint_match`` (glob on the checkpoint name)? Two profiles on one port (stock/uncensored are aliases of the
one loaded checkpoint) are never shown as the other: an unknown checkpoint is marked
"same service – checkpoint unknown". ``start``/``stop``/``switch`` are hints for the human;
kcode runs one only after an explicit confirmation and never on its own.
"""
from __future__ import annotations

import difflib
import fnmatch
import json
import os
import re
import socket
import subprocess
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Optional

from .sandbox import SECRET_ENV, user_path

NAME = re.compile(r'^[A-Za-z0-9_.-]+$')
_VAR = re.compile(r'\$\{([A-Za-z_][A-Za-z0-9_]*)\}')
STANDARD = 'standard'  # the [kcode] values themselves (configs without profiles keep working)

# Profile keys that set the run's Config, and keys that only describe the profile.
CONFIG_KEYS = ('base_url', 'model', 'context_window', 'api_key', 'headers', 'extra_body', 'reasoning_field',
               'reasoning_effort', 'reasoning_effort_via', 'reasoning_effort_map', 'backend', 'tool_call_format',
               'temperature', 'top_p', 'top_k', 'max_reply_tokens', 'request_timeout_s', 'stream', 'vision',
               'keep_recent_tokens', 'price_in', 'price_out', 'currency')
META_KEYS = ('label', 'provider', 'api_key_env', 'health_url', 'checkpoint', 'checkpoint_match', 'checkpoint_file',
             'service', 'start', 'stop', 'switch', 'note', 'log', 'start_timeout_s')
START_TIMEOUT_S = 900   # how long the TUI watches a confirmed start command for a ready server


def expand_secret(value: str, where: str = '') -> str:
    """``${VAR}`` -> the variable's value ('' when unset); other text stays as written. A variable used this way
    holds a secret of kcode's own connection: commands do not get it (``sandbox.child_env``)."""
    if not isinstance(value, str) or '${' not in value:
        return value
    SECRET_ENV.update(_VAR.findall(value))
    return _VAR.sub(lambda m: os.environ.get(m.group(1), ''), value)


def _only_refs(value: Any) -> bool:
    """A secret field holds nothing but ``${VAR}`` references (no literal key in a file)."""
    return isinstance(value, str) and bool(_VAR.search(value)) and not _VAR.sub('', value).strip()


def check_profiles(table: Any, source: str) -> None:
    if not isinstance(table, dict):
        raise ValueError(f'{source}: models must be a table [models.<name>]')
    allowed = set(CONFIG_KEYS) | set(META_KEYS)
    for name, prof in table.items():
        where = f'{source}: models.{name}'
        if not NAME.match(str(name)) or name == STANDARD:
            raise ValueError(f'{where}: name allowed: letters, digits, _ . - (not "{STANDARD}")')
        if not isinstance(prof, dict):
            raise ValueError(f'{where}: must be a table')
        if 'levers' in prof:
            from .config import retired_levers
            retired_levers(prof['levers'], where)
        unknown = sorted(set(prof) - allowed - {'levers'})
        if unknown:
            near = [n for key in unknown for n in difflib.get_close_matches(key, allowed, 1)]
            raise ValueError(f'{where}: unknown keys {", ".join(unknown)}' + (f' – did you mean {", ".join(near)}?' if near else '')
                             + f' Allowed: {", ".join(sorted(allowed))}')
        for key in ('base_url', 'model'):
            if key not in prof or not isinstance(prof[key], str) or not prof[key].strip():
                raise ValueError(f'{where}: {key} is missing (text)')
        if 'context_window' in prof and (not isinstance(prof['context_window'], int) or prof['context_window'] <= 0):
            raise ValueError(f'{where}: context_window must be a positive integer')
        if 'api_key' in prof and prof['api_key'] and not _only_refs(prof['api_key']):
            raise ValueError(f'{where}: api_key only as "${{ENVIRONMENT_VARIABLE}}" (no key in files)')
        if 'api_key_env' in prof and not re.match(r'^[A-Za-z_][A-Za-z0-9_]*$', str(prof['api_key_env'])):
            raise ValueError(f'{where}: api_key_env is the name of an environment variable')
        for key, value in (prof.get('headers') or {}).items():
            if re.search(r'auth|key|token|secret', str(key), re.I) and not _only_refs(value):
                raise ValueError(f'{where}: headers.{key} only as "${{ENVIRONMENT_VARIABLE}}"')
        match = prof.get('checkpoint_match')
        if match is not None and not (isinstance(match, str) or
                                      (isinstance(match, list) and all(isinstance(m, str) for m in match))):
            raise ValueError(f'{where}: checkpoint_match is text or a list of texts')
        if 'start_timeout_s' in prof and (isinstance(prof['start_timeout_s'], bool) or
                                          not isinstance(prof['start_timeout_s'], int) or prof['start_timeout_s'] <= 0):
            raise ValueError(f'{where}: start_timeout_s must be a positive integer (seconds)')
        from . import backends
        if 'backend' in prof and (not isinstance(prof['backend'], str) or prof['backend'] not in backends.MANIFESTS):
            raise ValueError(f'{where}: backend got {prof["backend"]!r}; allowed: {", ".join(backends.MANIFESTS)}')
        if 'tool_call_format' in prof and str(prof['tool_call_format']) not in ('', *backends.TOOL_CALL_FORMATS):
            raise ValueError(f'{where}: tool_call_format got {prof["tool_call_format"]!r}; '
                             f'allowed: {", ".join(backends.TOOL_CALL_FORMATS)}')


def apply_profile(cfg, name: str) -> None:
    """Set the profile's values on ``cfg`` (later env/CLI values still win)."""
    from .config import _coerce
    if name == STANDARD:
        cfg.profile = ''
        return
    if name not in cfg.models:
        known = ', '.join([STANDARD, *sorted(cfg.models)])
        raise ValueError(f'model profile {name!r} unknown; configured: {known} (kcode model list)')
    prof = cfg.models[name]
    # A profile is its own endpoint: key and headers of [kcode] never travel to another profile's server.
    if 'api_key' not in prof and 'api_key_env' not in prof:
        cfg.api_key = ''
    if 'headers' not in prof:
        cfg.headers = {}
    # The way the reasoning effort travels belongs to the endpoint too: unnamed = by the profile's backend.
    if 'reasoning_effort_via' not in prof:
        cfg.reasoning_effort_via = ''
    if 'backend' not in prof:
        cfg.backend = ''
    if 'tool_call_format' not in prof:
        cfg.tool_call_format = ''
    cfg.provider = str(prof.get('provider') or '')
    if 'levers' in prof:  # 0.4.2: switches of the levers, the standard path since 0.4.3
        from .config import retired_levers
        retired_levers(prof['levers'], f'profile {name}')
    for key in CONFIG_KEYS:
        if key in prof:
            setattr(cfg, key, _coerce(key, prof[key], getattr(cfg, key)))
    if prof.get('api_key_env') and not prof.get('api_key'):
        cfg.api_key = '${' + prof['api_key_env'] + '}'
    cfg.profile = name


def public_profiles(models: dict) -> dict:
    """Profiles as written, for displays: secret fields only ever show ``${VAR}`` names."""
    out = {}
    for name, prof in (models or {}).items():
        item = dict(prof)
        if item.get('api_key'):
            item['api_key'] = item['api_key'] if _only_refs(item['api_key']) else '***'
        if item.get('headers'):
            item['headers'] = {k: (v if _only_refs(v) else '***') for k, v in item['headers'].items()}
        out[name] = item
    return out


def mask(text: str, secrets: list[str]) -> str:
    for secret in secrets:
        if secret and len(secret) >= 4:
            text = text.replace(secret, '***')
    return text


@dataclass
class Profile:
    name: str
    label: str
    provider: str
    base_url: str
    model: str
    context_window: int
    api_key: str = ''          # expanded; never displayed
    key_note: str = ''         # e.g. "KCODE_API_KEY not set"
    headers: dict = field(default_factory=dict)
    health_url: str = ''
    checkpoint: str = ''
    checkpoint_match: list = field(default_factory=list)
    checkpoint_file: str = ''
    service: str = ''
    start: str = ''
    stop: str = ''
    switch: str = ''
    note: str = ''
    log: str = ''              # the model server's own log, named on server errors
    start_timeout_s: int = START_TIMEOUT_S
    synthetic: bool = False
    backend: str = ''          # backend manifest name (defaults from models name / provider / model)

    @property
    def title(self) -> str:
        return f'{self.name} – {self.label}' if self.label else self.name

    @property
    def models_url(self) -> str:
        from .backends import manifest_for_values, models_endpoint
        manifest = manifest_for_values(self.backend, self.provider, self.model)
        return self.health_url or models_endpoint(self.base_url, manifest)


def profiles(models: dict, standard) -> list[Profile]:
    """Configured profiles in file order, plus "standard" (the [kcode] values) at the end."""
    from .config import Config
    out = []
    for name, prof in (models or {}).items():
        raw_key = prof.get('api_key') or ('${' + prof['api_key_env'] + '}' if prof.get('api_key_env') else '')
        missing = [m for m in _VAR.findall(raw_key) if not os.environ.get(m)]
        match = prof.get('checkpoint_match') or []
        out.append(Profile(
            name=name, label=str(prof.get('label') or ''), provider=str(prof.get('provider') or 'openai'),
            base_url=prof['base_url'], model=prof['model'],
            context_window=int(prof.get('context_window') or Config.context_window),
            api_key=expand_secret(raw_key), key_note=f'{", ".join(missing)} not set' if missing else '',
            headers={str(k): expand_secret(str(v)) for k, v in (prof.get('headers') or {}).items()},
            health_url=str(prof.get('health_url') or ''), checkpoint=str(prof.get('checkpoint') or ''),
            checkpoint_match=[match] if isinstance(match, str) else list(match),
            checkpoint_file=str(prof.get('checkpoint_file') or ''), service=str(prof.get('service') or ''),
            start=str(prof.get('start') or ''), stop=str(prof.get('stop') or ''),
            switch=str(prof.get('switch') or ''), note=str(prof.get('note') or ''), log=str(prof.get('log') or ''),
            start_timeout_s=int(prof.get('start_timeout_s') or START_TIMEOUT_S),
            backend=str(prof.get('backend') or '')))
    out.append(Profile(name=STANDARD, label='values from [kcode] (no profile)', provider='openai',
                       base_url=standard.base_url, model=standard.model, context_window=standard.context_window,
                       api_key=standard.api_key, headers=dict(standard.headers), synthetic=True,
                       backend=getattr(standard, 'backend', '') or ''))
    return out


def listed(profile_list: list[Profile]) -> list[Profile]:
    """The profiles worth showing: without "standard" when [kcode] names no server."""
    return [p for p in profile_list if p.base_url or not p.synthetic]


def find(profile_list: list[Profile], name: str) -> Optional[Profile]:
    return next((p for p in profile_list if p.name == (name or STANDARD)), None)


def k(tokens: Optional[int]) -> str:
    """150000 -> 150k, 12345 -> 12.3k (header/picker display)."""
    if tokens is None:
        return '?'
    if tokens >= 1000:
        value = tokens / 1000
        return f'{value:.0f}k' if value >= 100 or value == int(value) else f'{value:.1f}k'
    return str(tokens)


@dataclass
class Health:
    reachable: bool = False
    level: str = 'error'        # ok | warning | error
    summary: str = ''
    served: list = field(default_factory=list)   # model ids the server offers
    model_present: Optional[bool] = None
    max_model_len: Optional[int] = None
    checkpoint: str = ''         # the loaded checkpoint as the server/file names it ('' = unknown)
    checkpoint_ok: Optional[bool] = None  # None = could not be checked
    notes: list = field(default_factory=list)
    hint: str = ''               # what the human can do (start/switch command)
    down: bool = False           # certain: no request can work now (nothing listens, wrong address, no key)
    checked_at: float = 0.0

    @property
    def usable(self) -> bool:
        """The server lists its models and the profile's is among them (an HTTP error such as 503 "loading" is not)."""
        return self.level != 'error'


def _checkpoint_name(value: str) -> str:
    value = value.strip().rstrip('/')
    return value.rsplit('/', 1)[-1] if '/' in value else value


def start_hint(profile: Profile) -> str:
    if profile.start:
        return f'start command (only after confirmation): {profile.start}'
    if profile.service:
        return f'start the service {profile.service} (kcode does not start it itself)'
    return f'start the server at {profile.base_url}'


def _get_models(url: str, headers: dict, timeout: float) -> list:
    """The entries of a model list; ValueError when the answer is something else (a web page, another service)."""
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=timeout) as resp:
        data = json.loads(resp.read().decode('utf-8', 'replace'))
    if not isinstance(data, dict) or not isinstance(data.get('data', []), list):
        raise ValueError('no model list')
    return [e for e in data.get('data') or [] if isinstance(e, dict)]


def _v1_address(profile: Profile, headers: dict, timeout: float) -> str:
    """base_url + /v1 when the model list is there instead (the usual slip in base_url), else ''."""
    address = profile.base_url.rstrip('/') + '/v1'
    if profile.health_url or profile.base_url.rstrip('/').endswith('/v1'):
        return ''
    try:
        return address if _get_models(replace(profile, base_url=address).models_url, headers, timeout) else ''
    except (OSError, ValueError):
        return ''


def check_health(profile: Profile, others: list[Profile] = (), timeout: float = 3.0) -> Health:
    """GET /v1/models of the profile; never raises."""
    from .config import endpoint_problem
    health = Health(checked_at=time.time())
    if not profile.base_url.strip() or not profile.model.strip():
        health.summary, health.down = 'no endpoint set (base_url/model missing; choose a profile or [kcode] base_url/model)', True
        return health
    problem = endpoint_problem(profile)
    if problem:
        health.summary, health.down = problem, True
        return health
    headers = {'Accept': 'application/json', **profile.headers}
    if profile.api_key:
        headers['Authorization'] = f'Bearer {profile.api_key}'
    secrets = [profile.api_key, *profile.headers.values()]
    try:
        entries = _get_models(profile.models_url, headers, timeout)
    except (urllib.error.URLError, OSError, ValueError) as err:
        code = err.code if isinstance(err, urllib.error.HTTPError) else None
        reason = getattr(err, 'reason', None) or err
        health.reachable = code is not None or isinstance(err, ValueError)
        if code == 404 or (health.reachable and code is None):  # it answers, but not here
            health.summary = (f'HTTP 404 from {profile.models_url}' if code else
                              f'{profile.models_url} answers, but not with a model list')
            right = _v1_address(profile, headers, timeout)
            health.down = bool(right)
            health.hint = (f'set base_url = "{right}" (with /v1)' if right else
                           'check base_url: the address of an OpenAI-compatible server, usually ending in /v1')
        elif code in (401, 403):
            health.summary = f'HTTP {code} from {profile.models_url} (API key?' + (f' {profile.key_note}' if profile.key_note else '') + ')'
            health.down = not profile.api_key  # without a key it stays that way; a key may only lack the right to list models
            health.hint = (f'set {profile.key_note.removesuffix(" not set")} in the environment, then start kcode again' if profile.key_note else
                           'the server does not accept the key' if profile.api_key else
                           'set the key: api_key = "${VARIABLE}" in the profile, with VARIABLE in the environment')
        elif code is not None:
            health.summary = f'HTTP {code} from {profile.models_url}' + (' (still loading the model?)' if code == 503 else '')
            health.hint = 'wait until the server is ready' if code == 503 else start_hint(profile) if code >= 500 else ''
        else:
            health.down = isinstance(reason, (ConnectionRefusedError, socket.gaierror))
            health.summary = f'unreachable ({reason})'
            health.hint = (start_hint(profile) if not isinstance(reason, TimeoutError) else
                           f'no answer within {timeout:g} s: the server is busy or still starting, or base_url is wrong')
        health.summary = mask(health.summary, secrets)
        return health
    health.reachable = True
    health.served = [str(e.get('id')) for e in entries if e.get('id')]
    entry = next((e for e in entries if e.get('id') == profile.model), None)
    health.model_present = entry is not None if entries else None
    if health.model_present is False:
        health.level = 'error'
        health.summary = f'model id {profile.model} missing (served: {", ".join(health.served) or "none"})'
        health.hint = (f'Another checkpoint/service loaded? {profile.switch}' if profile.switch else
                       f'set model = "{health.served[0]}" or load {profile.model} on the server' if health.served else
                       start_hint(profile))
        return health
    entry = entry or {}
    meta = entry.get('meta') if isinstance(entry.get('meta'), dict) else {}
    for key in ('max_model_len', 'context_length', 'context_window', 'n_ctx'):
        value = entry.get(key, meta.get(key))
        if isinstance(value, int) and value > 0:
            health.max_model_len = value
            break
    if health.max_model_len and health.max_model_len < profile.context_window:
        health.notes.append(f'context {k(health.max_model_len)} instead of {k(profile.context_window)} (kcode uses the '
                            'smaller value: set context_window or start the server with more)')
    # The loaded checkpoint: the server's own word (metadata root = model path) first, else the file.
    root = str(entry.get('root') or entry.get('path') or '')
    if root and root != profile.model and ('/' in root or root not in health.served):
        health.checkpoint = _checkpoint_name(root)
    elif profile.checkpoint_file:
        try:
            health.checkpoint = _checkpoint_name(Path(profile.checkpoint_file).expanduser()
                                                 .read_text(encoding='utf-8').strip().splitlines()[0])
        except (OSError, IndexError):
            pass
    shared = [o for o in others if o.name != profile.name and not o.synthetic
              and o.base_url.rstrip('/') == profile.base_url.rstrip('/')]
    if health.checkpoint and profile.checkpoint_match:
        health.checkpoint_ok = any(fnmatch.fnmatchcase(health.checkpoint.lower(), m.lower())
                                   for m in profile.checkpoint_match)
        if not health.checkpoint_ok:
            how = profile.switch or (f'a restart of {profile.service}' if profile.service else 'a service restart')
            health.notes.append(f'{health.checkpoint} is loaded, profile expects {profile.checkpoint or "/".join(profile.checkpoint_match)}')
            health.hint = f'switching needs {how} (only after confirmation)'
    elif not health.checkpoint and shared:
        health.notes.append('same service – checkpoint unknown')
    if health.checkpoint_ok is False:
        health.level, health.summary = 'error', 'wrong checkpoint loaded'
    elif health.notes:
        health.level, health.summary = 'warning', 'reachable'
    else:
        health.level, health.summary = 'ok', 'reachable'
    if profile.key_note:
        health.notes.append(profile.key_note)
    return health


def active(cfg) -> tuple[Profile, list[Profile]]:
    """The endpoint a run with ``cfg`` talks to (its profile with every flag and variable applied), and all profiles."""
    plist = profiles(cfg.models, cfg)
    found = find(plist, cfg.profile) or plist[-1]
    return replace(found, base_url=cfg.base_url, model=cfg.model, context_window=cfg.context_window, api_key=cfg.api_key,
                   headers=dict(cfg.headers)), plist


def describe(profile: Profile, health: Optional[Health]) -> str:
    """One line for picker/list: status, checkpoint, window."""
    if health is None:
        return 'checking …'
    parts = [health.summary]
    if health.checkpoint:
        parts.append(f'checkpoint {health.checkpoint}')
    parts += health.notes
    if health.max_model_len:
        parts.append(f'server context {k(health.max_model_len)}')
    return ' · '.join(p for p in parts if p)


def served_window(cfg, health: Optional[Health]):
    """The config with the server's real window when it serves less than the profile says (all
    budgets derive from it), plus a note for the report; unchanged otherwise."""
    if health is None or not health.max_model_len or health.max_model_len >= cfg.context_window:
        return cfg, ''
    note = (f'the server serves {health.max_model_len} tokens of context, the configuration says {cfg.context_window}: '
            f'this session uses {health.max_model_len}')
    return replace(cfg, context_window=health.max_model_len), note


def problem_text(profile: Profile, health: Health) -> str:
    """What is wrong with the endpoint and what to do, for a message to the human."""
    where = 'model server' if profile.synthetic else f'profile {profile.name}'
    return f'{where}: {describe(profile, health)}' + (f'\n{health.hint}' if health.hint else '')


def blocks_task(profile: Profile, health: Optional[Health]) -> bool:
    """Certain that a task must not be sent now: nothing answers there, or (a profile that names its checkpoint) another
    one is loaded. Anything a request could get past – a busy server, a model id the list does not show (llama.cpp
    serves every name) – is only a warning."""
    return health is not None and (health.down or health.checkpoint_ok is False
                                   or health.model_present is False and bool(profile.checkpoint_match))


def preflight(cfg) -> tuple[Any, str, str]:
    """One look at the endpoint before a session: (config with the served window, problem, warning). With a problem
    nothing is sent – else the first task would sit through minutes of retries."""
    prof, plist = active(cfg)
    health = check_health(prof, plist)
    if blocks_task(prof, health):
        return cfg, problem_text(prof, health), ''
    if not health.usable:
        return cfg, '', problem_text(prof, health)
    return served_window(cfg, health)[0], '', served_window(cfg, health)[1]


# ---- remembered profile per repository ----------------------------------------------------
def _state_file(runs_dir: Path) -> Path:
    return Path(runs_dir).parent / 'profiles.json'


def remembered_profile(runs_dir: Path, repo, models: dict) -> str:
    try:
        data = json.loads(_state_file(runs_dir).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return ''
    name = (data.get('repos') or {}).get(str(Path(repo).resolve()), '') if isinstance(data, dict) else ''
    return name if name in (models or {}) or name == STANDARD else ''


def remember_profile(runs_dir: Path, repo, name: str) -> None:
    path = _state_file(runs_dir)
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(data, dict):
            data = {}
    except (OSError, ValueError):
        data = {}
    data.setdefault('repos', {})[str(Path(repo).resolve())] = name or STANDARD
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.json.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding='utf-8')
    tmp.replace(path)


def spawn_service_command(command: str, log_dir: Path) -> tuple[Path, subprocess.Popen]:
    """Run a profile's start/stop/switch command detached (only after the human confirmed it);
    its output goes to a log file. Returns the log and the process (``follow_start`` watches it)."""
    log_dir = Path(log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)
    log = log_dir / f'service-{time.strftime("%Y%m%d-%H%M%S")}.log'
    with log.open('ab') as sink:
        proc = subprocess.Popen(['bash', '-c', command], stdout=sink, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, start_new_session=True, cwd=str(Path.home()),
                                env={**os.environ, 'PATH': user_path()})
    return log, proc


def run_service_command(command: str, log_dir: Path) -> Path:
    """``spawn_service_command`` without waiting for anything (``kcode model start``)."""
    return spawn_service_command(command, log_dir)[0]


def log_tail(path: Path, lines: int = 20) -> str:
    """The last lines of a log ('' when it is missing or empty)."""
    try:
        with Path(path).expanduser().open('rb') as fh:
            fh.seek(0, os.SEEK_END)
            fh.seek(max(0, fh.tell() - 64 * 1024))
            text = fh.read().decode('utf-8', 'replace')
    except OSError:
        return ''
    return '\n'.join(text.rstrip('\n').splitlines()[-lines:])


def follow_start(proc: subprocess.Popen, log: Path, check, timeout_s: float = START_TIMEOUT_S,
                 interval_s: float = 3.0, stop=None, on_progress=None) -> tuple[bool, str]:
    """Watch a confirmed start command until the server is ready, the command fails, the time is
    up or ``stop`` (threading.Event) is set. ``check()`` returns a Health. The result is honest:
    ``(True, "… ready …")`` or ``(False, "start failed: …")``, always with the command's
    exit status and the last log lines. The process itself is never stopped by kcode."""
    started = time.monotonic()
    while True:
        health = check()
        code = proc.poll()  # after the check: a command that brought the server up has its exit status
        waited = int(time.monotonic() - started)
        state = f'command still running (PID {proc.pid})' if code is None else f'command ended with exit {code}'
        if health.usable:
            head, ok = f'server ready after {waited} s ({health.summary}); {state}', True
        elif code not in (None, 0):
            head, ok = f'start failed: {state}; server not ready ({health.summary})', False
        elif time.monotonic() - started >= timeout_s:
            head, ok = f'start failed: not ready after {waited} s ({health.summary}); {state}', False
        elif stop is not None and stop.is_set():
            return False, f'waiting for the start aborted after {waited} s; {state}. Log: {log}'
        else:
            if on_progress is not None:
                on_progress(waited, health)
            if stop is not None:
                stop.wait(interval_s)
            else:
                time.sleep(interval_s)
            continue
        tail = log_tail(log)
        return ok, f'{head}\nLog: {log}' + (f'\n--- last lines ---\n{tail}' if tail else ' (empty)')


def server_error_hint(cfg) -> str:
    """Where the model server's log is, for a 5xx of the active profile ('' when unknown)."""
    prof = (getattr(cfg, 'models', None) or {}).get(getattr(cfg, 'profile', '') or '') or {}
    if prof.get('log'):
        return f'Log: {prof["log"]}'
    if prof.get('service'):
        return f'log of the service {prof["service"]}: journalctl (--user) -u {prof["service"]}'
    if any(prof.get(key) for key in ('start', 'stop', 'switch')):
        log_dir = cfg.runs_dir().parent / 'services'
        logs = sorted(log_dir.glob('service-*.log'))
        return f'last kcode start log: {logs[-1]}' if logs else f'start logs of kcode: {log_dir}'
    return ''
