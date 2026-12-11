"""Model profiles: several endpoints/models in the config, one active per session.

``[models.<name>]`` (or ``[kch.models.<name>]``) in ``~/.config/kch/config.toml`` holds what a
served model needs: ``base_url``, ``model`` (the served id), ``context_window`` and optionally
sampling, ``extra_body``, ``headers``, ``reasoning_field``, timeouts. Every budget of a run derives
from the active profile's ``context_window`` (config.py), so a profile switch recomputes all of them.

Secrets never live in the file: ``api_key = "${VAR}"`` / ``api_key_env = "VAR"`` (and ``${VAR}``
in header values) are expanded from the environment at load time; every display masks them.

Health (``/v1/models``): reachable? model id served? the server's ``max_model_len`` against the
profile's window? the loaded checkpoint (vLLM ``root``; else ``checkpoint_file``) against the
profile's ``checkpoint_match`` (glob on the checkpoint name)? Two profiles on one port (Qwen stock/uncensored are aliases of the
one loaded checkpoint) are never shown as the other: an unknown checkpoint is marked
"gleicher Dienst – Checkpoint unbekannt". ``start``/``stop``/``switch`` are hints for the human;
kch runs one only after an explicit confirmation and never on its own.
"""
from __future__ import annotations

import fnmatch
import json
import os
import re
import subprocess
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

NAME = re.compile(r'^[A-Za-z0-9_.-]+$')
_VAR = re.compile(r'\$\{([A-Za-z_][A-Za-z0-9_]*)\}')
STANDARD = 'standard'  # the [kch] values themselves (configs without profiles keep working)

# Profile keys that set the run's Config, and keys that only describe the profile.
CONFIG_KEYS = ('base_url', 'model', 'context_window', 'api_key', 'headers', 'extra_body', 'reasoning_field',
               'reasoning_effort', 'reasoning_effort_via', 'reasoning_effort_map',
               'temperature', 'top_p', 'top_k', 'max_reply_tokens', 'request_timeout_s', 'stream', 'vision',
               'keep_recent_tokens', 'price_in', 'price_out', 'currency')
META_KEYS = ('label', 'provider', 'api_key_env', 'health_url', 'checkpoint', 'checkpoint_match', 'checkpoint_file',
             'service', 'start', 'stop', 'switch', 'note', 'log', 'start_timeout_s')
START_TIMEOUT_S = 900   # how long the TUI watches a confirmed start command for a ready server


def expand_secret(value: str, where: str = '') -> str:
    """``${VAR}`` -> the variable's value ('' when unset); other text stays as written."""
    if not isinstance(value, str) or '${' not in value:
        return value
    return _VAR.sub(lambda m: os.environ.get(m.group(1), ''), value)


def _only_refs(value: Any) -> bool:
    """A secret field holds nothing but ``${VAR}`` references (no literal key in a file)."""
    return isinstance(value, str) and bool(_VAR.search(value)) and not _VAR.sub('', value).strip()


def check_profiles(table: Any, source: str) -> None:
    if not isinstance(table, dict):
        raise ValueError(f'{source}: models muss eine Tabelle [models.<name>] sein')
    allowed = set(CONFIG_KEYS) | set(META_KEYS)
    for name, prof in table.items():
        where = f'{source}: models.{name}'
        if not NAME.match(str(name)) or name == STANDARD:
            raise ValueError(f'{where}: Name erlaubt: Buchstaben, Ziffern, _ . - (nicht "{STANDARD}")')
        if not isinstance(prof, dict):
            raise ValueError(f'{where}: muss eine Tabelle sein')
        if 'levers' in prof:
            from .config import retired_levers
            retired_levers(prof['levers'], where)
        unknown = sorted(set(prof) - allowed - {'levers'})
        if unknown:
            raise ValueError(f'{where}: unbekannte Schlüssel {", ".join(unknown)}; erlaubt: {", ".join(sorted(allowed))}')
        for key in ('base_url', 'model'):
            if key not in prof or not isinstance(prof[key], str) or not prof[key].strip():
                raise ValueError(f'{where}: {key} fehlt (Text)')
        if 'context_window' in prof and (not isinstance(prof['context_window'], int) or prof['context_window'] <= 0):
            raise ValueError(f'{where}: context_window muss eine positive ganze Zahl sein')
        if 'api_key' in prof and prof['api_key'] and not _only_refs(prof['api_key']):
            raise ValueError(f'{where}: api_key nur als "${{UMGEBUNGSVARIABLE}}" (kein Schlüssel in Dateien)')
        if 'api_key_env' in prof and not re.match(r'^[A-Za-z_][A-Za-z0-9_]*$', str(prof['api_key_env'])):
            raise ValueError(f'{where}: api_key_env ist der Name einer Umgebungsvariable')
        for key, value in (prof.get('headers') or {}).items():
            if re.search(r'auth|key|token|secret', str(key), re.I) and not _only_refs(value):
                raise ValueError(f'{where}: headers.{key} nur als "${{UMGEBUNGSVARIABLE}}"')
        match = prof.get('checkpoint_match')
        if match is not None and not (isinstance(match, str) or
                                      (isinstance(match, list) and all(isinstance(m, str) for m in match))):
            raise ValueError(f'{where}: checkpoint_match ist Text oder Liste von Texten')
        if 'start_timeout_s' in prof and (isinstance(prof['start_timeout_s'], bool) or
                                          not isinstance(prof['start_timeout_s'], int) or prof['start_timeout_s'] <= 0):
            raise ValueError(f'{where}: start_timeout_s muss eine positive ganze Zahl (Sekunden) sein')


def apply_profile(cfg, name: str) -> None:
    """Set the profile's values on ``cfg`` (later env/CLI values still win)."""
    from .config import _coerce
    if name == STANDARD:
        cfg.profile = ''
        return
    if name not in cfg.models:
        known = ', '.join([STANDARD, *sorted(cfg.models)])
        raise ValueError(f'Modellprofil {name!r} unbekannt; konfiguriert: {known} (kch model list)')
    prof = cfg.models[name]
    # A profile is its own endpoint: key and headers of [kch] never travel to another profile's server.
    if 'api_key' not in prof and 'api_key_env' not in prof:
        cfg.api_key = ''
    if 'headers' not in prof:
        cfg.headers = {}
    # The way the Denkstufe travels belongs to the endpoint too: unnamed = by the profile's provider.
    if 'reasoning_effort_via' not in prof:
        cfg.reasoning_effort_via = ''
    cfg.provider = str(prof.get('provider') or '')
    if 'levers' in prof:  # 0.4.2: switches of the levers, the standard path since 0.4.3
        from .config import retired_levers
        retired_levers(prof['levers'], f'Profil {name}')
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
    key_note: str = ''         # e.g. "KCH_API_KEY nicht gesetzt"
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
    log: str = ''              # the model server's own log (vLLM), named on server errors
    start_timeout_s: int = START_TIMEOUT_S
    synthetic: bool = False

    @property
    def models_url(self) -> str:
        return self.health_url or self.base_url.rstrip('/') + '/models'


def profiles(models: dict, standard) -> list[Profile]:
    """Configured profiles in file order, plus "standard" (the [kch] values) at the end."""
    from .config import Config
    out = []
    for name, prof in (models or {}).items():
        raw_key = prof.get('api_key') or ('${' + prof['api_key_env'] + '}' if prof.get('api_key_env') else '')
        missing = [m for m in _VAR.findall(raw_key) if not os.environ.get(m)]
        match = prof.get('checkpoint_match') or []
        out.append(Profile(
            name=name, label=str(prof.get('label') or name), provider=str(prof.get('provider') or 'openai'),
            base_url=prof['base_url'], model=prof['model'],
            context_window=int(prof.get('context_window') or Config.context_window),
            api_key=expand_secret(raw_key), key_note=f'{", ".join(missing)} nicht gesetzt' if missing else '',
            headers={str(k): expand_secret(str(v)) for k, v in (prof.get('headers') or {}).items()},
            health_url=str(prof.get('health_url') or ''), checkpoint=str(prof.get('checkpoint') or ''),
            checkpoint_match=[match] if isinstance(match, str) else list(match),
            checkpoint_file=str(prof.get('checkpoint_file') or ''), service=str(prof.get('service') or ''),
            start=str(prof.get('start') or ''), stop=str(prof.get('stop') or ''),
            switch=str(prof.get('switch') or ''), note=str(prof.get('note') or ''), log=str(prof.get('log') or ''),
            start_timeout_s=int(prof.get('start_timeout_s') or START_TIMEOUT_S)))
    out.append(Profile(name=STANDARD, label='Werte aus [kch] (ohne Profil)', provider='openai',
                       base_url=standard.base_url, model=standard.model, context_window=standard.context_window,
                       api_key=standard.api_key, headers=dict(standard.headers), synthetic=True))
    return out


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
    level: str = 'fehler'        # ok | warnung | fehler
    summary: str = ''
    served: list = field(default_factory=list)   # model ids the server offers
    model_present: Optional[bool] = None
    max_model_len: Optional[int] = None
    checkpoint: str = ''         # the loaded checkpoint as the server/file names it ('' = unknown)
    checkpoint_ok: Optional[bool] = None  # None = could not be checked
    notes: list = field(default_factory=list)
    hint: str = ''               # what the human can do (start/switch command)
    checked_at: float = 0.0

    @property
    def usable(self) -> bool:
        return self.reachable and self.model_present is not False and self.checkpoint_ok is not False

    @property
    def window_short(self) -> bool:
        return 'statt' in ' '.join(self.notes)


def _checkpoint_name(value: str) -> str:
    value = value.strip().rstrip('/')
    return value.rsplit('/', 1)[-1] if '/' in value else value


def start_hint(profile: Profile) -> str:
    if profile.start:
        return f'Startbefehl (nur nach Bestätigung): {profile.start}'
    if profile.service:
        return f'Dienst {profile.service} starten (kch startet ihn nicht selbst)'
    return f'Server unter {profile.base_url} starten'


def check_health(profile: Profile, others: list[Profile] = (), timeout: float = 3.0) -> Health:
    """GET /v1/models of the profile; never raises."""
    health = Health(checked_at=time.time())
    if not profile.base_url.strip() or not profile.model.strip():
        health.summary = 'kein Endpunkt gesetzt (base_url/model fehlen; Profil wählen oder [kch] base_url/model)'
        return health
    headers = {'Accept': 'application/json', **profile.headers}
    if profile.api_key:
        headers['Authorization'] = f'Bearer {profile.api_key}'
    secrets = [profile.api_key, *profile.headers.values()]
    try:
        request = urllib.request.Request(profile.models_url, headers=headers)
        with urllib.request.urlopen(request, timeout=timeout) as resp:
            data = json.loads(resp.read().decode('utf-8', 'replace'))
    except urllib.error.HTTPError as err:
        health.reachable = True
        health.summary = mask(f'HTTP {err.code} von {profile.models_url}', secrets)
        if err.code in (401, 403):
            health.summary += ' (API-Schlüssel?' + (f' {profile.key_note}' if profile.key_note else '') + ')'
        health.hint = start_hint(profile) if err.code >= 500 else ''
        return health
    except (urllib.error.URLError, OSError, ValueError) as err:
        reason = getattr(err, 'reason', err)
        health.summary = mask(f'nicht erreichbar ({reason})', secrets)
        health.hint = start_hint(profile)
        return health
    health.reachable = True
    entries = [e for e in (data.get('data') if isinstance(data, dict) else None) or [] if isinstance(e, dict)]
    health.served = [str(e.get('id')) for e in entries if e.get('id')]
    entry = next((e for e in entries if e.get('id') == profile.model), None)
    health.model_present = entry is not None if entries else None
    if health.model_present is False:
        health.level = 'fehler'
        health.summary = f'Modell-ID {profile.model} fehlt (angeboten: {", ".join(health.served) or "keine"})'
        health.hint = (f'Anderer Checkpoint/Dienst geladen? {profile.switch}' if profile.switch else start_hint(profile))
        return health
    entry = entry or {}
    meta = entry.get('meta') if isinstance(entry.get('meta'), dict) else {}
    for key in ('max_model_len', 'context_length', 'context_window', 'n_ctx'):
        value = entry.get(key, meta.get(key))
        if isinstance(value, int) and value > 0:
            health.max_model_len = value
            break
    if health.max_model_len and health.max_model_len < profile.context_window:
        health.notes.append(f'Server läuft mit {k(health.max_model_len)} statt {k(profile.context_window)} – '
                            'Server mit vollem Kontext starten? (kch nutzt bis dahin den echten Wert für alle Budgets)')
    # The loaded checkpoint: the server's own word (vLLM: root = model path) first, else the file.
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
            how = profile.switch or (f'Neustart von {profile.service}' if profile.service else 'Dienst-Neustart')
            health.notes.append(f'geladen ist {health.checkpoint}, Profil erwartet {profile.checkpoint or "/".join(profile.checkpoint_match)}')
            health.hint = f'Wechsel braucht {how} (nur nach Bestätigung)'
    elif not health.checkpoint and shared:
        health.notes.append('gleicher Dienst – Checkpoint unbekannt')
    if health.checkpoint_ok is False:
        health.level, health.summary = 'fehler', 'falscher Checkpoint geladen'
    elif health.notes:
        health.level, health.summary = 'warnung', 'erreichbar'
    else:
        health.level, health.summary = 'ok', 'erreichbar'
    if profile.key_note:
        health.notes.append(profile.key_note)
    return health


def describe(profile: Profile, health: Optional[Health]) -> str:
    """One line for picker/list: status, checkpoint, window."""
    if health is None:
        return 'prüfe …'
    parts = [health.summary]
    if health.checkpoint:
        parts.append(f'Checkpoint {health.checkpoint}')
    parts += health.notes
    if health.max_model_len:
        parts.append(f'Server-Kontext {k(health.max_model_len)}')
    return ' · '.join(p for p in parts if p)


def served_window(cfg, health: Optional[Health]):
    """The config with the server's real window when it serves less than the profile says (all
    budgets derive from it), plus a note for the report; unchanged otherwise."""
    from dataclasses import replace
    if health is None or not health.max_model_len or health.max_model_len >= cfg.context_window:
        return cfg, ''
    note = (f'Server bedient nur {health.max_model_len} Tokens Kontext (Profil: {cfg.context_window}); '
            f'Sitzung mit {health.max_model_len} – Server mit vollem Kontext starten.')
    return replace(cfg, context_window=health.max_model_len), note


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
    log = log_dir / f'dienst-{time.strftime("%Y%m%d-%H%M%S")}.log'
    with log.open('ab') as sink:
        proc = subprocess.Popen(['bash', '-c', command], stdout=sink, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, start_new_session=True, cwd=str(Path.home()))
    return log, proc


def run_service_command(command: str, log_dir: Path) -> Path:
    """``spawn_service_command`` without waiting for anything (``kch model start``)."""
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
    ``(True, "… bereit …")`` or ``(False, "Start fehlgeschlagen: …")``, always with the command's
    exit status and the last log lines. The process itself is never stopped by kch."""
    started = time.monotonic()
    while True:
        health = check()
        code = proc.poll()  # after the check: a command that brought the server up has its exit status
        waited = int(time.monotonic() - started)
        state = f'Befehl läuft noch (PID {proc.pid})' if code is None else f'Befehl beendet mit Exit {code}'
        if health.usable:
            head, ok = f'Server bereit nach {waited} s ({health.summary}); {state}', True
        elif code not in (None, 0):
            head, ok = f'Start fehlgeschlagen: {state}; Server nicht bereit ({health.summary})', False
        elif time.monotonic() - started >= timeout_s:
            head, ok = f'Start fehlgeschlagen: nach {waited} s nicht bereit ({health.summary}); {state}', False
        elif stop is not None and stop.is_set():
            return False, f'Warten auf den Start abgebrochen nach {waited} s; {state}. Log: {log}'
        else:
            if on_progress is not None:
                on_progress(waited, health)
            if stop is not None:
                stop.wait(interval_s)
            else:
                time.sleep(interval_s)
            continue
        tail = log_tail(log)
        return ok, f'{head}\nLog: {log}' + (f'\n--- letzte Zeilen ---\n{tail}' if tail else ' (leer)')


def server_error_hint(cfg) -> str:
    """Where the model server's log is, for a 5xx of the active profile ('' when unknown)."""
    prof = (getattr(cfg, 'models', None) or {}).get(getattr(cfg, 'profile', '') or '') or {}
    if prof.get('log'):
        return f'Log: {prof["log"]}'
    if prof.get('service'):
        return f'Log des Dienstes {prof["service"]}: journalctl (--user) -u {prof["service"]}'
    if any(prof.get(key) for key in ('start', 'stop', 'switch')):
        log_dir = cfg.runs_dir().parent / 'dienste'
        logs = sorted(log_dir.glob('dienst-*.log'))
        return f'letztes kch-Startlog: {logs[-1]}' if logs else f'Startlogs von kch: {log_dir}'
    return ''
