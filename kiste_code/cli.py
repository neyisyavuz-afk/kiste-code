"""Command line: ``kcode`` (TUI on a terminal), ``kcode run``, ``chat``, ``resume``, ``undo``, ``config``,
``mcp`` and ``model``."""
from __future__ import annotations

import argparse
import difflib
import json
import os
import re
import signal
import sys
from pathlib import Path
from typing import Optional

from . import __version__, prompt
from .agent import Agent, RunResult
from .browser import browser_available
from .checkpoints import Checkpoints, entry_to_undo, nothing_to_undo, undo_entry, undo_plan, wrote_nothing
from .config import config_section, config_sources, effort_hint, endpoint_problem, global_config_path, load_config
from .instructions import project_instructions
from .mcp import NAME, MCPHub, check_servers, specs_from_config, thv_available, thv_entry, thv_list
from .model import OpenAIChatModel
from .sandbox import GRANTS, SANDBOX_WRITABLE, Workspace, approver_for, confirm_for, trust_path
from .tools import StagedChanges, build_registry, git, uncommitted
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


TUI_INSTALL = "pipx install --force 'kiste-code[tui] @ git+https://github.com/neyisyavuz-afk/kiste-code'"
MCP_DOC_URL = 'https://github.com/neyisyavuz-afk/kiste-code/blob/main/docs/mcp.md'
CHAT_COMMANDS = ('/exit', '/quit', '/q', '/help', '/diff', '/notes', '/report', '/status', '/undo', '/effort')


def _common(p: argparse.ArgumentParser, with_repo: bool = True) -> None:
    if with_repo:
        p.add_argument('--repo', default='.', help='project folder (default: the current one)')
    p.add_argument('--config', help='one more TOML file (else KCODE_CONFIG), on top of ~/.config/kcode/config.toml and '
                                    'the project\'s .kcode.toml')
    p.add_argument('--profile', help='model profile ([models.<name>]; else KCODE_PROFILE, the remembered profile, default_model)')
    p.add_argument('--base-url', metavar='URL', help='model server without a profile, e.g. http://127.0.0.1:8000/v1')
    p.add_argument('--model', help='model id as the server lists it – or the name of a model profile')
    p.add_argument('--context-window', type=int, metavar='TOKENS', help='context the model may use')
    p.add_argument('--test-command', metavar='COMMAND', help='how to run the tests (default: detected)')
    p.add_argument('--sandbox', choices=['auto', 'bwrap', 'none'],
                   help='shell commands in bubblewrap: auto = when installed (default), bwrap = required, none = off')
    p.add_argument('--no-network', action='store_true', help='shell/web/browser local only (shell network only with bwrap off)')
    p.add_argument('--max-steps', type=int, metavar='N', help='stop after N model steps (default: no limit)')
    p.add_argument('--effort', metavar='LEVEL',
                   help='reasoning effort of the model for this session (off, low, medium, high, xhigh; default: profile or xhigh)')
    p.add_argument('--state-dir', metavar='FOLDER', help='where sessions are stored (default: ~/.local/state/kcode/runs)')
    p.add_argument('--mode', choices=['ask', 'auto', 'all', 'plan'],
                   help='permission mode: ask = ask first, auto = auto-edit (default), all = allow everything '
                        '(only blocklist, deny rules and sudo stay), plan = read and plan only')
    p.add_argument('--plan', action='store_true', help='= --mode plan')
    p.add_argument('--yes', '-y', action='store_true', help='= --mode all: without asking (except sudo, deny rules, blocklist)')
    p.add_argument('--non-interactive', action='store_true', help='no questions: anything that would ask is refused')
    p.add_argument('--allow', action='append', metavar='PERMISSION',
                   help='permission for this session, comma-separated: ' + ', '.join(GRANTS) + ', outside:/path')
    p.add_argument('--browser', choices=['auto', 'on', 'off'], help='browser tools (auto = when Playwright and a Chromium exist)')
    p.add_argument('--headful', action='store_true', help='visible browser window (needs a display)')
    p.add_argument('--vision', action='store_true', help='show screenshots to the model (vision models only)')
    p.add_argument('--quiet', action='store_true', help='no progress lines on stderr')


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog='kcode', description='Kiste Code – coding agent for small local models')
    sub = p.add_subparsers(dest='command', required=True)
    p.add_argument('--version', '-V', action='version', version=f'kcode {__version__}')
    config_help, repo_help = 'one more TOML file (else KCODE_CONFIG)', 'project folder (default: the current one)'
    state_help = 'where sessions are stored (default: ~/.local/state/kcode/runs)'
    run = sub.add_parser('run', help='work on a task in a project')
    run.add_argument('task', help='task (text, @file with the task, or /command such as /review)')
    run.add_argument('--json', action='store_true',
                     help='events as JSON lines on stdout (CI/scripts), at the end {"type": "result", …}')
    _common(run)
    undo = sub.add_parser('undo', help="take back the last task's file changes of a run")
    undo.add_argument('run', nargs='?', default='last', help='name or path of a run or "last" (default: the last run '
                                                             'of the project)')
    undo.add_argument('--repo', default='.', help='the project "last" means (default: the current folder)')
    undo.add_argument('--yes', '-y', action='store_true', help='take back without asking')
    undo.add_argument('--config', help=config_help)
    undo.add_argument('--state-dir', help=state_help)
    chat = sub.add_parser('chat', help='interactive session: follow-up tasks, /undo, /diff, /notes')
    chat.add_argument('task', nargs='?', help='first task (optional)')
    _common(chat)
    res = sub.add_parser('resume', help='continue a stored session (run directory, name or "last")')
    res.add_argument('run', help='name or path of a run or "last" (the newest of the current project, else of all)')
    res.add_argument('task', nargs='?', help='follow-up task; without: continue interactively')
    res.add_argument('--fork', action='store_true', help='branch as a new session (copy; the old one stays unchanged)')
    res.add_argument('--json', action='store_true', help='as with kcode run (only with a follow-up task)')
    _common(res, with_repo=False)
    tui = sub.add_parser('tui', help='full-screen interface (default for "kcode" on a terminal; needs the [tui] extra)')
    _common(tui)
    tui.add_argument('--resume', metavar='RUN', help='continue a stored session in the TUI')
    for name in ('model', 'models'):
        mod = sub.add_parser(name, help='model profiles: list (default), check, use, start, stop, switch' if name == 'model'
                             else 'model profiles with status (= kcode model list)')
        mod.add_argument('action', nargs='?', default='list', choices=['list', 'check', 'use', 'start', 'stop', 'switch'],
                         help='use = remember a profile for the project; start/stop/switch = run the command the profile names')
        mod.add_argument('name', nargs='?', help='profile (check: default the active one)')
        mod.add_argument('--config', help=config_help)
        mod.add_argument('--repo', default='.', help=repo_help)
        mod.add_argument('--state-dir', help=state_help)
        mod.add_argument('--no-check', action='store_true', help='without a reachability check (list/use)')
        mod.add_argument('--yes', '-y', action='store_true',
                         help='run the start/stop/switch command without asking, or force use without acceptance')
    cfg = sub.add_parser('config', help='show the effective configuration, tools and defaults')
    cfg.add_argument('--config', help=config_help)
    cfg.add_argument('--repo', default='.', help=repo_help)
    cfg.add_argument('--profile', help='show it with this model profile')
    cfg.add_argument('--no-check', action='store_true', help='do not check the model endpoint')
    cfg.add_argument('--no-mcp', action='store_true', help='do not start MCP servers (no schema sizes)')
    mcp = sub.add_parser('mcp', help='MCP servers: list, test, add-github, add-from-thv')
    mcp_sub = mcp.add_subparsers(dest='mcp_command', required=True)
    m_list = mcp_sub.add_parser('list', help='show configured servers and running ToolHive servers')
    m_add = mcp_sub.add_parser('add-from-thv', help='add a running ToolHive server to ~/.config/kcode/config.toml')
    m_add.add_argument('workload', help='name from "thv list"')
    m_add.add_argument('--name', help='server name in kcode (default: the workload name)')
    m_add.add_argument('--include', help='only these tools, comma-separated (globs allowed)')
    m_gh = mcp_sub.add_parser('add-github', help='add the official GitHub MCP server (read-only, small tool list)')
    m_gh.add_argument('--via', choices=['auto', 'binary', 'docker', 'thv', 'http'], default='auto',
                      help='github-mcp-server in PATH, Docker image, ToolHive workload or remote HTTP server')
    m_gh.add_argument('--name', default='github', help='server name in kcode (default: github)')
    m_gh.add_argument('--write', action='store_true', help='writing tools too (else --read-only)')
    m_test = mcp_sub.add_parser('test', help='start a server, show tools and schema sizes, optionally one call')
    m_test.add_argument('server', nargs='?', help='only this server')
    m_test.add_argument('--call', metavar='TOOL', help='call a tool of the server (its own name, without mcp__)')
    m_test.add_argument('--args', default='{}', help='arguments as a JSON object')
    for item in (m_list, m_add, m_gh, m_test):
        item.add_argument('--config', help=config_help)
        item.add_argument('--repo', default='.', help=repo_help)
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
    if not task.strip():
        raise ValueError('the task is empty')
    if task.startswith('@') and len(task.split()) == 1:
        try:
            return Path(task[1:]).expanduser().read_text(encoding='utf-8'), None
        except (OSError, ValueError) as err:
            raise ValueError(f'task file {task[1:]} not readable: {getattr(err, "strerror", None) or err}') from None
    if task.startswith('/'):
        from .mentions import expand_with_grants, load_commands
        commands = load_commands(repo)
        found = expand_with_grants(task, commands)
        if found is not None:
            return found
        name = task.split()[0]
        if re.fullmatch(r'/[a-z][\w-]*', name) and not Path(name).exists():  # a typing error would cost a whole run
            near = difflib.get_close_matches(name[1:], commands, 1)
            raise ValueError(f'unknown command {name}' + (f' – did you mean /{near[0]}?' if near else '')
                             + f' (there are: {", ".join("/" + c for c in commands)}). Meant as text? Put a space in front.')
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
            'compactions': result.compactions, 'files': result.files,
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
    endpoint = {'profile': cfg.profile or mp.STANDARD, 'base_url': cfg.base_url, 'model': cfg.model,
                'context_window': cfg.context_window, 'api_key': '***' if cfg.api_key else 'none'}
    if not getattr(args, 'no_check', False):
        active, plist = mp.active(cfg)
        health = mp.check_health(active, plist)
        endpoint['health'] = mp.describe(active, health) + (f' – {health.hint}' if health.hint else '')
    data['_model'] = endpoint
    data['_tools'] = names
    data['_browser'] = ('available: ' if browser_ok else 'hidden: ') + browser_note
    data['_web_search'] = ('available: ' if search_ok else 'hidden: ') + search_note
    data['_web_fetch'] = 'available' if cfg.web else 'hidden: web = false'
    from .github import github_available
    from .permissions import Permissions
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
        print('Configured:' if specs else f'Configured: none ({MCP_DOC_URL})', file=out)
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
        print(f'error: no enabled MCP server{" " + args.server if args.server else ""} configured (kcode mcp list).', file=sys.stderr)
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
    plist = mp.listed(mp.profiles(cfg.models, load_config(args.config, {**over, 'profile': mp.STANDARD},
                                                          repo=repo if in_repo else None)))
    active = cfg.profile or mp.STANDARD
    if not plist:
        print(endpoint_problem(cfg), file=sys.stderr)
        return 0 if args.action == 'list' else 2
    if args.action == 'check' and not args.name:
        args.name = active
    if args.action != 'list' and not args.name:
        print(f'error: kcode model {args.action} needs a profile name ({", ".join(p.name for p in plist)}).',
              file=sys.stderr)
        return 2
    if args.action == 'list':
        for prof in plist:
            mark = '*' if prof.name == active else ' '
            state = '' if args.no_check else ' – ' + mp.describe(prof, mp.check_health(prof, plist))
            print(f'{mark} {prof.name:<22} {prof.model}  ctx {mp.k(prof.context_window)}  {prof.base_url}{state}', file=out)
            if prof.label:
                print(f'    {prof.label}' + (f' · {prof.note}' if prof.note else ''), file=out)
        print(f'Active here: {active} (*). For this project: kcode model use NAME · for one session: --profile NAME · '
              'everywhere: default_model in the configuration', file=out)
        if not any(p.name == active for p in plist):
            print(endpoint_problem(cfg), file=out)
        return 0
    prof = mp.find(plist, args.name)
    if prof is None:
        print(f'error: profile {args.name!r} unknown; configured: {", ".join(p.name for p in plist)}', file=sys.stderr)
        return 2
    if args.action == 'check':
        health = mp.check_health(prof, plist)
        print(f'{prof.title}\n  endpoint {prof.base_url}, model id {prof.model}, '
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
            reason = endpoint_problem(prof)
        elif not args.no_check:
            health = mp.check_health(prof, plist, timeout=1.5)  # short reachability check
            if health.reachable and not mp.blocks_task(prof, health):  # a real request decides, not the list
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
    log = mp.run_service_command(command, cfg.runs_dir().parent / 'services')
    print(f'Started (runs in the background, log: {log}). Status: kcode model check {prof.name}', file=out)
    return 0


def _brief(result: RunResult) -> str:
    """The report as the TUI shows it after a task (summary, changed files, tests, open points); /report shows all."""
    from .tui.transcript import Block, render_block
    block = Block('report', result.report, data={'status': result.status, 'compact': True})
    return ''.join(text for _style, text in render_block(block, False, 80)).rstrip()


def _exit_code(result: Optional[RunResult]) -> int:
    if result is None:
        return 0
    return {'completed': 0, 'completed_with_open_points': 1}.get(result.status, 3)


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
                    stat, new = uncommitted(agent.ws, '--stat')
                    print((stat.strip() or '(no diff of tracked files)') + (('\nnew: ' + ', '.join(new)) if new else ''), file=out)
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
                        print(f'reasoning effort: {agent.effort_label(agent.next_effort)} (/effort LEVEL changes it from the '
                              'next task on)' + effort_hint(agent.cfg), file=out)
                    else:
                        try:
                            agent.set_effort(level)
                            print(f'reasoning effort from the next task on: {agent.effort_label(agent.next_effort)}', file=out)
                        except ValueError as err:
                            print(str(err), file=out)
                elif command == '/undo':
                    plan = agent.undo_plan()
                    print(plan or agent.nothing_to_undo(), file=out)
                    if plan and sys.stdin.isatty() and not _ask_terminal('Take back? [y/N] '):
                        print('Nothing changed.', file=out)
                    elif plan:
                        print(agent.undo().text(), file=out)
                else:
                    near = difflib.get_close_matches(command, CHAT_COMMANDS, 1)
                    print(f'unknown command {command}{f" – did you mean {near[0]}?" if near else ""} (/help lists all)', file=out)
                text = None
                continue
            if text.startswith('@') and len(text.split()) == 1:
                try:
                    text = _task_text(text)
                except ValueError as err:
                    print(f'{err}', file=out)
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


def _stored_runs(cfg) -> list[Path]:
    """The stored sessions, newest first."""
    return sorted((p.parent for p in cfg.runs_dir().glob('*/session.json')),
                  key=lambda p: (p / 'session.json').stat().st_mtime, reverse=True)


def _repo_of(run: Path) -> str:
    try:
        return str(json.loads((run / 'session.json').read_text(encoding='utf-8'))['repo'])
    except (ValueError, KeyError, OSError):
        return ''


def _runs_of(cfg, folder: Path) -> list[Path]:
    """The stored sessions of the project a folder belongs to: the folder itself or its Git repository."""
    top = git(Workspace(folder), 'rev-parse', '--show-toplevel').stdout.strip() if folder.is_dir() else ''
    here = {str(folder.resolve()), top}
    return [run for run in _stored_runs(cfg) if _repo_of(run) in here]


def _find_run(cfg, name: str, here: Optional[Path] = None) -> Path:
    """A run by its name or part of it, or by a path (with "/"); "last" = the newest of the project in ``here``
    (default: the current folder), else of all."""
    runs = cfg.runs_dir()
    if name == 'last':
        found = _runs_of(cfg, here or Path.cwd()) or _stored_runs(cfg)
        if found:
            return found[0]
        raise FileNotFoundError(f'no stored session under {runs}')
    path = Path(name).expanduser()
    if '/' in name and (path / 'session.json').is_file():
        return path
    if (runs / name / 'session.json').is_file():
        return runs / name
    matches = sorted(p for p in runs.glob(f'*{name}*') if (p / 'session.json').is_file())
    if len(matches) == 1:
        return matches[0]
    newest = ', '.join(p.name for p in (matches or _stored_runs(cfg))[:8]) or 'none'
    raise FileNotFoundError(f'run {name!r} {"is ambiguous" if matches else "not found"} under {runs}; '
                            f'{"matching" if matches else "newest"}: {newest}')


def _last_run_of_repo(cfg, repo: Path) -> Path:
    runs = _runs_of(cfg, repo)
    if runs:
        return runs[0]
    newest = next(iter(_stored_runs(cfg)), None)
    raise FileNotFoundError(f'no stored run for {repo}' + (
        f'. The newest run is {newest.name} in {_repo_of(newest)}: kcode undo {newest.name}' if newest else
        f' under {cfg.runs_dir()}'))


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
    stack, undone, stored = data.get('undo') or [], data.get('undone') or [], data.get('checkpoint_dir')
    cp = Checkpoints(Path(data['repo']), Path(stored).parent if stored else cfg.runs_dir().parent / 'checkpoints')
    ws = Workspace(Path(data['repo']), base_commit=data.get('base_commit') or '')
    index = StagedChanges(ws) if git(ws, 'rev-parse', '--is-inside-work-tree').returncode == 0 else None
    entry = entry_to_undo(cp, stack, undone)
    if entry is None:
        print(f'Nothing to take back in {run_dir.name}.', file=sys.stderr)
        return 1
    commit, label = entry[0], entry[1].removeprefix('before ')
    journal = entry[2] if len(entry) > 2 else None
    if journal is None and not commit:
        print(f'take back not possible: no shadow state was stored for {label!r}.', file=sys.stderr)
        return 1
    if wrote_nothing(entry) or (journal is None and not cp.changes_since(commit)):
        print(nothing_to_undo(f'Nothing to take back in {run_dir.name}: {label!r} changed no files ({data["repo"]}).', index, entry))
        return 0
    print(f'run {run_dir.name}, {data["repo"]} – take back the changes of {label!r}:\n{undo_plan(cp, entry, index)}')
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
              'asked about (' + ', '.join(overlaps) + '). Ctrl-C aborts.')
    elif not args.yes:
        ask = confirm or (lambda: _ask_terminal('Take back? [y/N] '))
        if not ask():
            print('Nothing changed.' + ('' if confirm or sys.stdin.isatty() else
                                        ' Taking back needs a yes and there is no terminal to ask: kcode undo --yes.'), file=sys.stderr)
            return 1

    def ask_overlap(rel: str, text: str) -> bool:
        print('Overlap with a later change (not from the run):\n' + text)
        return _ask_terminal('Put this hunk back to the state before the task? The later change in it is lost '
                             'then (stored in the shadow Git). [y/N] ')
    try:
        # --yes takes back the run's own hunks; an overlapping stretch then keeps the later version.
        outcome = undo_entry(cp, entry, f'before kcode undo of {label}',
                             None if args.yes else (confirm_conflicts or ask_overlap), index)
    except (KeyboardInterrupt, EOFError):
        back = cp.way_back(cp.stack[-1][0], [e[0] for e in journal or []]) if cp.stack else ''
        print('\nAborted: take back incomplete; running kcode undo again takes back the rest.'
              + (f' The state before is stored. To get it back:\n  {back}' if back else ''), file=sys.stderr)
        return 130
    if outcome.kept:
        print('Kept (overlap, state of the later change; check by hand): ' + ', '.join(outcome.kept))
    if outcome.ok:
        stack.pop()
        data['undo'], data['undone'] = stack, [outcome.safety, entry] if outcome.back and journal else []
    if outcome.done:
        data['pending_note'] = (data.get('pending_note') or '') + prompt.UNDO_NOTE.format(files=', '.join(outcome.done))
    tmp = path.with_suffix('.json.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
    tmp.replace(path)
    print(outcome.text())
    if not outcome.ok:
        print('Not everything was taken back (see ERROR); the entry stays, and another kcode undo tries the rest.',
              file=sys.stderr)
        return 1
    return 0


def on_end_signals(handler) -> None:
    """The terminal window closed (SIGHUP) or kill (SIGTERM): without a handler the program would be gone at once and
    leave its background processes and the browser running."""
    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, handler)


def _end(signum, _frame) -> None:
    raise SystemExit(128 + signum)


def _interactive() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def _tui(args) -> int:
    if not _interactive():
        print('error: the TUI needs a terminal; without a terminal: kcode run "…" or kcode chat.', file=sys.stderr)
        return 2
    try:
        from .tui.app import run_tui
    except ImportError as err:
        print(f'The TUI needs the [tui] extra ({err}). Install it: {TUI_INSTALL} – or use kcode chat, which works without it.',
              file=sys.stderr)
        return 2
    return run_tui(args)


def _forget_project_modules() -> None:
    """A PYTHONPATH that points into the current folder is meant for the project's commands (they keep it): kcode's
    own later imports never come from the folder it works in."""
    here = Path.cwd()
    for entry in os.environ['PYTHONPATH'].split(os.pathsep) if os.environ.get('PYTHONPATH') else []:
        full = Path(entry).resolve()
        if full.is_relative_to(here):
            sys.path[:] = [p for p in sys.path if Path(p).resolve() != full]


def _trust_path(folder: Path) -> None:
    """Every subcommand looks its own programs up outside the project from the start, also the ones without a session
    (config, undo). A session does it again with the configured folders."""
    here = folder.expanduser().resolve()
    top = next((d for d in (here, *here.parents) if (d / '.git').exists()), here)
    trust_path(top, [Path(raw).expanduser() for raw in SANDBOX_WRITABLE])


def main(argv: list[str] | None = None) -> int:
    if argv is None:  # started as the program
        _forget_project_modules()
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
    _trust_path(Path(getattr(args, 'repo', None) or '.'))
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
    session_profile = None
    try:
        if args.command == 'resume':
            cfg = load_config(args.config, {**_overrides(args), 'profile': None})
            run_dir = _find_run(cfg, args.run)
            stored = json.loads((run_dir / 'session.json').read_text(encoding='utf-8'))
            repo = Path(stored['repo'])
            # a session stored before profiles existed ran on the [kcode] values ('' = standard)
            session_profile = stored.get('profile', '')
        else:
            repo = Path(args.repo).resolve()
        task = grant_text = None
        if args.command == 'run' or args.command == 'resume' and args.task is not None:
            task, grant_text = _task_and_grants(args.task, repo)
    except (ValueError, OSError, KeyError) as err:
        print(f'error: {err}', file=sys.stderr)
        return 2
    try:
        cfg = load_config(args.config, _overrides(args), repo=repo if repo.is_dir() else None, session_profile=session_profile)
    except (ValueError, OSError) as err:
        print(f'config error: {err}', file=sys.stderr)
        return 2
    from .models import preflight
    problem, warning, window = endpoint_problem(cfg), '', cfg.context_window
    if not problem:
        cfg, problem, warning = preflight(cfg)
    if problem:
        print(f'error: {problem}', file=sys.stderr)
        return 2
    if warning:
        print(f'warning: {warning}', file=sys.stderr)
    on_end_signals(_end)
    # Questions go to the human (terminal) unless --non-interactive; "allow everything" (--yes) is the mode,
    # so sudo and ask rules still reach the human.
    approver = approver_for('deny' if cfg.approval == 'deny' else 'ask')
    as_json = getattr(args, 'json', False)
    listener = _json_listener() if as_json else None
    try:
        if args.command == 'resume':
            if args.fork:
                run_dir = fork_run(run_dir, cfg.runs_dir())
                print(f'branched: {run_dir.name} (copy; the old session stays unchanged)', file=sys.stderr)
            agent = Agent.resume(cfg, OpenAIChatModel(cfg), run_dir, approver=approver, log=log,
                                 confirm=confirm_for(cfg.approval), listener=listener)
            count = len(agent.tasks)
            print(f'session resumed: {run_dir} – project {repo}, {count} task{"" if count == 1 else "s"} so far', file=sys.stderr)
        else:
            agent = Agent(cfg, OpenAIChatModel(cfg), args.repo, approver=approver, log=log,
                          confirm=confirm_for(cfg.approval), listener=listener)
    except (RuntimeError, OSError, KeyError, ValueError) as err:
        print(f'error: {err}', file=sys.stderr)
        return 2
    if cfg.context_window != window:
        agent.window_note = warning  # the report names it too
    if args.command == 'chat' or (args.command == 'resume' and not args.task):
        first = args.task if getattr(args, 'task', None) and args.command == 'chat' else None  # chat_loop expands it
        return _exit_code(chat_loop(agent, first))
    result = agent.run(task, grant_text)
    if as_json:
        print(json.dumps(_json_result(agent, result), ensure_ascii=False), flush=True)
    else:
        print(result.report)
    print(f'report: {result.report_path}', file=sys.stderr)
    return _exit_code(result)
