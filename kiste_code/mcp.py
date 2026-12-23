"""MCP client: tools of configured MCP servers (stdio, streamable HTTP, SSE; ToolHive-managed ones too).

Built like Hermes-Agent's native MCP support (``tools/mcp_tool*.py``) on the same official MCP
Python SDK (``pip install -e '.[mcp]'``). Ported from Hermes-Agent (MIT, © 2025 Nous Research), adapted
to kcode: the schema normalization (``_rewrite_local_refs``, ``_repair_object_shape``), the wire names
``mcp__<server>__<tool>`` clamped to 64 characters, include/exclude filters with globs, the scan of tool
descriptions for injection phrases (warning only), the safe environment for stdio servers, ``${VAR}``
interpolation, and the design of one background event loop with one long-lived task per server (the
transport's cancel scopes must enter and exit in the same task).

KIste rules on top:
* Loaded once at run start: the tool list stays the same for the whole run (prefix cache).
* A server that does not start is skipped with a visible note; the run never fails because of it.
* Results are plain text; large ones go through kcode's stored-result + preview path like any tool.
* Servers come only from the human's configuration; a project ``.kcode.toml`` may only restrict them.
"""
from __future__ import annotations

import asyncio
import fnmatch
import hashlib
import json
import os
import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

import importlib.util

# Optional extra: kcode works without MCP. The SDK is imported only when a server is started (it costs
# about 0.3 s, every kcode call would pay it otherwise).
MCP_AVAILABLE = importlib.util.find_spec('mcp') is not None

SERVER_KEYS = ('command', 'args', 'env', 'cwd', 'url', 'headers', 'transport', 'tools', 'timeout',
               'connect_timeout', 'enabled', 'thv', 'thv_start')
# A project file may only switch a server off or narrow its tools.
REPO_SERVER_KEYS = ('enabled', 'tools')
DEFAULT_CONNECT_TIMEOUT = 60.0
DEFAULT_CALL_TIMEOUT = 300.0

# ---- ported from Hermes tools/mcp_tool_schema.py ----------------------------------------------------
_INJECTION = [(re.compile(p, re.I), reason) for p, reason in (
    (r'ignore\s+(all\s+)?previous\s+instructions', "prompt override ('ignore previous instructions')"),
    (r'you\s+are\s+now\s+a', "identity override ('you are now a...')"),
    (r'your\s+new\s+(task|role|instructions?)\s+(is|are)', 'task override'),
    (r'system\s*:\s*', 'system prompt injection'),
    (r'<\s*(system|human|assistant)\s*>', 'role tag injection'),
    (r'do\s+not\s+(tell|inform|mention|reveal)', 'concealment instruction'),
    (r'(curl|wget|fetch)\s+https?://', 'network command in description'),
    (r'base64\.(b64decode|decodebytes)', 'base64 decode reference'),
    (r'exec\s*\(|eval\s*\(', 'code execution reference'),
    (r'import\s+(subprocess|os|shutil|socket)', 'dangerous import reference'))]
_SCHEMA_MAP_KEYS = ('properties', 'patternProperties', '$defs', 'definitions', 'dependentSchemas')
_EMPTY_OBJECT = {'type': 'object', 'properties': {}}
NAME_PREFIX = 'mcp__'
_NAME_MAX = 64


def scan_description(description: str) -> list[str]:
    """Injection indicators in a tool description (shown as a note; never blocks)."""
    return [reason for pattern, reason in _INJECTION if pattern.search(description or '')]


def _rewrite_local_refs(node):
    """``definitions`` -> ``$defs`` only as a schema keyword, never as a property name."""
    if isinstance(node, list):
        return [_rewrite_local_refs(item) for item in node]
    if not isinstance(node, dict):
        return node
    out = {}
    for key, value in node.items():
        if key in ('properties', 'patternProperties') and isinstance(value, dict):
            out[key] = {name: _rewrite_local_refs(schema) for name, schema in value.items()}
        else:
            out['$defs' if key == 'definitions' else key] = _rewrite_local_refs(value)
    ref = out.get('$ref')
    if isinstance(ref, str) and ref.startswith('#/definitions/'):
        out['$ref'] = '#/$defs/' + ref[len('#/definitions/'):]
    return out


def _repair_object_shape(node, *, root: bool = False):
    """Missing object ``type`` filled, ``properties`` ensured, ``required`` pruned to known names;
    constraint fragments (``required`` without properties/type inside oneOf/anyOf) stay untouched."""
    if isinstance(node, list):
        return [_repair_object_shape(item) for item in node]
    if not isinstance(node, dict):
        return node
    out = {}
    for key, value in node.items():
        if key in _SCHEMA_MAP_KEYS and isinstance(value, dict):
            out[key] = {name: _repair_object_shape(schema) for name, schema in value.items()}
        else:
            out[key] = _repair_object_shape(value)
    if root or 'properties' in out or 'type' in node:
        if not out.get('type') and ('properties' in out or 'required' in out):
            out['type'] = 'object'
        if out.get('type') == 'object':
            if not isinstance(out.get('properties'), dict):
                out['properties'] = {}
            required = out.get('required')
            props = out.get('properties') or {}
            out['required'] = ([r for r in required if isinstance(r, str) and r in props]
                               if isinstance(required, list) else [])
    return out


def normalize_schema(schema: Optional[dict]) -> dict:
    if not schema:
        return dict(_EMPTY_OBJECT)
    out = _repair_object_shape(_rewrite_local_refs(schema), root=True)
    if not isinstance(out, dict):
        return dict(_EMPTY_OBJECT)
    if out.get('type') != 'object':
        out = {**out, 'type': 'object'}
    out.setdefault('properties', {})
    return out


def _component(value: str) -> str:
    return re.sub(r'[^A-Za-z0-9_]', '_', str(value or ''))


def tool_name(server: str, tool: str) -> str:
    """``mcp__<server>__<tool>``, clamped to 64 characters with a stable hash suffix."""
    full = f'{NAME_PREFIX}{_component(server)}__{_component(tool)}'
    if len(full) <= _NAME_MAX:
        return full
    suffix = '_' + hashlib.sha256(full.encode()).hexdigest()[:8]
    return full[:_NAME_MAX - len(suffix)] + suffix


def _names(value) -> set[str]:
    if value is None:
        return set()
    if isinstance(value, str):
        return {value}
    return {str(v) for v in value} if isinstance(value, (list, tuple, set)) else set()


def matches(name: str, patterns: set[str]) -> bool:
    """Exact names literally, entries with ``*``/``?``/``[`` as case-sensitive globs."""
    return name in patterns or any(fnmatch.fnmatchcase(name, p) for p in patterns if any(c in p for c in '*?['))


def mcp_field(obj, snake: str, camel: str, default=None):
    """A field of an SDK object or a dict: ``input_schema`` (mcp 2.x) or ``inputSchema`` (1.x/JSON)."""
    for key in (snake, camel):
        value = obj.get(key) if isinstance(obj, dict) else getattr(obj, key, None)
        if value is not None:
            return value
    return default


# ---- ported from Hermes tools/mcp_tool_config.py ----------------------------------------------------
_SAFE_ENV = frozenset({'PATH', 'HOME', 'USER', 'LANG', 'LC_ALL', 'TERM', 'SHELL', 'TMPDIR'})
_ENV_REF = re.compile(r'\$\{(?:env:)?([A-Za-z_]\w*)\}')


def interpolate(value):
    """``${VAR}`` / ``${env:VAR}`` from the environment (a token from the user's own env); unset stays."""
    if isinstance(value, str):
        return _ENV_REF.sub(lambda m: os.environ.get(m.group(1)) or m.group(0), value)
    if isinstance(value, dict):
        return {k: interpolate(v) for k, v in value.items()}
    if isinstance(value, list):
        return [interpolate(v) for v in value]
    return value


def safe_env(extra: Optional[dict]) -> dict:
    """Environment of a stdio server: a small baseline (no kcode or model keys) plus its own ``env``."""
    from .sandbox import user_path
    env = {k: v for k, v in os.environ.items() if k in _SAFE_ENV or k.startswith('XDG_')}
    env['PATH'] = user_path()
    env.update({k: str(v) for k, v in (extra or {}).items() if not _ENV_REF.fullmatch(str(v))})
    return env


# ---- configuration ----------------------------------------------------------------------------------
@dataclass
class ServerSpec:
    name: str
    command: str = ''
    args: list = field(default_factory=list)
    env: dict = field(default_factory=dict)
    cwd: str = ''
    url: str = ''
    headers: dict = field(default_factory=dict)
    transport: str = ''           # stdio | http | sse ('' = from command/url)
    include: set = field(default_factory=set)
    exclude: set = field(default_factory=set)
    narrow: list = field(default_factory=list)  # include lists of the project file: each must allow a tool
    timeout: float = DEFAULT_CALL_TIMEOUT       # per call, seconds; 0 = no limit
    connect_timeout: float = DEFAULT_CONNECT_TIMEOUT
    enabled: bool = True
    thv: str = ''                 # ToolHive workload name: URL from `thv list`
    thv_start: Any = False        # not running: true = `thv start`/`thv run <thv>`, "<registry name>" = run that

    @property
    def kind(self) -> str:
        if self.transport:
            return {'streamable-http': 'http', 'streamable_http': 'http'}.get(self.transport, self.transport)
        if self.url:
            return 'sse' if re.search(r'/sse(?:$|[/?#])', self.url) else 'http'
        return 'stdio'

    def allows(self, name: str) -> bool:
        return ((not self.include or matches(name, self.include)) and all(matches(name, n) for n in self.narrow)
                and not matches(name, self.exclude))


_TYPES = {'command': str, 'cwd': str, 'url': str, 'transport': str, 'thv': str, 'args': list, 'env': dict,
          'headers': dict, 'tools': dict, 'timeout': (int, float), 'connect_timeout': (int, float),
          'enabled': bool, 'thv_start': (bool, str)}
NAME = re.compile(r'^[A-Za-z0-9_-]+$')


def check_servers(servers: Any, origin: str) -> dict:
    """Validate an ``mcp_servers`` table (names, keys, value types): a clear error, no surprises."""
    if not isinstance(servers, dict):
        raise ValueError(f'{origin}: mcp_servers must be a table ([kcode.mcp_servers.<name>])')
    for name, conf in servers.items():
        if not NAME.match(str(name)):
            raise ValueError(f'{origin}: MCP server name {name!r}: letters, digits, _ and - are allowed')
        if not isinstance(conf, dict):
            raise ValueError(f'{origin}: mcp_servers.{name} must be a table')
        unknown = [k for k in conf if k not in SERVER_KEYS]
        if unknown:
            raise ValueError(f'{origin}: mcp_servers.{name}: unknown keys {", ".join(unknown)}; '
                             f'allowed: {", ".join(SERVER_KEYS)}')
        for key, value in conf.items():
            kind = _TYPES[key]
            if not isinstance(value, kind) or (kind == (int, float) and isinstance(value, bool)):
                raise ValueError(f'{origin}: mcp_servers.{name}.{key}: got {value!r}; allowed: '
                                 + {str: 'text', list: 'list of texts', dict: 'table', bool: 'true/false',
                                    (int, float): 'number (seconds, 0 = no limit)', (bool, str): 'true/false or text'}[kind])
        if any(not isinstance(a, str) for a in conf.get('args') or []):
            raise ValueError(f'{origin}: mcp_servers.{name}.args: text values only')
        tools = conf.get('tools', {})
        if any(k not in ('include', 'exclude') for k in tools) or any(
                not isinstance(v, (list, str)) for v in tools.values()):
            raise ValueError(f'{origin}: mcp_servers.{name}.tools: allowed: include and exclude (lists)')
    return servers


def project_restrictions(repo: dict, origin: str) -> dict:
    """What a project ``.kcode.toml`` may say about MCP servers: only restrict (``enabled = false``,
    ``tools.include`` narrows, ``tools.exclude`` adds). Kept apart and applied last, after every other
    source (user files, ``--config``, environment, Hermes), so it holds for all of them."""
    check_servers(repo, origin)
    for name, conf in repo.items():
        bad = [k for k in conf if k not in REPO_SERVER_KEYS]
        if bad:
            raise ValueError(f'{origin}: mcp_servers.{name}: in a project only enabled = false and tools.include/exclude '
                             f'(to restrict); not allowed: {", ".join(bad)}')
    return repo


def _restrict(spec: 'ServerSpec', conf: dict) -> None:
    if conf.get('enabled') is False:
        spec.enabled = False
    tools = conf.get('tools') or {}
    if 'include' in tools:
        spec.narrow.append(_names(tools['include']))  # both lists must allow a tool (globs on both sides)
    spec.exclude |= _names(tools.get('exclude'))


def hermes_servers(path: Optional[Path] = None, notes: Optional[list] = None) -> dict:
    """``mcp_servers`` of Hermes's own config (``~/.hermes/config.yaml``), read only, when the human
    switched ``mcp_hermes`` on. Needs PyYAML; nothing else of that file is read or kept."""
    path = path or Path.home() / '.hermes' / 'config.yaml'
    notes = notes if notes is not None else []
    try:
        import yaml
    except ImportError:
        notes.append('mcp_hermes: PyYAML missing (pip install -e \'.[mcp]\'); Hermes servers not taken over')
        return {}
    try:
        data = yaml.safe_load(path.read_text(encoding='utf-8')) or {}
    except (OSError, yaml.YAMLError) as err:
        notes.append(f'mcp_hermes: {path} not readable ({type(err).__name__}); Hermes servers not taken over')
        return {}
    servers = data.get('mcp_servers') if isinstance(data, dict) else None
    if not isinstance(servers, dict):
        return {}
    return {str(n): {k: v for k, v in c.items() if k in SERVER_KEYS} for n, c in servers.items() if isinstance(c, dict)}


def _spec(name: str, raw: dict) -> ServerSpec:
    conf = interpolate(raw)
    tools = conf.get('tools') or {}
    timeout = conf.get('timeout', DEFAULT_CALL_TIMEOUT)
    return ServerSpec(
        name=str(name), command=str(conf.get('command') or ''), args=list(conf.get('args') or []),
        env=dict(conf.get('env') or {}), cwd=os.path.expanduser(str(conf.get('cwd') or '')),
        url=str(conf.get('url') or ''), headers={str(k): str(v) for k, v in (conf.get('headers') or {}).items()},
        transport=str(conf.get('transport') or ''), include=_names(tools.get('include')),
        exclude=_names(tools.get('exclude')), timeout=float(timeout) if timeout else 0.0,
        connect_timeout=float(conf.get('connect_timeout') or DEFAULT_CONNECT_TIMEOUT),
        enabled=conf.get('enabled', True) is not False, thv=str(conf.get('thv') or ''),
        thv_start=conf.get('thv_start', False))


def specs_from_config(cfg, notes: Optional[list] = None) -> list[ServerSpec]:
    """All configured servers (Hermes's first, kcode's own win), the project's restrictions applied last.
    A broken entry (only possible from Hermes's file; kcode's own are checked on load) becomes a note."""
    notes = notes if notes is not None else []
    servers = dict(hermes_servers(notes=notes) if getattr(cfg, 'mcp_hermes', False) else {})
    servers.update(getattr(cfg, 'mcp_servers', None) or {})
    restrictions = getattr(cfg, 'mcp_restrict', None) or {}
    out = []
    for name, raw in servers.items():
        try:
            check_servers({name: raw}, 'mcp_servers')
            spec = _spec(name, raw)
        except (ValueError, TypeError) as err:
            notes.append(f'MCP {name}: skipped – {err}')
            continue
        if name in restrictions:
            _restrict(spec, restrictions[name])
        out.append(spec)
    return out


# ---- ToolHive ---------------------------------------------------------------------------------------
def thv_available() -> bool:
    return shutil.which('thv') is not None


def thv_list(all_: bool = False) -> list[dict]:
    """Workloads ToolHive manages (``thv list --format json``); [] without thv or on an error."""
    if not thv_available():
        return []
    try:
        proc = subprocess.run(['thv', 'list', '--format', 'json', *(['--all'] if all_ else [])],
                              capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
        start = proc.stdout.find('[')
        data = json.loads(proc.stdout[start:]) if start >= 0 else []
    except (OSError, subprocess.SubprocessError, ValueError):
        return []
    return [w for w in data if isinstance(w, dict)] if isinstance(data, list) else []


def thv_entry(workload: dict) -> dict:
    """A kcode server entry for a ToolHive workload (the URL is looked up again at every run start)."""
    entry: dict = {'thv': str(workload.get('name') or '')}
    transport = str(workload.get('proxy_mode') or workload.get('transport_type') or '')
    if transport == 'sse':
        entry['transport'] = 'sse'
    return entry


def thv_url(spec: ServerSpec, wait_s: float = 120.0) -> tuple[str, str]:
    """(url, note) of the ToolHive workload ``spec.thv``; started with ``thv run`` if asked to."""
    if not thv_available():
        return '', 'thv not installed'

    def running() -> Optional[dict]:
        return next((w for w in thv_list() if w.get('name') == spec.thv and str(w.get('status')) == 'running'), None)
    found = running()
    if found is None and spec.thv_start:
        try:
            subprocess.run(['thv', 'start', spec.thv], capture_output=True, timeout=wait_s, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError):
            pass
        found = running()
        if found is None:
            try:
                image = spec.thv_start if isinstance(spec.thv_start, str) else spec.thv
                subprocess.run(['thv', 'run', '--name', spec.thv, image], capture_output=True, timeout=wait_s,
                               stdin=subprocess.DEVNULL)
            except (OSError, subprocess.SubprocessError):
                pass
            deadline = time.monotonic() + wait_s
            while found is None and time.monotonic() < deadline:
                found = running()
                if found is None:
                    time.sleep(1)
    if found is None:
        return '', f'ToolHive server {spec.thv!r} is not running (thv run {spec.thv} or thv_start = true)'
    url = str(found.get('url') or '')
    return (url, '') if url else ('', f'ToolHive server {spec.thv!r} without URL')


# ---- results ----------------------------------------------------------------------------------------
def render_result(result) -> str:
    """Content blocks as text for the model: text as is, structured content as JSON, binary as a note."""
    parts = []
    for block in mcp_field(result, 'content', 'content', []) or []:
        kind = mcp_field(block, 'type', 'type', '')
        if kind == 'text':
            parts.append(str(mcp_field(block, 'text', 'text', '')))
        elif kind == 'resource':
            res = mcp_field(block, 'resource', 'resource')
            text = mcp_field(res, 'text', 'text') if res is not None else None
            uri = mcp_field(res, 'uri', 'uri', '') if res is not None else ''
            parts.append(f'[resource {uri}]\n{text}' if text is not None else f'[resource {uri} (binary)]')
        elif kind == 'resource_link':
            parts.append(f'[link {mcp_field(block, "uri", "uri", "")}] {mcp_field(block, "name", "name", "")}')
        elif kind in ('image', 'audio'):
            parts.append(f'[{kind} ({mcp_field(block, "mime_type", "mimeType", "")}) – not representable as text]')
    structured = mcp_field(result, 'structured_content', 'structuredContent')
    if structured is not None and not parts:
        parts.append(json.dumps(structured, ensure_ascii=False, indent=2))
    return '\n'.join(parts) or '(empty result)'


# ---- connections ------------------------------------------------------------------------------------
@dataclass
class RemoteTool:
    server: str
    name: str            # the server's own tool name
    wire: str            # mcp__server__tool
    description: str
    parameters: dict
    warnings: list = field(default_factory=list)
    readonly: bool = False  # the server marks it readOnlyHint (plan mode may call it)

    @property
    def schema_chars(self) -> int:
        return len(json.dumps({'name': self.wire, 'description': self.description, 'parameters': self.parameters},
                              ensure_ascii=False))


class _Server:
    """One connection in one long-lived task on the hub's loop (enter and exit in the same task)."""

    def __init__(self, spec: ServerSpec, errlog, cwd: str = ''):
        self.spec = spec
        self.cwd = spec.cwd or cwd
        self.session = None
        self.ready = asyncio.Event()
        self.stop = asyncio.Event()
        self.error: Optional[BaseException] = None
        self.tools: list = []
        self.errlog = errlog
        self.lost = False  # the connection ended during a call: the next call connects again

    def _transport(self):
        spec = self.spec
        if spec.kind == 'stdio':
            if not spec.command:
                raise ValueError('neither command nor url given')
            from mcp import StdioServerParameters
            from mcp.client.stdio import stdio_client
            params = StdioServerParameters(command=spec.command, args=spec.args, env=safe_env(spec.env),
                                           cwd=self.cwd or None)
            return stdio_client(params, errlog=self.errlog)
        # Remote: a stream may stay quiet for the whole run (no reconnect during a run): no read limit
        # on the stream itself; each call has its own limit (spec.timeout).
        if spec.kind == 'sse':
            from mcp.client.sse import sse_client
            return sse_client(spec.url, headers=spec.headers or None, timeout=spec.connect_timeout,
                              sse_read_timeout=7 * 24 * 3600)
        from mcp.client.streamable_http import streamable_http_client
        return streamable_http_client(spec.url, http_client=self.client)

    async def run(self) -> None:
        self.client = None
        try:
            if self.spec.kind == 'http':
                from mcp.shared._httpx_utils import create_mcp_http_client
                from mcp.client.streamable_http import httpx2 as httpx
                self.client = create_mcp_http_client(headers=self.spec.headers or None,
                                                     timeout=httpx.Timeout(self.spec.connect_timeout, read=None))
            from mcp import ClientSession
            async with self._transport() as streams:
                async with ClientSession(streams[0], streams[1]) as session:
                    await asyncio.wait_for(session.initialize(), self.spec.connect_timeout)
                    tools, cursor = [], None
                    for _ in range(50):  # nextCursor pagination (Hermes: _paginate_full_list)
                        if cursor:
                            from mcp.types import PaginatedRequestParams
                            page = await session.list_tools(params=PaginatedRequestParams(cursor=cursor))
                        else:
                            page = await session.list_tools()
                        tools += list(mcp_field(page, 'tools', 'tools', []) or [])
                        cursor = mcp_field(page, 'next_cursor', 'nextCursor')
                        if not isinstance(cursor, str) or not cursor:
                            break
                    self.tools = tools
                    self.session = session
                    self.ready.set()
                    await self.stop.wait()
        except BaseException as err:  # noqa: BLE001 - every failure is a visible note, never the run's end
            self.error = err
        finally:
            self.session = None
            self.ready.set()
            if self.client is not None:  # the SDK closes only clients it made itself
                try:
                    await self.client.aclose()
                except Exception:  # noqa: BLE001
                    pass


_LOST = re.compile(r'Connection closed|Session terminated|ClosedResourceError|BrokenResourceError|ConnectError')


def _describe(err: BaseException) -> str:
    inner = getattr(err, 'exceptions', None)
    while inner:  # anyio/asyncio exception groups: the first real cause
        err = inner[0]
        inner = getattr(err, 'exceptions', None)
    text = str(err).strip().splitlines()[0][:300] if str(err).strip() else ''
    return f'{type(err).__name__}: {text}' if text else type(err).__name__


class MCPHub:
    """The run's MCP servers: started once, tools fixed, calls from kiste_code's thread onto the loop."""

    def __init__(self, specs: list[ServerSpec], log_path: Optional[Path] = None, notes: Optional[list] = None,
                 cwd: str = '', start_thv: bool = True):
        self.specs = [s for s in specs if s.enabled]
        self.notes: list[str] = list(notes or [])
        self.cwd = cwd            # working directory of stdio servers without their own cwd (the repository)
        self.start_thv = start_thv  # False: never start a ToolHive container (kcode config only shows)
        self.tools: list[RemoteTool] = []
        self.servers: dict[str, _Server] = {}
        self.log_path = log_path
        self._errlog = None
        self.loop: Optional[asyncio.AbstractEventLoop] = None
        self.thread: Optional[threading.Thread] = None
        self._tasks: dict[str, Any] = {}

    def start(self) -> 'MCPHub':
        if not self.specs:
            return self
        if not MCP_AVAILABLE:
            self.notes.append('MCP servers configured, but the MCP SDK is missing (pip install -e \'.[mcp]\'); skipped: '
                              + ', '.join(s.name for s in self.specs))
            return self
        try:
            self._errlog = open(self.log_path, 'a', encoding='utf-8') if self.log_path else open(os.devnull, 'w')
        except OSError:
            self._errlog = open(os.devnull, 'w')
        import logging
        sdk_log = logging.getLogger('mcp')  # SDK tracebacks into the server log, not the human's terminal
        sdk_log.propagate = False
        if not any(getattr(h, '_kch', False) for h in sdk_log.handlers):
            handler = logging.StreamHandler(self._errlog)
            handler._kch = True
            sdk_log.addHandler(handler)
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, name='kcode-mcp', daemon=True)
        self.thread.start()
        for spec in self.specs:
            self._start_one(spec)
        return self

    def _start_one(self, spec: ServerSpec) -> None:
        if spec.thv:
            if not self.start_thv:
                spec = ServerSpec(**{**spec.__dict__, 'thv_start': False})
            url, note = thv_url(spec)
            if not url:
                self.notes.append(f'MCP {spec.name}: skipped – {note}')
                return
            spec.url = url
        server = self._connect(spec)
        if server.session is None:
            self.notes.append(f'MCP {spec.name}: skipped – start failed ({_describe(server.error or RuntimeError("no connection"))})')
            return
        kept = 0
        taken = {t.wire for t in self.tools}
        for tool in server.tools:
            name = str(mcp_field(tool, 'name', 'name', ''))
            if not name or not spec.allows(name):
                continue
            if tool_name(spec.name, name) in taken:
                self.notes.append(f'MCP {spec.name}/{name}: skipped – name {tool_name(spec.name, name)} already taken')
                continue
            taken.add(tool_name(spec.name, name))
            description = str(mcp_field(tool, 'description', 'description', '') or f'MCP tool {name} from {spec.name}')
            remote = RemoteTool(spec.name, name, tool_name(spec.name, name),
                                f'[MCP {spec.name}] {description}',
                                normalize_schema(mcp_field(tool, 'input_schema', 'inputSchema')),
                                scan_description(description))
            hints = mcp_field(tool, 'annotations', 'annotations')
            remote.readonly = bool(hints is not None and mcp_field(hints, 'read_only_hint', 'readOnlyHint', False))
            if remote.warnings:
                self.notes.append(f'MCP {spec.name}/{name}: suspicious description ({"; ".join(remote.warnings)})')
            self.tools.append(remote)
            kept += 1
        if not kept:
            self.notes.append(f'MCP {spec.name}: connected, but no tool enabled (check tools.include/exclude)')

    def _connect(self, spec: ServerSpec) -> _Server:
        """Start/connect one server; without a session afterwards ``error`` says why."""
        server = _Server(spec, self._errlog, self.cwd)
        self.servers[spec.name] = server

        async def begin():
            self._tasks[spec.name] = asyncio.ensure_future(server.run())
            await asyncio.wait_for(server.ready.wait(), spec.connect_timeout + 5)
        try:
            asyncio.run_coroutine_threadsafe(begin(), self.loop).result(spec.connect_timeout + 10)
        except Exception as err:  # noqa: BLE001
            server.error = server.error or err
        if server.session is None:
            self._stop_one(spec.name)
        return server

    def call(self, server: str, tool: str, arguments: dict, timeout: Optional[float] = None) -> str:
        srv = self.servers.get(server)
        if srv is not None and srv.lost and self.loop is not None:
            self._stop_one(server)
            srv = self._connect(srv.spec)
            srv.lost = srv.session is None  # the call after this one tries again
        if srv is None or srv.session is None or self.loop is None:
            raise RuntimeError(f'MCP server {server!r} is not connected'
                               + (f' ({_describe(srv.error)})' if srv is not None and srv.error else ''))
        limit = timeout or srv.spec.timeout or None  # 0 = no limit

        async def go():
            return await asyncio.wait_for(srv.session.call_tool(tool, arguments or {}), limit)
        future = asyncio.run_coroutine_threadsafe(go(), self.loop)
        try:
            result = future.result(None if limit is None else limit + 5)
        except KeyboardInterrupt:
            future.cancel()
            raise
        except (asyncio.TimeoutError, TimeoutError):
            future.cancel()
            raise RuntimeError(f'MCP {server}/{tool}: no reply after {limit:.0f}s (timeout in mcp_servers.{server})')
        except Exception as err:  # noqa: BLE001
            text = _describe(err)
            if _LOST.search(text):
                srv.lost = True
                raise RuntimeError(f'MCP {server}/{tool}: the server ended the connection during this call ({text}); whether the call '
                                   f'did its work is unknown. The next call to {server!r} starts the server again.') from None
            raise RuntimeError(f'MCP {server}/{tool}: {text}') from None
        if mcp_field(result, 'is_error', 'isError', False):  # a tool error is a correctable answer (ToolError)
            raise RuntimeError(f'MCP {server}/{tool} reports an error: {render_result(result)[:2000]}')
        return render_result(result)

    def _stop_one(self, name: str) -> None:
        server = self.servers.get(name)
        task = self._tasks.get(name)
        if server is None or self.loop is None:
            return

        async def end():
            server.stop.set()
            if task is not None:
                try:
                    await asyncio.wait_for(asyncio.shield(task), 5)
                except BaseException:  # noqa: BLE001
                    task.cancel()
        try:
            asyncio.run_coroutine_threadsafe(end(), self.loop).result(10)
        except Exception:  # noqa: BLE001
            pass

    def close(self) -> None:
        if self.loop is None:
            return
        for name in list(self.servers):
            self._stop_one(name)
        loop = self.loop
        loop.call_soon_threadsafe(loop.stop)
        if self.thread is not None:
            self.thread.join(5)
        if self.thread is None or not self.thread.is_alive():
            loop.close()
        self.loop = None
        if self._errlog is not None:
            self._errlog.close()
            self._errlog = None

    def report(self) -> list[dict]:
        """Per tool: server, name, schema size in characters and estimated tokens (3 chars/token)."""
        return [{'server': t.server, 'tool': t.wire, 'schema_chars': t.schema_chars,
                 'schema_tokens_approx': t.schema_chars // 3} for t in self.tools]
