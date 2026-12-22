"""Command line: ``kcode`` (TUI on a terminal), ``kcode run``, ``chat``, ``resume``, ``undo``, ``config``,
``mcp`` and ``model``."""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Optional

from . import __version__, prompt
from .agent import Agent, RunResult
from .browser import browser_available
from .checkpoints import Checkpoints
from .config import config_section, config_sources, endpoint_problem, global_config_path, load_config
from .instructions import project_instructions
from .mcp import NAME, MCPHub, check_servers, specs_from_config, thv_available, thv_entry, thv_list
from .model import OpenAIChatModel
from .sandbox import approver_for, confirm_for
from .tools import build_registry, changed_files, git
from .web import search_available

CHAT_HELP = """Commands:
  <text>        follow-up task in the same session (a line ending in \\ continues on the next line)
  @file         task from a file (@path in the text attaches that file)
  /commit /pr /review /init and your own commands from .kcode/commands/*.md, ~/.config/kcode/commands/*.md
  /diff         diff of the working tree (--stat; without Git: against the shadow copy)
  /undo         take back the last task's file changes (shadow copy, no git stash)
  /notes        the model's notepad
  /status       session: steps, compactions, processes, browser
  /report       show the last report in full
  /effort       show the reasoning effort; /effort LEVEL changes it from the next task on
  /help         this help
  /exit         quit (also Ctrl-D); processes and the browser are ended
Ctrl-C during a task aborts only that task (the running command is ended)."""


CHAT_COMMANDS = ('/exit', '/quit', '/q', '/help', '/diff', '/notes', '/report', '/status', '/undo', '/effort')


def _common(p: argparse.ArgumentParser, with_repo: bool = True) -> None:
    if with_repo:
        p.add_argument('--repo', default='.', help='project folder, with or without Git (default: the current directory)')
    p.add_argument('--config', help='TOML configuration (else KCODE_CONFIG; plus ~/.config/kcode/config.toml, <repo>/.kcode.toml)')
    p.add_argument('--profile', help='model profile ([models.<name>]; else KCODE_PROFILE, the remembered profile, default_model)')
    p.add_argument('--base-url')
    p.add_argument('--model', help='model id – or the name of a model profile')
    p.add_argument('--context-window', type=int)
    p.add_argument('--test-command')
    p.add_argument('--sandbox', choices=['auto', 'bwrap', 'none'])
    p.add_argument('--no-network', action='store_true', help='shell/web/browser local only (shell network only with bwrap off)')
    p.add_argument('--max-steps', type=int)
    p.add_argument('--effort', metavar='LEVEL',
                   help='reasoning effort of the model for this session (off, low, medium, high, xhigh; default: profile or xhigh)')
    p.add_argument('--state-dir')
    p.add_argument('--mode', choices=['ask', 'auto', 'all', 'plan'],
                   help='permission mode: ask = ask first, auto = auto-edit (default), all = allow everything '
                        '(only blocklist, deny rules and sudo stay), plan = read and plan only')
    p.add_argument('--plan', action='store_true', help='= --mode plan')
    p.add_argument('--yes', '-y', action='store_true', help='= --mode all: without asking (except sudo, deny rules, blocklist)')
    p.add_argument('--non-interactive', action='store_true', help='no questions: anything that would ask is refused')
    p.add_argument('--allow', action='append', metavar='PERMISSION',
                   help='permission for the session, e.g. sudo,force-push,commit,outside:/etc/nginx (see README)')
    p.add_argument('--browser', choices=['auto', 'on', 'off'])
    p.add_argument('--headful', action='store_true', help='visible browser window (needs a display)')
    p.add_argument('--vision', action='store_true', help='show screenshots to the model (vision models only)')
    p.add_argument('--quiet', action='store_true')


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog='kcode', description='Kiste Code – coding agent for small local models')
    sub = p.add_subparsers(dest='command', required=True)
    p.add_argument('--version', '-V', action='version', version=f'kcode {__version__}')
    run = sub.add_parser('run', help='work on a task in a project')
    run.add_argument('task', help='task (text, @file with the task, or /command such as /review)')
    run.add_argument('--json', action='store_true',
                     help='events as JSON lines on stdout (CI/scripts), at the end {"type": "result", …}')
    _common(run)
    undo = sub.add_parser('undo', help="take back the last task's file changes of a run")
    undo.add_argument('run', nargs='?', default='last', help='run directory, its name or "last" (default)')
    undo.add_argument('--repo', default='.', help='repository whose last run is meant ("last"; default: current directory)')
    undo.add_argument('--yes', '-y', action='store_true', help='take back without asking')
    undo.add_argument('--config')
    undo.add_argument('--state-dir')
    chat = sub.add_parser('chat', help='interactive session: follow-up tasks, /undo, /diff, /notes')
    chat.add_argument('task', nargs='?', help='first task (optional)')
    _common(chat)
    res = sub.add_parser('resume', help='continue a stored session (run directory, name or "last")')
    res.add_argument('run', help='run directory, its name or "last"')
    res.add_argument('task', nargs='?', help='follow-up task; without: continue interactively')
    res.add_argument('--fork', action='store_true', help='branch as a new session (copy; the old one stays unchanged)')
    res.add_argument('--json', action='store_true', help='as with kcode run (only with a follow-up task)')
    _common(res, with_repo=False)
    tui = sub.add_parser('tui', help='full-screen interface (default for "kcode" on a terminal; needs the [tui] extra)')
    _common(tui)
    tui.add_argument('--resume', metavar='RUN', help='continue a stored session in the TUI')
    for name in ('model', 'models'):
        mod = sub.add_parser(name, help='model profiles: list (default), check, use, start' if name == 'model'
                             else 'model profiles with status (= kcode model list)')
        mod.add_argument('action', nargs='?', default='list', choices=['list', 'check', 'use', 'start', 'stop', 'switch'])
        mod.add_argument('name', nargs='?', help='profile (check/use/start/stop/switch)')
        mod.add_argument('--config')
        mod.add_argument('--repo', default='.')
        mod.add_argument('--state-dir')
        mod.add_argument('--no-check', action='store_true', help='without a reachability check (list/use)')
        mod.add_argument('--yes', '-y', action='store_true',
                         help='run the start/stop/switch command without asking, or force use without acceptance')
    cfg = sub.add_parser('config', help='show the effective configuration, tools and defaults')
    cfg.add_argument('--config')
    cfg.add_argument('--repo', default='.')
    cfg.add_argument('--profile')
    cfg.add_argument('--no-check', action='store_true', help='do not check the model endpoint')
    cfg.add_argument('--no-mcp', action='store_true', help='do not start MCP servers (no schema sizes)')
    mcp = sub.add_parser('mcp', help='MCP servers: list, add-from-thv, test')
    mcp_sub = mcp.add_subparsers(dest='mcp_command', required=True)
    m_list = mcp_sub.add_parser('list', help='show configured servers and running ToolHive servers')
    m_add = mcp_sub.add_parser('add-from-thv', help='add a running ToolHive server to ~/.config/kcode/config.toml')
    m_add.add_argument('workload', help='name from "thv list"')
    m_add.add_argument('--name', help='server name in kcode (default: the workload name)')
    m_add.add_argument('--include', help='only these tools, comma-separated (globs allowed)')
    m_gh = mcp_sub.add_parser('add-github', help='add the official GitHub MCP server (read-only, small tool list)')
    m_gh.add_argument('--via', choices=['auto', 'binary', 'docker', 'thv', 'http'], default='auto',
                      help='github-mcp-server in PATH, Docker image, ToolHive workload or remote HTTP server')
    m_gh.add_argument('--name', default='github')
    m_gh.add_argument('--write', action='store_true', help='writing tools too (else --read-only)')
    m_test = mcp_sub.add_parser('test', help='start a server, show tools and schema sizes, optionally one call')
    m_test.add_argument('server', nargs='?', help='only this server')
    m_test.add_argument('--call', metavar='TOOL', help='call a tool of the server (its own name, without mcp__)')
    m_test.add_argument('--args', default='{}', help='arguments as a JSON object')
    for item in (m_list, m_add, m_gh, m_test):
        item.add_argument('--config')
        item.add_argument('--repo', default='.')
    return p


def _overrides(args) -> dict:
    out = {'profile': getattr(args, 'profile', None), 'base_url': args.base_url, 'model': args.model,
           'context_window': args.context_window,
           'test_command': args.test_command, 'sandbox': args.sandbox, 'max_steps': args.max_steps,
           'state_dir': args.state_dir, 'browser': args.browser, 'reasoning_effort': getattr(args, 'effort', None)}
    if args.no_network:
        out['sandbox_network'] = False
    if getattr(args, 'mode', None):
        out['mode'] = args.mode
    if getattr(args, 'plan', False):
        out['mode'] = 'plan'
    if args.yes:
        out['approval'] = 'yes'
    if args.non_interactive:
        out['approval'] = 'deny'
    if args.headful:
        out['browser_headless'] = False
    if args.vision:
        out['vision'] = True
    if getattr(args, 'allow', None):
        out['grants'] = args.allow
    return out


def _task_text(task: str, repo: Optional[Path] = None) -> str:
    return _task_and_grants(task, repo)[0]


def _task_and_grants(task: str, repo: Optional[Path] = None) -> tuple[str, Optional[str]]:
    """The task – a file (only ``@file``), a slash command template (``/review …``) or the text itself
    (``@path`` inside a text attaches that file, see kcode/mentions.py) – and the text that counts for
    permissions (None = the task itself; a project template: only the typed arguments)."""
    if task.startswith('@') and len(task.split()) == 1:
        return Path(task[1:]).expanduser().read_text(encoding='utf-8'), None
    if task.startswith('/'):
        from .mentions import expand_with_grants, load_commands
        found = expand_with_grants(task, load_commands(repo))
        if found is not None:
            return found
    return task, None


def fork_run(run_dir: Path, runs_dir: Path) -> Path:
    """A copy of a stored session as a new one (conversation, notepad, outputs); the original stays."""
    import shutil
    from datetime import datetime
    stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
    for n in range(1, 1000):
        target = runs_dir / (f'{stamp}-{run_dir.name.split("-", 2)[-1]}-fork' + (f'-{n}' if n > 1 else ''))
        if not target.exists():
            break
    shutil.copytree(run_dir, target, ignore=shutil.ignore_patterns('shell', 'procs', 'trace.jsonl', 'mcp-stderr.log',
                                                                   '*.tmp', 'report-*.md'))
    return target


def _json_listener(out=None):
    out = out or sys.stdout

    def emit(kind: str, data: dict) -> None:
        print(json.dumps({'type': kind, **data}, ensure_ascii=False, default=str), file=out, flush=True)
    return emit


def _json_result(agent: Agent, result: RunResult) -> dict:
    return {'type': 'result', 'status': result.status, 'exit_code': _exit_code(result),
            'report_path': str(result.report_path), 'run_dir': str(result.run_dir), 'steps': result.steps,
            'compactions': result.compactions, 'files': changed_files(agent.ws),
            'tests': agent._last_test_text(), 'findings': [f.line() for f in result.findings_after],
            'prompt_tokens': agent.facts.prompt_tokens, 'completion_tokens': agent.facts.completion_tokens,
            'mode': agent.permissions.mode}


def show_config(args) -> int:
    repo = Path(args.repo).resolve()
    cfg = load_config(args.config, {'profile': getattr(args, 'profile', None)},
                      repo=repo if repo.is_dir() else None)
    browser_ok, browser_note = browser_available(cfg)
    search_ok, search_note = search_available(cfg)
    names = [t['function']['name'] for t in build_registry(cfg, browser=browser_ok, search=search_ok).schemas()]
    _, used = project_instructions(repo, cfg.instructions_chars) if cfg.instructions else ('', [])
    data = cfg.public_dict()
    data['_sources'] = [str(p) for p in config_sources(args.config, repo)]
    from . import models as mp
    plist = mp.profiles(cfg.models, load_config(args.config, {'profile': mp.STANDARD},
                                                 repo=repo if repo.is_dir() else None))
    active = mp.find(plist, cfg.profile)
    endpoint = {'profile': cfg.profile or mp.STANDARD, 'base_url': cfg.base_url, 'model': cfg.model,
                'context_window': cfg.context_window, 'api_key': '***' if cfg.api_key else 'none'}
    if active is not None and not getattr(args, 'no_check', False):
        probe = mp.Profile(**{**vars(active), 'base_url': cfg.base_url, 'model': cfg.model,
                              'context_window': cfg.context_window, 'api_key': cfg.api_key, 'headers': cfg.headers})
        health = mp.check_health(probe, plist)
        endpoint['health'] = mp.describe(probe, health) + (f' – {health.hint}' if health.hint else '')
    data['_model'] = endpoint
    data['_tools'] = names
    data['_browser'] = ('available: ' if browser_ok else 'hidden: ') + browser_note
    data['_web_search'] = ('available: ' if search_ok else 'hidden: ') + search_note
    data['_web_fetch'] = 'available' if cfg.web else 'hidden: web = false'
    from .github import github_available
    from .permissions import Permissions
    from .sandbox import Workspace
    gh_ok, gh_note = github_available(cfg, repo, git(Workspace(repo), 'rev-parse', '--is-inside-work-tree').returncode != 0)
    data['_github'] = ('available: ' if gh_ok else 'hidden: ') + gh_note
    data['_permissions'] = Permissions.from_config(cfg, repo).describe()
    data['_instructions'] = used or 'none (.kcode.md, AGENTS.md, CLAUDE.md, .cursorrules, ~/.config/kcode/instructions.md)'
    notes: list = []
    specs = [s for s in specs_from_config(cfg, notes) if s.enabled]
    if specs and not getattr(args, 'no_mcp', False):
        # schema sizes need the real tool lists; a display command never starts a ToolHive container
        hub = MCPHub(specs, notes=notes, cwd=str(repo), start_thv=False).start()
        try:
            data['_tools'] = names + [t.wire for t in hub.tools]
            data['_mcp'] = {'tools': hub.report(), 'notes': hub.notes,
                            'schema_tokens_approx_total': sum(t.schema_chars for t in hub.tools) // 3}
        finally:
            hub.close()
    elif specs:
        data['_mcp'] = 'not started (--no-mcp): ' + ', '.join(s.name for s in specs)
    print(json.dumps(data, indent=2, ensure_ascii=False))
    return 0


def _mcp_config(args):
    repo = Path(args.repo).resolve()
    return load_config(args.config, repo=repo if repo.is_dir() else None)


def mcp_command(args, out=None) -> int:
    """kcode mcp list | add-from-thv | test."""
    out = out or sys.stdout
    if args.mcp_command == 'add-from-thv':
        workload = next((w for w in thv_list(all_=True) if w.get('name') == args.workload), None)
        if workload is None:
            known = ', '.join(str(w.get('name')) for w in thv_list(all_=True)) or 'none'
            print(f'error: ToolHive server {args.workload!r} not found (thv list --all: {known}).', file=sys.stderr)
            return 2
        name = args.name or args.workload
        if not NAME.match(name):
            print(f'error: server name {name!r}: letters, digits, _ and - are allowed (choose --name).', file=sys.stderr)
            return 2
        entry = thv_entry(workload)
        if args.include:
            entry['tools'] = {'include': [p.strip() for p in args.include.split(',') if p.strip()]}
        path = Path(args.config).expanduser() if args.config else global_config_path()
        text = path.read_text(encoding='utf-8') if path.is_file() else ''
        import tomllib
        data = tomllib.loads(text) if text else {}
        sec = config_section(data)
        nested = sec in data or not text
        table = data.get(sec, {}) if nested else data
        if name in (table.get('mcp_servers') or {}):
            print(f'error: mcp_servers.{name} already exists in {path}; choose another --name.', file=sys.stderr)
            return 2
        lines = [f'[{sec + "." if nested else ""}mcp_servers.{name}]', f'thv = {json.dumps(entry["thv"])}']
        if 'transport' in entry:
            lines.append(f'transport = {json.dumps(entry["transport"])}')
        if 'tools' in entry:
            lines.append(f'tools = {{ include = {json.dumps(entry["tools"]["include"])} }}')
        new = text + ('' if not text or text.endswith('\n') else '\n') + ('\n' if text else '') + '\n'.join(lines) + '\n'
        try:
            parsed = tomllib.loads(new)  # checked before anything is written
            check_servers((parsed.get(sec, parsed) if nested else parsed).get('mcp_servers') or {}, str(path))
        except (ValueError, tomllib.TOMLDecodeError) as err:
            print(f'error: the entry does not fit into {path} ({err}); nothing written. Please add it by hand:\n'
                  + '\n'.join(lines), file=sys.stderr)
            return 2
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + '.kcode-tmp')
        tmp.write_text(new, encoding='utf-8')
        tmp.replace(path)
        print(f'added to {path}: mcp_servers.{name} (ToolHive {args.workload}). Check: kcode mcp test {name}', file=out)
        return 0
    if args.mcp_command == 'add-github':
        return _add_github(args, out)
    cfg = _mcp_config(args)
    notes: list = []
    specs = specs_from_config(cfg, notes)
    repo = str(Path(args.repo).resolve())
    if args.mcp_command == 'list':
        print('Configured:' if specs else 'Configured: none (see docs/mcp.md)', file=out)
        for note in notes:
            print(f'  note: {note}', file=out)
        for s in specs:
            raw = cfg.mcp_servers.get(s.name) or {}  # as written: ${VAR} is never shown filled in
            where = (f'ToolHive {s.thv}' if s.thv else
                     (raw.get('url') or ' '.join([str(raw.get('command') or ''), *map(str, raw.get('args') or [])])
                      or '(from Hermes)'))
            tools = (f' only {", ".join(sorted(s.include))}' if s.include else '') + \
                    (f' without {", ".join(sorted(s.exclude))}' if s.exclude else '')
            print(f'  {s.name}: {s.kind}, {where}{"" if s.enabled else " (off)"}{tools}', file=out)
        if thv_available():
            known = {s.thv for s in specs if s.thv}
            running = [w for w in thv_list() if w.get('name') not in known]
            print('ToolHive (running, not configured):' + ('' if running else ' none'), file=out)
            for w in running:
                print(f'  {w.get("name")}: {w.get("url")} – kcode mcp add-from-thv {w.get("name")}', file=out)
        else:
            print('ToolHive: thv not installed', file=out)
        return 0
    chosen = [s for s in specs if s.enabled and (not args.server or s.name == args.server)]
    if not chosen:
        print(f'error: no (enabled) MCP server {args.server or ""} configured.', file=sys.stderr)
        return 2
    import tempfile
    log = Path(tempfile.gettempdir()) / f'kcode-mcp-test-{os.getpid()}.log'
    hub = MCPHub(chosen, log_path=log, notes=notes, cwd=repo).start()
    try:
        for note in hub.notes:
            print(f'note: {note}', file=out)
        for item in hub.report():
            print(f'  {item["tool"]}: schema {item["schema_chars"]} chars ≈ {item["schema_tokens_approx"]} tokens', file=out)
        print(f'Total ≈ {sum(t.schema_chars for t in hub.tools) // 3} tokens in the system part of every request.', file=out)
        if hub.notes:
            print(f'Server output: {log}', file=out)
        if args.call:
            if len(chosen) > 1:
                print('error: --call needs a server (kcode mcp test <server> --call …).', file=sys.stderr)
                return 2
            server = chosen[0].name
            if not any(t.server == server and t.name == args.call for t in hub.tools):
                print(f'error: {args.call!r} is not an enabled tool of {server} (tools.include/exclude).',
                      file=sys.stderr)
                return 2
            try:
                print(hub.call(server, args.call, json.loads(args.args)), file=out)
            except (RuntimeError, ValueError) as err:
                print(f'error: {err}', file=sys.stderr)
                return 1
        connected = {t.server for t in hub.tools} | {n for n, s in hub.servers.items() if s.session is not None}
        return 0 if all(s.name in connected for s in chosen) else 1
    finally:
        hub.close()


# Read tools of the official GitHub MCP server that a coding agent needs (the full schema is large).
GITHUB_MCP_TOOLS = ['get_issue', 'list_issues', 'search_issues', 'get_pull_request*', 'list_pull_requests',
                    'search_code', 'list_workflow_runs', 'get_workflow_run*', 'get_job_logs', 'list_commits']


def _add_github(args, out) -> int:
    """kcode mcp add-github: the official github-mcp-server as an entry of the user's config (token only as
    ${GITHUB_PERSONAL_ACCESS_TOKEN} from the environment, read-only unless --write)."""
    import shutil
    import tomllib
    via = args.via
    if via == 'auto':
        via = ('binary' if shutil.which('github-mcp-server') else 'docker' if shutil.which('docker') else
               'thv' if thv_available() else 'http')
    token = '${GITHUB_PERSONAL_ACCESS_TOKEN}'
    ro = [] if args.write else ['--read-only']
    name = args.name
    if not NAME.match(name):
        print(f'error: server name {name!r}: letters, digits, _ and - are allowed.', file=sys.stderr)
        return 2
    lines = [f'[kcode.mcp_servers.{name}]']
    if via == 'binary':
        lines += ['command = "github-mcp-server"', f'args = {json.dumps(["stdio", *ro])}',
                  f'env = {{ GITHUB_PERSONAL_ACCESS_TOKEN = "{token}" }}']
    elif via == 'docker':
        lines += ['command = "docker"', 'args = ' + json.dumps(['run', '-i', '--rm', '-e', 'GITHUB_PERSONAL_ACCESS_TOKEN',
                                                                 *(['-e', 'GITHUB_READ_ONLY=1'] if not args.write else []),
                                                                 'ghcr.io/github/github-mcp-server']),
                  f'env = {{ GITHUB_PERSONAL_ACCESS_TOKEN = "{token}" }}']
    elif via == 'thv':
        lines += ['thv = "github"', 'thv_start = "github"']
    else:
        lines += ['url = "https://api.githubcopilot.com/mcp/"',
                  f'headers = {{ Authorization = "Bearer {token}"' + ('' if args.write else ', X-MCP-Readonly = "true"') + ' }']
    lines.append(f'tools = {{ include = {json.dumps(GITHUB_MCP_TOOLS)} }}')
    path = Path(args.config).expanduser() if args.config else global_config_path()
    text = path.read_text(encoding='utf-8') if path.is_file() else ''
    data = tomllib.loads(text) if text else {}
    sec = config_section(data)
    if name in ((data.get(sec) or data).get('mcp_servers') or {}):
        print(f'error: mcp_servers.{name} already exists in {path}; choose another --name.', file=sys.stderr)
        return 2
    if text and sec not in data:
        lines[0] = f'[mcp_servers.{name}]'
    elif sec != 'kcode':
        lines[0] = lines[0].replace('[kcode.', f'[{sec}.', 1)
    new = text + ('' if not text or text.endswith('\n') else '\n') + ('\n' if text else '') + '\n'.join(lines) + '\n'
    parsed = tomllib.loads(new)
    check_servers((parsed.get(sec) or parsed).get('mcp_servers') or {}, str(path))
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + '.kcode-tmp')
    tmp.write_text(new, encoding='utf-8')
    tmp.replace(path)
    print(f'added to {path}: mcp_servers.{name} ({via}{", read-only" if not args.write else ""}). Token only from the '
          f'environment: export GITHUB_PERSONAL_ACCESS_TOKEN=… (never into the file). Check: kcode mcp test {name}', file=out)
    return 0


def _accept_chat(args, repo: Path, prof) -> tuple[str, str]:
    """One short chat request with a tool call: (reason, note); an empty reason = accepted. A reply cut at the short
    limit (a model that thinks first) is accepted; the note says that no tool call was seen."""
    from dataclasses import replace
    from .model import ModelError, OpenAIChatModel
    try:
        probe = load_config(args.config, {'profile': prof.name, 'state_dir': args.state_dir}, repo=repo)
    except ValueError as err:
        return f'config error: {err}', ''
    if problem := endpoint_problem(probe):
        return problem, ''
    probe = replace(probe, reasoning_effort='off',
                    request_timeout_s=min(float(probe.request_timeout_s or 15), 15))
    schema = {'type': 'object', 'properties': {}, 'additionalProperties': False}
    tools = [{'type': 'function', 'function': {'name': 'ping', 'parameters': schema,
                                               'description': 'Acceptance check: call with no arguments.'}}]
    messages = [{'role': 'user', 'content': 'Call the ping tool now with no arguments.'}]
    try:
        reply = OpenAIChatModel(probe, retries=0).complete(messages, tools, max_tokens=512)
    except (ModelError, KeyboardInterrupt) as err:
        return (str(err)[:300] or type(err).__name__), ''
    if reply.tool_calls:
        return '', ''
    if reply.finish_reason == 'length':
        return '', ('the model answers, but the short test reply ended at its limit before a tool call '
                    '(it probably thinks first); tool calls were not checked')
    return 'the reply contained no tool call', ''


def model_command(args, out=None, ask=None) -> int:
    """kcode model list | check NAME | use NAME | start/stop/switch NAME."""
    from . import models as mp
    out = out or sys.stdout
    repo = Path(args.repo).resolve()
    in_repo = repo.is_dir()
    over = {'state_dir': args.state_dir}
    cfg = load_config(args.config, over, repo=repo if in_repo else None)
    plist = mp.profiles(cfg.models, load_config(args.config, {**over, 'profile': mp.STANDARD},
                                                 repo=repo if in_repo else None))
    if args.action != 'list' and not args.name:
        print(f'error: kcode model {args.action} needs a profile name ({", ".join(p.name for p in plist)}).',
              file=sys.stderr)
        return 2
    if args.action == 'list':
        active = cfg.profile or mp.STANDARD
        for prof in plist:
            mark = '*' if prof.name == active else ' '
            state = '' if args.no_check else ' – ' + mp.describe(prof, mp.check_health(prof, plist))
            print(f'{mark} {prof.name:<22} {prof.model}  ctx {mp.k(prof.context_window)}  {prof.base_url}{state}', file=out)
            if prof.label and prof.label != prof.name:
                print(f'    {prof.label}' + (f' · {prof.note}' if prof.note else ''), file=out)
        print(f'Active: {active} (* ; choose: kcode model use NAME, --profile NAME, KCODE_PROFILE, /model in the TUI)',
              file=out)
        return 0
    prof = mp.find(plist, args.name)
    if prof is None:
        print(f'error: profile {args.name!r} unknown; configured: {", ".join(p.name for p in plist)}', file=sys.stderr)
        return 2
    if args.action == 'check':
        health = mp.check_health(prof, plist)
        print(f'{prof.name}: {prof.label}\n  endpoint {prof.base_url}, model id {prof.model}, '
              f'context {prof.context_window}', file=out)
        print(f'  status: {mp.describe(prof, health)}', file=out)
        if health.served:
            print(f'  served ids: {", ".join(health.served)}', file=out)
        if health.hint:
            print(f'  hint: {health.hint}', file=out)
        return 0 if health.usable else 1
    if args.action == 'use':
        if not in_repo:
            print(f'error: {repo} is not a folder (--repo); for all projects, set default_model in the configuration.',
                  file=sys.stderr)
            return 2
        reason = ''
        chat_note, stopped_local = '', False
        if not prof.base_url.strip() or not prof.model.strip():
            reason = 'no endpoint set (base_url/model missing; choose a profile or [kcode] base_url/model)'
        elif not args.no_check:
            health = mp.check_health(prof, plist, timeout=1.5)  # short reachability check
            if health.usable:
                reason, chat_note = _accept_chat(args, repo, prof)
            elif not health.reachable and (prof.start or prof.service or prof.switch):
                stopped_local = True  # a stopped local service can be started after confirmation
            else:
                reason = mp.describe(prof, health)
        if reason and not args.yes:
            previous = cfg.profile or mp.STANDARD
            print(f'profile {prof.name} not accepted: {reason}. Keeping {previous} '
                  f'(switch anyway: kcode model use {prof.name} --yes).', file=out)
            return 1
        mp.remember_profile(cfg.runs_dir(), repo, prof.name)
        if args.no_check:
            note = ' (--no-check: no reachability check)'
        elif stopped_local:
            note = f' (server not running yet; start it with: kcode model start {prof.name})'
        elif reason:
            note = f' (forced with --yes; check failed: {reason})'
        else:
            note = f' ({chat_note})' if chat_note else ''
        print(f'profile {prof.name} remembered for {repo}{note} '
              f'(new sessions; running sessions keep their model).', file=out)
        return 0
    command = getattr(prof, args.action)
    if not command:
        print(f'error: profile {prof.name} has no {args.action} command. ' + mp.start_hint(prof), file=sys.stderr)
        return 2
    print(f'{args.action} for {prof.name}: {command}', file=out)
    if not args.yes:
        confirm = ask or (lambda: _ask_terminal('Run? [y/N] '))
        if not confirm():
            print('Nothing was run (without a terminal: --yes).', file=sys.stderr)
            return 1
    log = mp.run_service_command(command, cfg.runs_dir().parent / 'dienste')
    print(f'Started (runs in the background, log: {log}). Status: kcode model check {prof.name}', file=out)
    return 0


def _brief(result: RunResult) -> str:
    """Chat view of a report: everything before the notepad section."""
    text = result.report.split('\n## Notepad', 1)[0].rstrip()
    return f'{text}\n\nReport: {result.report_path}'


def _exit_code(result: Optional[RunResult]) -> int:
    if result is None:
        return 0
    return {'abgeschlossen': 0, 'abgeschlossen_mit_offenen_punkten': 1}.get(result.status, 3)  # internal status values


def _read_input(prompt_text: str = 'kcode> ') -> Optional[str]:
    try:
        import readline  # noqa: F401  (history and line editing)
    except ImportError:
        pass
    lines = []
    while True:
        try:
            line = input(prompt_text if not lines else '...> ')
        except EOFError:
            return None if not lines else '\n'.join(lines)
        except KeyboardInterrupt:  # Ctrl-C at the prompt discards the line; /exit or Ctrl-D ends
            print('\n(input discarded – /exit or Ctrl-D quits)')
            return ''
        if line.endswith('\\'):
            lines.append(line[:-1])
            continue
        lines.append(line)
        return '\n'.join(lines)


def chat_loop(agent: Agent, first: Optional[str], out=sys.stdout, reader=_read_input) -> Optional[RunResult]:
    last: Optional[RunResult] = None
    print(f'kcode chat – {agent.ws.repo} – run {agent.run_dir.name}. /help for commands.', file=out)
    text = first
    try:
        while True:
            if text is None:
                text = reader()
                if text is None:
                    break
            text = text.strip()
            if not text:
                text = None
                continue
            grant_text = None
            if text.startswith('/') and text.split()[0].lower() not in CHAT_COMMANDS:
                from .mentions import expand_with_grants, load_commands
                found = expand_with_grants(text, load_commands(agent.ws.repo))
                if found is not None:
                    text, grant_text = found
            if text.startswith('/'):
                command = text.split()[0].lower()
                if command in ('/exit', '/quit', '/q'):
                    break
                if command == '/help':
                    print(CHAT_HELP, file=out)
                elif command == '/diff':
                    stat = git(agent.ws, 'diff', '--stat', '--no-color').stdout.strip()
                    new = [p for p in changed_files(agent.ws) if git(agent.ws, 'ls-files', '--error-unmatch', p).returncode]
                    print((stat or '(no diff of tracked files)') + (('\nnew: ' + ', '.join(new)) if new else ''), file=out)
                elif command == '/notes':
                    print(agent.notepad.render(), file=out)
                elif command == '/report':
                    print(last.report if last else '(no report yet)', file=out)
                elif command == '/status':
                    procs = ', '.join(f'{p.ident} {p.state()}' for p in agent.ctx.procs.procs.values()) or 'none'
                    browser = 'open' if agent.ctx.browser is not None and agent.ctx.browser.running else 'closed'
                    print(f'tasks {len(agent.tasks)}, model steps {agent.facts.step}, compactions '
                          f'{agent.facts.compactions}, processes: {procs}, browser: {browser}, '
                          f'permissions: {", ".join(agent.shell.grants) or "none"}, run: {agent.run_dir}', file=out)
                elif command == '/effort':
                    level = text.split()[1] if len(text.split()) > 1 else ''
                    if not level:
                        print(f'reasoning effort: {agent.effort_label(agent.next_effort)} (/effort LEVEL changes it from the next task on)', file=out)
                    else:
                        try:
                            agent.set_effort(level)
                            print(f'reasoning effort from the next task on: {agent.effort_label(agent.next_effort)}', file=out)
                        except ValueError as err:
                            print(str(err), file=out)
                elif command == '/undo':
                    label, done = agent.undo()
                    if not label:
                        print('Nothing to take back (no task in this session).', file=out)
                    else:
                        print(f'Taken back ({label}): ' + (', '.join(done) or 'no file changes'), file=out)
                else:
                    print(f'unknown command {command!r}. /help lists the commands.', file=out)
                text = None
                continue
            if text.startswith('@') and len(text.split()) == 1:
                try:
                    text = _task_text(text)
                except OSError as err:
                    print(f'file not readable: {err}', file=out)
                    text = None
                    continue
            last = agent.ask(text, grant_text)
            print(_brief(last), file=out)
            text = None
    except KeyboardInterrupt:
        print('\nAborted (Ctrl-C).', file=out)
    finally:
        agent.close()
    return last


def _find_run(cfg, name: str) -> Path:
    path = Path(name).expanduser()
    if (path / 'session.json').is_file():
        return path
    runs = cfg.runs_dir()
    if name == 'last':
        candidates = sorted((p for p in runs.glob('*') if (p / 'session.json').is_file()),
                            key=lambda p: (p / 'session.json').stat().st_mtime)
        if candidates:
            return candidates[-1]
        raise FileNotFoundError(f'no stored session under {runs}')
    if (runs / name / 'session.json').is_file():
        return runs / name
    matches = sorted(p for p in runs.glob(f'*{name}*') if (p / 'session.json').is_file())
    if len(matches) == 1:
        return matches[0]
    shown = ', '.join(p.name for p in matches[:10]) or 'none'
    raise FileNotFoundError(f'run {name!r} not found or ambiguous under {runs}; matching: {shown}')


def _last_run_of_repo(cfg, repo: Path) -> Path:
    runs = sorted((p for p in cfg.runs_dir().glob('*') if (p / 'session.json').is_file()),
                  key=lambda p: (p / 'session.json').stat().st_mtime, reverse=True)
    for run in runs:
        try:
            if Path(json.loads((run / 'session.json').read_text(encoding='utf-8'))['repo']) == repo:
                return run
        except (ValueError, KeyError, OSError):
            continue
    raise FileNotFoundError(f'no stored run for {repo} under {cfg.runs_dir()}')


def _ask_terminal(question: str) -> bool:
    return sys.stdin.isatty() and input(question).strip().lower() in ('j', 'ja', 'y', 'yes')


def undo_run(args, confirm=None, confirm_conflicts=None) -> int:
    """``kcode undo``: takes back what the last task of a stored run wrote, hunk by hunk. Changes of
    others to the same files (a human edit during or after the run) stay; a stretch where both
    overlap is asked about separately (with --yes: the later version stays and is named). The
    current state is saved first, so nothing is lost."""
    cfg = load_config(args.config, {'state_dir': args.state_dir})
    run_dir = (_last_run_of_repo(cfg, Path(args.repo).resolve()) if args.run == 'last' else _find_run(cfg, args.run))
    path = run_dir / 'session.json'
    data = json.loads(path.read_text(encoding='utf-8'))
    stack = data.get('undo') or []
    if not stack:
        print(f'Nothing to take back in {run_dir.name}.', file=sys.stderr)
        return 1
    entry = stack[-1]
    commit, label = entry[0], entry[1]
    journal = entry[2] if len(entry) > 2 else None
    stored = data.get('checkpoint_dir')
    cp = Checkpoints(Path(data['repo']), Path(stored).parent if stored else cfg.runs_dir().parent / 'checkpoints')
    if journal is None and not commit:
        print(f'take back not possible: no shadow state was stored for {label!r}.', file=sys.stderr)
        return 1
    changes = cp.changes_since(commit) if commit else []
    if journal is None:  # session of an older version: whole files back to the snapshot
        if not changes:
            print(f'No file changes since {label!r} in {data["repo"]}.')
            return 0
        print(f'run {run_dir.name}, {data["repo"]} – back to the state {label!r}:')
        for status, rel in changes:
            print(f'  {"remove" if status == "A" else "restore"}: {rel}')
        print('Caution: later changes to these files (by the human or other runs) go back too.')
    else:
        written = list(dict.fromkeys(e[0] for e in journal))
        gaps = (entry[3] or {}).get('gaps') if len(entry) > 3 and isinstance(entry[3], dict) else []
        if not written and not gaps:
            print(f'The task {label!r} wrote no files ({data["repo"]}).')
            return 0
        print(f'run {run_dir.name}, {data["repo"]} – take back the changes of the task {label!r}:')
        for rel in written:
            print(f'  take back: {rel}')
        others = [rel for _, rel in changes if rel not in written]
        if others:
            print('  stays (not written by the run): ' + ', '.join(others))
        print('Only the run\'s own hunks go back; changes of others in these files stay. Where a hunk overlaps '
              'a later change, kcode asks one by one (with --yes: the later change stays).')
    # One confirmation: without an overlap one question for all of the above; with overlaps only one
    # question per overlapping stretch (everything else of the run goes back without asking).
    overlaps = cp.overlaps(journal) if journal is not None and not args.yes else []
    if overlaps:
        if confirm_conflicts is None and not sys.stdin.isatty():
            print('Nothing changed: overlap with a later change in ' + ', '.join(overlaps)
                  + '. That question needs a terminal: run kcode undo in a terminal (asks per hunk) '
                  'or kcode undo --yes (these hunks keep the later state, everything else goes back).',
                  file=sys.stderr)
            return 1
        print('Everything above goes back without a further question; only each overlap with a later change is '
              'asked about (among others ' + ', '.join(overlaps) + '). Ctrl-C aborts; the state before is stored.')
    elif not args.yes:
        ask = confirm or (lambda: _ask_terminal('Take back? [y/N] '))
        if not ask():
            print('Nothing changed (without a terminal: --yes).', file=sys.stderr)
            return 1
    safety = cp.snapshot(f'before kcode undo of {label}')

    def ask_overlap(rel: str, text: str) -> bool:
        print('Overlap with a later change (not from the run):\n' + text)
        return _ask_terminal('Put this hunk back to the state before the task? The later change in it is lost '
                             'then (stored in the shadow Git). [y/N] ')
    from .checkpoints import undo_entry
    try:
        # --yes takes back the run's own hunks; an overlapping stretch then keeps the later version.
        outcome = undo_entry(cp, entry, None if args.yes else (confirm_conflicts or ask_overlap))
    except (KeyboardInterrupt, EOFError):
        print(f'\nAborted: take back incomplete. State before kcode undo stored (shadow Git {cp.git_dir}, '
              f'commit {safety[:12]}); running kcode undo again takes back the rest.', file=sys.stderr)
        return 130
    if outcome.kept:
        print('Kept (overlap, state of the later change; check by hand): ' + ', '.join(outcome.kept))
    if outcome.ok:
        stack.pop()
        data['undo'] = stack
    if outcome.done:
        data['pending_note'] = prompt.UNDO_NOTE.format(files=', '.join(outcome.done))
    tmp = path.with_suffix('.json.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
    tmp.replace(path)
    print(f'Taken back: {", ".join(outcome.lines()) or "nothing"}')
    print(f'The state before the undo is stored (shadow Git {cp.git_dir}, commit {safety[:12]}).')
    if not outcome.ok:
        print('Not everything was taken back (see ERROR); the entry stays, and another kcode undo tries the rest.',
              file=sys.stderr)
        return 1
    return 0


def _checkpoint_problem(cfg) -> str:
    """A profile that names its checkpoint (``checkpoint_match``) is checked once before a headless run:
    a stock profile never runs while the uncensored checkpoint is loaded (same port, aliases). Without
    such a profile nothing is asked (older configurations start exactly as before)."""
    prof = (cfg.models or {}).get(cfg.profile) if cfg.profile else None
    if not prof or not prof.get('checkpoint_match'):
        return ''
    from . import models as mp
    plist = mp.profiles(cfg.models, cfg)
    found = mp.find(plist, cfg.profile)
    probe = mp.Profile(**{**vars(found), 'base_url': cfg.base_url, 'model': cfg.model, 'api_key': cfg.api_key,
                          'headers': cfg.headers})
    health = mp.check_health(probe, plist)
    if health.checkpoint_ok is False or health.model_present is False:
        return f'profile {cfg.profile}: {mp.describe(probe, health)}' + (f' – {health.hint}' if health.hint else '')
    return ''


def _interactive() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def _tui(args) -> int:
    if not _interactive():
        print('error: the TUI needs a terminal; without a terminal: kcode run "…" or kcode chat.', file=sys.stderr)
        return 2
    try:
        from .tui.app import run_tui
    except ImportError as err:
        print(f'The TUI needs the [tui] extra ({err}): pip install -e ".[tui]" – '
              'the classic REPL works without it: kcode chat (or kcode --cli).', file=sys.stderr)
        return 2
    return run_tui(args)


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] in (['--version'], ['-V']):
        print(f'kcode {__version__}')
        return 0
    if not argv:
        if not _interactive():  # no terminal: the classic CLI (help, exit 2 as before)
            _parser().print_help(sys.stderr)
            return 2
        argv = ['tui']
    elif argv[0] == '--tui':
        argv = ['tui', *argv[1:]]
    elif argv[0] == '--cli':
        argv = ['chat', *argv[1:]]
    elif argv[0].startswith('-') and argv[0] not in ('-h', '--help'):
        argv = ['tui' if _interactive() else 'chat', *argv]  # kcode --profile X / --repo P
    args = _parser().parse_args(argv)
    if args.command == 'tui':
        return _tui(args)
    if args.command in ('model', 'models'):
        try:
            return model_command(args)
        except (ValueError, OSError) as err:
            print(f'error: {err}', file=sys.stderr)
            return 2
    if args.command == 'undo':
        try:
            return undo_run(args)
        except (ValueError, OSError, RuntimeError, KeyError) as err:
            print(f'error: {err}', file=sys.stderr)
            return 2
    if args.command == 'mcp':
        try:
            return mcp_command(args)
        except (ValueError, OSError) as err:
            print(f'error: {err}', file=sys.stderr)
            return 2
    if args.command == 'config':
        try:
            return show_config(args)
        except (ValueError, OSError) as err:
            print(f'config error: {err}', file=sys.stderr)
            return 2
    log = None if args.quiet else sys.stderr
    try:
        if args.command == 'resume':
            cfg = load_config(args.config, {**_overrides(args), 'profile': None})
            run_dir = _find_run(cfg, args.run)
            if args.fork:
                run_dir = fork_run(run_dir, cfg.runs_dir())
                print(f'branched: {run_dir.name} (copy; the old session stays unchanged)', file=sys.stderr)
            stored = json.loads((run_dir / 'session.json').read_text(encoding='utf-8'))
            repo = stored['repo']
            # a session stored before profiles existed ran on the [kcode] values ('' = standard)
            cfg = load_config(args.config, _overrides(args), repo=repo, session_profile=stored.get('profile', ''))
        else:
            repo = Path(args.repo).resolve()
            cfg = load_config(args.config, _overrides(args), repo=repo if repo.is_dir() else None)
    except (ValueError, OSError) as err:
        print(f'config error: {err}', file=sys.stderr)
        return 2
    problem = endpoint_problem(cfg) or _checkpoint_problem(cfg)
    if problem:
        print(f'error: {problem}', file=sys.stderr)
        return 2
    # Questions go to the human (terminal) unless --non-interactive; "allow everything" (--yes) is the mode,
    # so sudo and ask rules still reach the human.
    approver = approver_for('deny' if cfg.approval == 'deny' else 'ask')
    as_json = getattr(args, 'json', False)
    listener = _json_listener() if as_json else None
    try:
        if args.command == 'resume':
            agent = Agent.resume(cfg, OpenAIChatModel(cfg), run_dir, approver=approver, log=log,
                                 confirm=confirm_for(cfg.approval), listener=listener)
            print(f'session resumed: {run_dir} ({len(agent.tasks)} tasks so far)', file=sys.stderr)
        else:
            agent = Agent(cfg, OpenAIChatModel(cfg), args.repo, approver=approver, log=log,
                          confirm=confirm_for(cfg.approval), listener=listener)
    except (RuntimeError, OSError, KeyError, ValueError) as err:
        print(f'error: {err}', file=sys.stderr)
        return 2
    if args.command == 'chat' or (args.command == 'resume' and not args.task):
        first = args.task if getattr(args, 'task', None) and args.command == 'chat' else None  # chat_loop expands it
        return _exit_code(chat_loop(agent, first))
    result = agent.run(*_task_and_grants(args.task, agent.ws.repo))
    if as_json:
        print(json.dumps(_json_result(agent, result), ensure_ascii=False), flush=True)
    else:
        print(result.report)
    print(f'report: {result.report_path}', file=sys.stderr)
    return _exit_code(result)
