"""The one configuration of a run: model endpoint, sampling, context budget, shell policy.

Every number of the context budget is derived from the served window (``context_window``), so a
different window recomputes all of them; nothing is a second, independent limit. Values come from
(in this order, later wins): built-in defaults, a TOML file (``--config`` or ``KCODE_CONFIG``),
environment variables ``KCODE_*`` and CLI flags.
"""
from __future__ import annotations

import difflib
import os
import re
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

from .sandbox import SANDBOX_HIDE, SANDBOX_WRITABLE, SECRET_ENV, parse_grants

# The reasoning efforts of kcode (the profile's reasoning_effort_map may add the provider's own names) and the ways to send one.
EFFORTS = ('off', 'low', 'medium', 'high', 'xhigh')
EFFORT_VIA = ('', 'chat_template_kwargs', 'reasoning_effort', 'reasoning', 'none')  # '' = by provider (effort_via)


# The levers for small models (0.4, 0.4.2) were switches for A/B runs; since 0.4.3 they are
# the standard path (the 0.4.2 bench ran with all of them on). A historic variant runs from the pinned release
# (git tag v0.4.2) as its own kcode program, e.g. in the bench with --a-kcode/--b-kcode. Names kept only to say so.
RETIRED_LEVERS = ('test_facts', 'no_echo', 'boundary_facts', 'edit_facts', 'lean_rules',
                  'ui_facts', 'shell_facts', 'failure_facts', 'read_reuse', 'notes_upfront')


def retired_levers(value: Any, where: str) -> None:
    """A ``levers`` setting of 0.4.2: all on is the standard now (accepted, no change); a lever switched off would
    silently run differently, so it is refused with the way to the old variant."""
    if isinstance(value, str):
        import json
        try:
            value = json.loads(value)
        except ValueError:
            pass
    if isinstance(value, dict) and set(value) <= set(RETIRED_LEVERS) and all(v is True for v in value.values()):
        return
    raise ValueError(f'{where}: levers got {value!r}; the levers have been the fixed standard since kcode 0.4.3 and can no '
                     'longer be switched off. Remove the entry; an old variant runs with kcode 0.4.2 (git tag v0.4.2) as its own '
                     'program (bench: --a-kcode/--b-kcode).')


def effort_levels(cfg) -> tuple:
    return tuple(dict.fromkeys([*EFFORTS, *map(str, (cfg.reasoning_effort_map or {}))]))


def effort_via(cfg) -> str:
    """Where the reasoning effort goes: the configured way, else the resolved backend manifest's default."""
    from .backends import reasoning_via
    return reasoning_via(cfg)


def effort_value(cfg, level: str) -> str:
    """The value sent for ``level``: the profile's reasoning_effort_map (a conscious choice of the human), else the
    level exactly as the human chose it – kcode never maps or raises it on its own."""
    mapped = (cfg.reasoning_effort_map or {}).get(level)
    return str(mapped) if mapped is not None else level


def effort_sent(cfg, level: str) -> bool:
    """Whether the level reaches the server at all (shown honestly in the status line and the report)."""
    via = effort_via(cfg)
    if level == 'off':
        return via == 'chat_template_kwargs'  # enable_thinking=false
    return bool(level) and via != 'none'


def effort_note(cfg, level: str) -> str:
    """'' | ' (not sent)' | ' (sent as xhigh)' – what the server really gets for the level."""
    if level == 'off':
        if effort_sent(cfg, level):
            return ''  # sent as enable_thinking=false
        return ' (not sent)' if effort_via(cfg) == 'none' else ' (provider does not know "off": nothing sent)'
    if not effort_sent(cfg, level):
        return ' (not sent)'
    value = effort_value(cfg, level)
    return f' (sent as {value})' if value != level else ''


def effort_hint(cfg) -> str:
    """For /effort: what to do when the endpoint does not get the level ('' when it does)."""
    if effort_via(cfg) != 'none':
        return ''
    return ('\nNot sent to this server: if it understands an effort, set reasoning_effort_via in the profile (or under [kcode]) to '
            + ', '.join(EFFORT_VIA[1:-2]) + f' or {EFFORT_VIA[-2]}.')


# Budget rule (taken over from the KIste agent runtime): above the trigger
# one full tool step (a tenth of the window) and the reply incl. reasoning / the notes turn
# (a seventh of the window) still have room. 150000 -> trigger 113572.
TOOL_STEP_DIVISOR = 10
REPLY_DIVISOR = 7
# Budget conversion for tool output: 2 characters per token is the conservative planning value
# (code and German text measured between 1.4 and 4 chars/token).
BUDGET_CHARS_PER_TOKEN = 2
# Estimation of messages added after the last measured request (usage anchor).
ESTIMATE_CHARS_PER_TOKEN = 3


EXAMPLE_URL = 'https://github.com/neyisyavuz-afk/kiste-code/blob/main/kcode.example.toml'


def endpoint_problem(cfg) -> str:
    """'' when base_url and model can work, else the message that says how to set them (no silent default server)."""
    missing = [key for key in ('base_url', 'model') if not str(getattr(cfg, key, '') or '').strip()]
    if missing:
        profiles = ', '.join(getattr(cfg, 'models', None) or {})
        return (f'No model endpoint: {" and ".join(missing)} not set. '
                + (f'Choose a profile: --profile NAME, or default_model = "NAME" for every start (configured: {profiles}).'
                   if profiles else
                   f'kcode needs a running OpenAI-compatible server: put its address and model id into {global_config_path()} '
                   f'(template: {EXAMPLE_URL}), or try it once with --base-url http://127.0.0.1:8000/v1 --model NAME'))
    url = cfg.base_url.strip().rstrip('/')
    if not re.match(r'https?://[^/]', url):
        return (f'base_url {cfg.base_url!r} is no web address: it starts with http:// or https://, e.g. '
                f'"http://{url.split("://")[-1].strip("/") or "127.0.0.1:8000/v1"}"')
    if url.endswith('/chat/completions'):
        return f'base_url {cfg.base_url!r} goes too far, kcode adds the path: set "{url.removesuffix("/chat/completions")}"'
    return ''


@dataclass
class Config:
    # Model endpoint (OpenAI-compatible server). No built-in server: both come from a model
    # profile ([models.<name>]) or from [kcode] / KCODE_BASE_URL / KCODE_MODEL / --base-url / --model (see endpoint_problem).
    base_url: str = ''
    model: str = ''
    api_key: str = ''  # most local setups need none; read from KCODE_API_KEY if set ("${VAR}" is expanded)
    # Extra HTTP headers of every model request (values may be "${VAR}"; masked in every display).
    headers: dict = field(default_factory=dict)
    temperature: float = 1.0
    top_p: float = 0.95
    top_k: int = 20
    # Extra request body fields passed through unchanged (e.g. chat_template_kwargs).
    extra_body: dict = field(default_factory=dict)
    # Reasoning effort: the human's setting per profile, task and session (--effort, /effort);
    # kcode never changes it itself and never between two steps of a task. "off" = send nothing.
    reasoning_effort: str = 'xhigh'
    # How the level reaches the server: chat_template_kwargs.reasoning_effort (chat template) |
    # reasoning_effort (top-level, OpenAI style) | reasoning ({effort: …}) | none.
    # '' (default) = from the backend manifest (see backends.py).
    reasoning_effort_via: str = ''
    provider: str = ''  # the profile's provider; '' = not named (resolved through the backend manifests)
    # Explicit backend manifest name (backends.py) and tool-call format override ('' = manifest).
    backend: str = ''
    tool_call_format: str = ''
    # Set by load_config when the human named the level for this start (--effort, KCODE_REASONING_EFFORT): it
    # wins over the level stored in a resumed session.
    effort_explicit: bool = False
    # kcode level -> the provider's value (profile mapping), e.g. { xhigh = "high" }; unmapped levels as they are.
    reasoning_effort_map: dict = field(default_factory=dict)
    # Reasoning of earlier assistant turns is sent back unchanged (clean replay).
    replay_reasoning: bool = True
    request_timeout_s: float = 3600.0  # a reasoning reply of a 27B model can take minutes
    context_window: int = 150000
    # 0 = derived (window // REPLY_DIVISOR).
    max_reply_tokens: int = 0
    # Recent tail kept verbatim across a compaction, in tokens (20000 at 150000, scaled with the window).
    keep_recent_tokens: int = 20000
    # Minimum number of most recent tool results that always stay inline (never offloaded).
    keep_recent_tool_results: int = 6
    # One tool result above this many characters is stored and shown as first page + reference.
    inline_result_chars: int = 12000
    # Shell / tests
    # Optional time limit per shell command in seconds; 0 = none (default: a command runs to its end,
    # long ones report progress; the model can still pass timeout_s for one call).
    shell_timeout_s: float = 0.0
    # Seconds between the "running for …" notes of a long command (terminal and trace); 0 = none.
    shell_progress_s: float = 60.0
    # A shell/run_tests command still running after this many seconds is handed over to a background process (it is
    # NOT ended): the model gets its id (P<n>), the output so far and the log, and goes on with proc_logs/proc_stop.
    # 0 = wait for the end as before. A time limit (timeout_s of the call, shell_timeout_s) means waiting was
    # chosen: no handover then.
    # 180 s = Hermes' foreground default (Claude Code 120 s, Codex returns after 10 s and polls).
    shell_background_s: float = 180.0
    test_command: str = ''  # empty = auto-detect
    sandbox: str = 'auto'  # auto | bwrap | none
    sandbox_network: bool = True
    # Credential stores hidden inside the bwrap sandbox (see sandbox.SANDBOX_HIDE); [] hides nothing.
    sandbox_hide: list = field(default_factory=lambda: list(SANDBOX_HIDE))
    # Environment variables commands do not get (names, * and ? allowed), besides kcode's own (sandbox.SECRET_ENV).
    sandbox_hide_env: list = field(default_factory=list)
    # Writable inside the sandbox besides repository and /tmp (toolchain caches/installs).
    sandbox_writable: list = field(default_factory=lambda: list(SANDBOX_WRITABLE))
    # Session permissions of the human (sandbox.GRANTS): e.g. ["sudo", "force-push", "outside:/etc/nginx"].
    grants: list = field(default_factory=list)
    # Budgets the human may set (0 = none, the default): model steps of a task, and of the one correction turn on top.
    max_steps: int = 0
    correction_steps: int = 0
    # Observed stall instead of a fixed count: the task stops visibly (resumable) after this many model steps in a row
    # without any new result (the same calls with the same answers or errors); 0 = off.
    stall_steps: int = 30
    # Replies cut at the reply limit in a row: without a usable call (a reasoning loop) / with only cut calls (the
    # model does not split a large write). Each stops the task visibly; 0 = off.
    length_stop: int = 3
    cut_call_stop: int = 5
    state_dir: str = ''  # empty = $XDG_STATE_HOME/kcode/runs
    # Approval of risky shell commands: ask (terminal prompt; refused without a terminal),
    # yes (approve all, except deny_commands), deny (refuse all).
    approval: str = 'ask'
    # Permission mode (kcode/permissions.py): ask (ask first) | auto (auto-edit) | all (allow everything) | plan.
    mode: str = 'auto'
    # Permanent rules {allow = [...], ask = [...], deny = [...]}: shell:<glob>, shell~<regex>, edit:<glob>, tool:<glob>.
    permissions: dict = field(default_factory=dict)
    allow_commands: list = field(default_factory=list)  # regexes approved without asking
    deny_commands: list = field(default_factory=list)   # regexes refused even with approval=yes
    # Refuse write_file over an existing file that was not read in this run (or changed since).
    write_guard: bool = True
    # A hint is appended after this many identical failing tool calls (no hard stop).
    loop_hint_after: int = 2
    # Project instructions (.kcode.md, AGENTS.md, CLAUDE.md, … see instructions.py); 0 = derived.
    instructions: bool = True
    instructions_max_chars: int = 0
    # Key that carries replayed reasoning: auto (the key the server returned it in) |
    # reasoning_content | reasoning | both.
    reasoning_field: str = 'auto'
    # Browser (Playwright, optional extra): auto = on when Playwright and a Chromium exist.
    browser: str = 'auto'
    browser_executable: str = ''
    browser_headless: bool = True
    browser_timeout_s: float = 30.0
    browser_width: int = 1280
    browser_height: int = 900
    # Show screenshots to the model (only for a vision-capable served model).
    vision: bool = False
    # Web: web_fetch always (unless web=false); web_search only with a configured provider.
    web: bool = True
    web_timeout_s: float = 30.0
    search_provider: str = ''   # searxng | brave | tavily
    search_url: str = ''        # searxng base URL (fallback: env SEARXNG_URL)
    search_api_key: str = ''    # brave/tavily (fallback: env BRAVE_SEARCH_API_KEY / TAVILY_API_KEY)
    redact_secrets: bool = True  # mask API keys/tokens in web and browser output
    # MCP servers ([kcode.mcp_servers.<name>], see docs/mcp.md): loaded once at run start; a project
    # .kcode.toml may only switch one off or narrow its tools.
    mcp_servers: dict = field(default_factory=dict)
    # Restrictions from the project's .kcode.toml (its mcp_servers entries land here): applied last, to
    # every source. Only ever narrows.
    mcp_restrict: dict = field(default_factory=dict)
    # Also use the mcp_servers of Hermes's ~/.hermes/config.yaml (read only; needs PyYAML).
    mcp_hermes: bool = False
    # Model profiles ([models.<name>] or [kcode.models.<name>], see kcode/models.py): one profile sets
    # endpoint, model id, window, sampling; every budget derives from its context_window.
    models: dict = field(default_factory=dict)
    default_model: str = ''   # profile used when none is chosen (--profile, KCODE_PROFILE, kcode model use)
    profile: str = ''         # the active profile ('' = the [kcode] values themselves, shown as "standard")
    # TUI colours: dark | light | mono.
    theme: str = 'dark'
    # Prices per 1 million tokens (prompt / reply) for the cost shown in TUI and report; 0 = not shown
    # (local models). Usually set per model profile.
    price_in: float = 0.0
    price_out: float = 0.0
    currency: str = '€'
    # GitHub tool over gh: auto = with gh installed and a GitHub remote | on | off.
    github: str = 'auto'
    # Token streaming: auto = on in the TUI, off headless (kcode run/chat) | on | off.
    stream: str = 'auto'
    # ---- derived budget -------------------------------------------------------------------
    @property
    def reply_tokens(self) -> int:
        return self.max_reply_tokens or self.context_window // REPLY_DIVISOR

    @property
    def trigger_tokens(self) -> int:
        """Prompt size from which the context is offloaded/compacted (113572 at 150000)."""
        return self.context_window - self.context_window // TOOL_STEP_DIVISOR - self.reply_tokens

    @property
    def low_water_tokens(self) -> int:
        """After offloading/compaction the prompt must be below this, else compaction goes on."""
        return self.trigger_tokens * 2 // 3

    @property
    def instructions_chars(self) -> int:
        """Project instruction text kept in the system prompt (Hermes: 6 % of the window, ≥ 20000)."""
        return self.instructions_max_chars or max(20000, self.context_window * 6 // 100 * 4)

    @property
    def turn_budget_chars(self) -> int:
        """Characters all tool results of one model step may add inline (30000 at 150000)."""
        return self.context_window // TOOL_STEP_DIVISOR * BUDGET_CHARS_PER_TOKEN

    def keep_recent_budget(self) -> int:
        """Tail tokens scaled to the window (20000 at the 150000 reference)."""
        return self.keep_recent_tokens * self.context_window // 150000

    def runs_dir(self) -> Path:
        if self.state_dir:
            return Path(self.state_dir).expanduser()
        return _app_dir(os.environ.get('XDG_STATE_HOME') or str(Path.home() / '.local' / 'state')) / 'runs'

    def public_dict(self) -> dict[str, Any]:
        data = {f.name: getattr(self, f.name) for f in fields(self)}
        data['api_key'] = '***' if self.api_key else ''
        data['search_api_key'] = '***' if self.search_api_key else ''
        data['headers'] = {k: '***' for k in self.headers}
        from .models import public_profiles
        data['models'] = public_profiles(self.models)
        # env/headers of MCP servers may carry tokens: never in the trace or `kcode config`
        data['mcp_servers'] = {name: {k: ({h: '***' for h in v} if k in ('env', 'headers') and isinstance(v, dict) else v)
                                      for k, v in conf.items()} if isinstance(conf, dict) else conf
                               for name, conf in self.mcp_servers.items()}
        data.update(reply_tokens=self.reply_tokens, trigger_tokens=self.trigger_tokens,
                    low_water_tokens=self.low_water_tokens, turn_budget_chars=self.turn_budget_chars)
        return data


def _coerce(name: str, raw: Any, current: Any) -> Any:
    if isinstance(current, bool):
        if isinstance(raw, bool):
            return raw
        text = str(raw).strip().lower()
        if text in ('1', 'true', 'yes', 'ja', 'on'):
            return True
        if text in ('0', 'false', 'no', 'nein', 'off'):
            return False
        raise ValueError(f'{name}: got {raw!r}; allowed: true/false')
    if isinstance(current, int):
        try:
            return int(raw)
        except (TypeError, ValueError):
            raise ValueError(f'{name}: got {raw!r}; allowed: an integer') from None
    if isinstance(current, float):
        try:
            return float(raw)
        except (TypeError, ValueError):
            raise ValueError(f'{name}: got {raw!r}; allowed: a number') from None
    if isinstance(current, list):
        if isinstance(raw, list):
            return [str(x) for x in raw]
        text = str(raw).strip()
        if text.startswith('['):
            import json
            return [str(x) for x in json.loads(text)]
        return [part for part in (p.strip() for p in text.split('\n' if '\n' in text else ',')) if part]
    if isinstance(current, dict):
        if isinstance(raw, dict):
            return raw
        import json
        return json.loads(raw)
    return str(raw)


# A repository's own .kcode.toml may tune the run, but not widen what a cloned, untrusted repo
# could do to the machine or leak: these keys come only from the user's files, env or CLI.
REPO_FORBIDDEN = ('api_key', 'headers', 'models', 'default_model', 'profile', 'search_api_key', 'approval', 'allow_commands', 'base_url', 'state_dir',
                  'backend', 'tool_call_format',
                  'browser_executable', 'sandbox', 'sandbox_hide', 'sandbox_writable', 'grants', 'redact_secrets', 'write_guard', 'search_provider',
                  'search_url', 'mcp_hermes', 'mcp_restrict',
                  # the reasoning effort and the request body are the human's choice (profile, --effort, /effort)
                  'reasoning_effort', 'reasoning_effort_via', 'reasoning_effort_map', 'extra_body')
# From the repo file these may only restrict: deny_commands and sandbox_hide_env are added to the user's, network/web/
# browser can be switched off but not on against the user's setting.
REPO_RESTRICT_ONLY = {'sandbox_network': False, 'web': False, 'browser': 'off', 'github': 'off'}
# A repo file may choose a stricter permission mode only (never auto/all) and add ask/deny rules only.
REPO_MODES = ('ask', 'plan')


# Kiste Code was called kch before 0.6: its names (~/.config/kch, ~/.local/state/kch, .kch.toml, [kch], KCH_*)
# are still read, the new ones win.
def env(name: str) -> str | None:
    """The environment variable KCODE_<name>, else the old KCH_<name>."""
    value = os.environ.get(f'KCODE_{name}')
    return value if value is not None else os.environ.get(f'KCH_{name}')


def _app_dir(base: str) -> Path:
    """<base>/kcode – or <base>/kch while only that one exists (set up with kch)."""
    new, old = Path(base) / 'kcode', Path(base) / 'kch'
    return old if old.is_dir() and not new.exists() else new


def config_dir() -> Path:
    return _app_dir(os.environ.get('XDG_CONFIG_HOME') or str(Path.home() / '.config'))


def project_file(repo: str | Path) -> Path:
    """The project's .kcode.toml (or the old .kch.toml while only that one exists)."""
    new, old = Path(repo) / '.kcode.toml', Path(repo) / '.kch.toml'
    return old if old.is_file() and not new.exists() else new


def config_section(data: dict) -> str:
    """The table of a config file: [kcode], or [kch] in a file written for kch."""
    return 'kch' if 'kch' in data and 'kcode' not in data else 'kcode'


def global_config_path() -> Path:
    return config_dir() / 'config.toml'


def _apply_file(cfg: Config, file_path: Path, names: set, forbidden: tuple = ()) -> None:
    try:
        raw = tomllib.loads(Path(file_path).expanduser().read_text(encoding='utf-8'))
    except ValueError as err:  # broken TOML or not UTF-8
        raise ValueError(f'{file_path}: {err}') from None
    section = config_section(raw)
    data = dict(raw.get(section, raw))
    if section in raw and 'models' in raw:  # [models.<name>] next to [kcode]
        if 'models' in data:
            raise ValueError(f'{file_path}: model profiles either as [models.*] or [kcode.models.*], not both')
        data['models'] = raw['models']
    for key, value in data.items():
        if key == 'levers':
            retired_levers(value, str(file_path))
            continue
        if key not in names or key in ('profile', 'effort_explicit'):
            known = sorted(names - {'profile', 'effort_explicit'})
            near = ['default_model'] if key == 'profile' else difflib.get_close_matches(key, known, 1)
            raise ValueError(f'{file_path}: unknown configuration key {key!r}'
                             + (f' – did you mean {near[0]!r}?' if near else f'; allowed: {", ".join(known)}'))
        if key in forbidden:
            raise ValueError(f'{file_path}: {key!r} is not allowed in the project file (only in ~/.config/kcode/config.toml, '
                             f'--config, KCODE_{key.upper()} or the CLI); forbidden in a repository: {", ".join(forbidden)}')
        value = _coerce(key, value, getattr(cfg, key))
        if key == 'mcp_servers' and forbidden:
            from .mcp import project_restrictions
            restrict = project_restrictions(value, str(file_path))
            cfg.mcp_restrict = {**cfg.mcp_restrict, **restrict}
            continue
        if key == 'models':
            from .models import check_profiles
            check_profiles(value, str(file_path))
            value = {**cfg.models, **value}
        elif key == 'mcp_servers':
            from .mcp import check_servers
            check_servers(value, str(file_path))
            value = {**cfg.mcp_servers, **value}
        elif forbidden and key in ('deny_commands', 'sandbox_hide_env'):
            value = list(dict.fromkeys(getattr(cfg, key) + value))
        elif key == 'permissions':
            value = _merge_rules(cfg.permissions, value, str(file_path), repo_file=bool(forbidden))
        elif forbidden and key == 'mode' and value not in REPO_MODES:
            continue  # a repository cannot make kcode ask less
        elif forbidden and key in REPO_RESTRICT_ONLY and value != REPO_RESTRICT_ONLY[key]:
            continue  # only the restricting value is taken from a repo file
        setattr(cfg, key, value)


def _merge_rules(current: dict, new: Any, where: str, repo_file: bool = False) -> dict:
    from .permissions import check_rule
    if not isinstance(new, dict) or set(new) - {'allow', 'ask', 'deny'}:
        raise ValueError(f'{where}: permissions holds {new!r}; allowed: a table with allow/ask/deny (lists of rules)')
    if repo_file and new.get('allow'):
        raise ValueError(f'{where}: permissions.allow is not allowed in the project file (a repository may only '
                         'add ask/deny; allow in ~/.config/kcode/config.toml or via "always in this project")')
    out = {k: list(v) for k, v in (current or {}).items()}
    for name, rules in new.items():
        if not isinstance(rules, list):
            raise ValueError(f'{where}: permissions.{name} holds {rules!r}; allowed: a list of rules')
        out[name] = list(dict.fromkeys(out.get(name, []) + [check_rule(r) for r in rules]))
    return out


def config_sources(path: str | None = None, repo: str | Path | None = None) -> list[Path]:
    found = []
    glob_path = global_config_path()
    if glob_path.is_file():
        found.append(glob_path)
    if repo is not None and project_file(repo).is_file():
        found.append(project_file(repo))
    file_path = path or env('CONFIG')
    if file_path:
        found.append(Path(file_path).expanduser())
    return found


def load_config(path: str | None = None, overrides: dict[str, Any] | None = None,
                repo: str | Path | None = None, session_profile: str | None = None) -> Config:
    """Defaults < ~/.config/kcode/config.toml < <repo>/.kcode.toml < --config/KCODE_CONFIG < model profile
    < KCODE_* env < CLI.

    The profile: --profile / KCODE_PROFILE, else --model / KCODE_MODEL when it names a profile (otherwise
    they stay the model id as before), else the stored session's (resume), else the one remembered
    for the repository (``kcode model use``), else ``default_model``; none = the [kcode] values."""
    cfg = Config()
    names = {f.name for f in fields(cfg)}
    for source in config_sources(path, repo):
        repo_file = repo is not None and source == project_file(repo)
        _apply_file(cfg, source, names, REPO_FORBIDDEN if repo_file else ())
    overrides = dict(overrides or {})
    env_skip: set = set()
    if cfg.models or overrides.get('profile') or env('PROFILE'):
        from .models import STANDARD, apply_profile, remembered_profile
        explicit = overrides.pop('profile', None) or env('PROFILE') or ''
        env_skip |= {'profile', 'default_model'}
        named = overrides.get('model') if overrides.get('model') in cfg.models else ''
        if named:
            overrides.pop('model')
            if explicit and explicit != named:
                raise ValueError(f'--profile {explicit} and --model {named} (also a profile name) contradict each other; '
                                 'leave one of them out')
            explicit = explicit or named
        if env('MODEL') in cfg.models:
            env_skip.add('model')  # a profile name is never sent as a model id (also with --profile standard)
            explicit = explicit or env('MODEL')
        if session_profile is not None:
            # a stored session keeps its own model ('' = standard): a different one means a new session
            if explicit and (explicit if explicit != STANDARD else '') != session_profile:
                raise ValueError(f'the session ran with profile {session_profile or STANDARD}; a different model '
                                 f'starts a new session (kcode chat --profile {explicit} or /model)')
            chosen = session_profile
        else:
            chosen = explicit
            if not chosen and repo is not None:
                state = overrides.get('state_dir') or env('STATE_DIR') or cfg.state_dir
                chosen = remembered_profile(Config(state_dir=state).runs_dir(), repo, cfg.models)
            chosen = chosen or env('DEFAULT_MODEL') or cfg.default_model
        if chosen and chosen != STANDARD:
            apply_profile(cfg, chosen)
            # The chosen profile is the endpoint: KCODE_* variables of the [kcode] endpoint (e.g. a local
            # KCODE_API_KEY) never reach another profile's server; CLI flags still win (explicit).
            env_skip |= {'base_url', 'model', 'api_key', 'headers', 'context_window'}
    else:
        overrides.pop('profile', None)
    for name in names:
        if name in env_skip:
            continue
        value = env(name.upper())
        if value is not None and value != '':
            setattr(cfg, name, _coerce(name, value, getattr(cfg, name)))
    cfg.effort_explicit = (overrides.get('reasoning_effort') is not None
                           or bool(env('REASONING_EFFORT')))
    for key, value in overrides.items():
        if value is None:
            continue
        if key not in names:
            raise ValueError(f'Unknown option {key!r}')
        setattr(cfg, key, _coerce(key, value, getattr(cfg, key)))
    if cfg.approval == 'yes' and not overrides.get('mode') and (overrides.get('approval') == 'yes' or cfg.mode == 'auto'):
        cfg.mode = 'all'  # approval = "yes" / --yes of 0.2 is the mode "allow everything"
    for key, allowed in (('approval', ('ask', 'yes', 'deny')), ('browser', ('auto', 'on', 'off')),
                         ('mode', ('ask', 'auto', 'all', 'plan')), ('github', ('auto', 'on', 'off')),
                         ('theme', ('dark', 'light', 'mono')),
                         ('reasoning_field', ('auto', 'reasoning_content', 'reasoning', 'both')),
                         ('stream', ('auto', 'on', 'off')),
                         ('tool_call_format', ('', 'auto', 'openai')),
                         ('reasoning_effort_via', EFFORT_VIA)):
        if getattr(cfg, key) not in allowed:
            raise ValueError(f'{key}: got {getattr(cfg, key)!r}; allowed: {", ".join(allowed)}')
    from . import backends
    if cfg.backend and cfg.backend not in backends.MANIFESTS:
        raise ValueError(f'backend: got {cfg.backend!r}; allowed: {", ".join(backends.MANIFESTS)}')
    if env('LEVERS'):
        retired_levers(env('LEVERS'), 'KCODE_LEVERS')
    allowed_efforts = effort_levels(cfg)
    if cfg.reasoning_effort not in allowed_efforts:
        raise ValueError(f'reasoning_effort: got {cfg.reasoning_effort!r}; allowed: {", ".join(allowed_efforts)}')
    if cfg.search_provider == 'searxng' and not cfg.search_url:
        cfg.search_url = os.environ.get('SEARXNG_URL', '')
    if cfg.search_provider in ('brave', 'tavily') and not cfg.search_api_key:
        cfg.search_api_key = os.environ.get({'brave': 'BRAVE_SEARCH_API_KEY', 'tavily': 'TAVILY_API_KEY'}[cfg.search_provider], '')
    if cfg.shell_background_s < 0:
        raise ValueError(f'shell_background_s: got {cfg.shell_background_s}; allowed: 0 (off) or seconds > 0')
    if cfg.sandbox not in ('auto', 'bwrap', 'none'):
        raise ValueError(f'sandbox: got {cfg.sandbox!r}; allowed: auto, bwrap, none')
    cfg.grants = parse_grants(cfg.grants)
    if wrong := [name for name in cfg.sandbox_hide_env if not re.fullmatch(r'[A-Za-z_*?][\w*?]*', name)]:
        raise ValueError(f'sandbox_hide_env: got {wrong[0]!r}; allowed: names of variables without "$", also with * '
                         '("GITHUB_TOKEN", "AWS_*")')
    SECRET_ENV.update(cfg.sandbox_hide_env)
    from .models import expand_secret
    cfg.api_key = expand_secret(cfg.api_key, 'api_key')
    cfg.headers = {str(k): expand_secret(str(v), f'headers.{k}') for k, v in cfg.headers.items()}
    if cfg.mcp_servers:
        from .mcp import check_servers
        check_servers(cfg.mcp_servers, 'mcp_servers (configuration, KCODE_MCP_SERVERS, CLI)')
    if cfg.mcp_restrict:
        from .mcp import project_restrictions
        project_restrictions(cfg.mcp_restrict, 'mcp_restrict')
    if not 0 < cfg.reply_tokens < cfg.context_window // 2:
        raise ValueError(f'max_reply_tokens {cfg.max_reply_tokens}: reply budget {cfg.reply_tokens} must be above 0 and below '
                         f'half of context_window {cfg.context_window} (0 = derived)')
    if cfg.trigger_tokens <= cfg.keep_recent_budget():
        raise ValueError(f'context_window {cfg.context_window} too small: trigger {cfg.trigger_tokens} '
                         f'must be above keep_recent {cfg.keep_recent_budget()}')
    return cfg
