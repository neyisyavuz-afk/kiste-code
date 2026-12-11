"""Command line: ``kch`` (TUI on a terminal), ``kch run``, ``chat``, ``resume``, ``undo``, ``config``,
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
from .config import config_sources, endpoint_problem, global_config_path, load_config
from .instructions import project_instructions
from .mcp import NAME, MCPHub, check_servers, specs_from_config, thv_available, thv_entry, thv_list
from .model import OpenAIChatModel
from .sandbox import approver_for, confirm_for
from .tools import build_registry, changed_files, git
from .web import search_available

CHAT_HELP = """Befehle:
  <text>        Folgeauftrag in derselben Sitzung (Zeile mit \\ am Ende: weiter auf der nächsten Zeile)
  @datei        Auftrag aus einer Datei (@pfad im Text hängt die Datei an)
  /commit /pr /review /init und eigene Befehle aus .kch/commands/*.md, ~/.config/kch/commands/*.md
  /diff         Diff des Arbeitsbaums (--stat; ohne Git: gegen die Schattenkopie)
  /undo         Dateiänderungen des letzten Auftrags zurücknehmen (Schattenkopie, kein git stash)
  /notes        Notizblock des Modells
  /status       Sitzung: Schritte, Kompaktierungen, Prozesse, Browser
  /report       letzten Bericht vollständig zeigen
  /effort       Denkstufe zeigen; /effort STUFE ändert sie ab dem nächsten Auftrag
  /help         diese Hilfe
  /exit         beenden (auch Strg-D); Prozesse und Browser werden beendet
Strg-C während eines Auftrags bricht nur diesen Auftrag ab (laufender Befehl wird beendet)."""


CHAT_COMMANDS = ('/exit', '/quit', '/q', '/help', '/diff', '/notes', '/report', '/status', '/undo', '/effort')


def _common(p: argparse.ArgumentParser, with_repo: bool = True) -> None:
    if with_repo:
        p.add_argument('--repo', default='.', help='Projektordner, mit oder ohne Git (Standard: aktuelles Verzeichnis)')
    p.add_argument('--config', help='TOML-Konfiguration (sonst KCH_CONFIG; dazu ~/.config/kch/config.toml, <repo>/.kch.toml)')
    p.add_argument('--profile', help='Modellprofil ([models.<name>]; sonst KCH_PROFILE, gemerktes Profil, default_model)')
    p.add_argument('--base-url')
    p.add_argument('--model', help='Modell-ID – oder der Name eines Modellprofils')
    p.add_argument('--context-window', type=int)
    p.add_argument('--test-command')
    p.add_argument('--sandbox', choices=['auto', 'bwrap', 'none'])
    p.add_argument('--no-network', action='store_true', help='Shell/Web/Browser nur lokal (Shell-Netz nur mit bwrap aus)')
    p.add_argument('--max-steps', type=int)
    p.add_argument('--effort', metavar='STUFE',
                   help='Denkstufe des Modells für diese Sitzung (off, low, medium, high, xhigh; Standard: Profil bzw. xhigh)')
    p.add_argument('--state-dir')
    p.add_argument('--mode', choices=['ask', 'auto', 'all', 'plan'],
                   help='Berechtigungsmodus: ask = Fragen, auto = Auto-Bearbeiten (Standard), all = Alles erlaubt '
                        '(nur Sperrliste, deny-Regeln und sudo bleiben), plan = nur lesen und planen')
    p.add_argument('--plan', action='store_true', help='= --mode plan')
    p.add_argument('--yes', '-y', action='store_true', help='= --mode all: ohne Rückfrage (außer sudo, deny-Regeln, Sperrliste)')
    p.add_argument('--non-interactive', action='store_true', help='Keine Rückfragen: was fragen würde, wird abgelehnt')
    p.add_argument('--allow', action='append', metavar='ERLAUBNIS',
                   help='Erlaubnis für die Sitzung, z. B. sudo,force-push,commit,outside:/etc/nginx (siehe README)')
    p.add_argument('--browser', choices=['auto', 'on', 'off'])
    p.add_argument('--headful', action='store_true', help='Browserfenster sichtbar (braucht eine Anzeige)')
    p.add_argument('--vision', action='store_true', help='Screenshots dem Modell zeigen (nur für Vision-Modelle)')
    p.add_argument('--quiet', action='store_true')


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog='kch', description='KIste Coding Harness – Coding-Agent für kleine lokale Modelle')
    sub = p.add_subparsers(dest='command', required=True)
    p.add_argument('--version', '-V', action='version', version=f'kch {__version__}')
    run = sub.add_parser('run', help='Aufgabe in einem Projekt bearbeiten')
    run.add_argument('task', help='Auftrag (Text, @datei mit dem Auftrag oder /befehl wie /review)')
    run.add_argument('--json', action='store_true',
                     help='Ereignisse als JSON-Zeilen auf stdout (CI/Skripte), am Ende {"type": "result", …}')
    _common(run)
    undo = sub.add_parser('undo', help='Dateiänderungen des letzten Auftrags eines Laufs zurücknehmen')
    undo.add_argument('run', nargs='?', default='last', help='Laufverzeichnis, dessen Name oder "last" (Standard)')
    undo.add_argument('--repo', default='.', help='Repository, dessen letzter Lauf gemeint ist ("last"; Standard: aktuelles Verzeichnis)')
    undo.add_argument('--yes', '-y', action='store_true', help='ohne Rückfrage zurücknehmen')
    undo.add_argument('--config')
    undo.add_argument('--state-dir')
    chat = sub.add_parser('chat', help='Interaktive Sitzung: Folgeaufträge, /undo, /diff, /notes')
    chat.add_argument('task', nargs='?', help='Erster Auftrag (optional)')
    _common(chat)
    res = sub.add_parser('resume', help='Gespeicherte Sitzung fortsetzen (Laufverzeichnis, Name oder "last")')
    res.add_argument('run', help='Laufverzeichnis, dessen Name oder "last"')
    res.add_argument('task', nargs='?', help='Folgeauftrag; ohne: interaktiv weiter')
    res.add_argument('--fork', action='store_true', help='als neue Sitzung verzweigen (Kopie; die alte bleibt unverändert)')
    res.add_argument('--json', action='store_true', help='wie bei kch run (nur mit Folgeauftrag)')
    _common(res, with_repo=False)
    tui = sub.add_parser('tui', help='Vollbild-Oberfläche (Standard für "kch" im Terminal; braucht das Extra [tui])')
    _common(tui)
    tui.add_argument('--resume', metavar='LAUF', help='gespeicherte Sitzung in der TUI fortsetzen')
    for name in ('model', 'models'):
        mod = sub.add_parser(name, help='Modellprofile: list (Standard), check, use, start' if name == 'model'
                             else 'Modellprofile mit Status zeigen (= kch model list)')
        mod.add_argument('action', nargs='?', default='list', choices=['list', 'check', 'use', 'start', 'stop', 'switch'])
        mod.add_argument('name', nargs='?', help='Profil (check/use/start/stop/switch)')
        mod.add_argument('--config')
        mod.add_argument('--repo', default='.')
        mod.add_argument('--state-dir')
        mod.add_argument('--no-check', action='store_true', help='ohne Erreichbarkeitsprüfung')
        mod.add_argument('--yes', '-y', action='store_true', help='Start-/Stopp-/Wechselbefehl ohne Rückfrage ausführen')
    cfg = sub.add_parser('config', help='Wirksame Konfiguration, Werkzeuge und Vorgaben zeigen')
    cfg.add_argument('--config')
    cfg.add_argument('--repo', default='.')
    cfg.add_argument('--profile')
    cfg.add_argument('--no-check', action='store_true', help='Modell-Endpunkt nicht prüfen')
    cfg.add_argument('--no-mcp', action='store_true', help='MCP-Server nicht starten (keine Schema-Größen)')
    mcp = sub.add_parser('mcp', help='MCP-Server: list, add-from-thv, test')
    mcp_sub = mcp.add_subparsers(dest='mcp_command', required=True)
    m_list = mcp_sub.add_parser('list', help='Konfigurierte Server und laufende ToolHive-Server zeigen')
    m_add = mcp_sub.add_parser('add-from-thv', help='Laufenden ToolHive-Server in ~/.config/kch/config.toml eintragen')
    m_add.add_argument('workload', help='Name aus "thv list"')
    m_add.add_argument('--name', help='Servername in kch (Standard: Name des Workloads)')
    m_add.add_argument('--include', help='Nur diese Werkzeuge, mit Komma getrennt (Globs erlaubt)')
    m_gh = mcp_sub.add_parser('add-github', help='Offiziellen GitHub-MCP-Server (nur lesend, kleine Werkzeugliste) eintragen')
    m_gh.add_argument('--via', choices=['auto', 'binary', 'docker', 'thv', 'http'], default='auto',
                      help='github-mcp-server im PATH, Docker-Image, ToolHive-Workload oder entfernter HTTP-Server')
    m_gh.add_argument('--name', default='github')
    m_gh.add_argument('--write', action='store_true', help='auch schreibende Werkzeuge (sonst --read-only)')
    m_test = mcp_sub.add_parser('test', help='Server starten, Werkzeuge und Schema-Größen zeigen, optional ein Aufruf')
    m_test.add_argument('server', nargs='?', help='nur dieser Server')
    m_test.add_argument('--call', metavar='WERKZEUG', help='Werkzeug des Servers aufrufen (eigener Name, ohne mcp__)')
    m_test.add_argument('--args', default='{}', help='Argumente als JSON-Objekt')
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
    """The task – a file (only ``@datei``), a slash command template (``/review …``) or the text itself
    (``@pfad`` inside a text attaches that file, see kch/mentions.py) – and the text that counts for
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
    data['_quellen'] = [str(p) for p in config_sources(args.config, repo)]
    from . import models as mp
    plist = mp.profiles(cfg.models, load_config(args.config, {'profile': mp.STANDARD},
                                                 repo=repo if repo.is_dir() else None))
    active = mp.find(plist, cfg.profile)
    endpoint = {'profil': cfg.profile or mp.STANDARD, 'base_url': cfg.base_url, 'model': cfg.model,
                'context_window': cfg.context_window, 'api_key': '***' if cfg.api_key else 'keiner'}
    if active is not None and not getattr(args, 'no_check', False):
        probe = mp.Profile(**{**vars(active), 'base_url': cfg.base_url, 'model': cfg.model,
                              'context_window': cfg.context_window, 'api_key': cfg.api_key, 'headers': cfg.headers})
        health = mp.check_health(probe, plist)
        endpoint['health'] = mp.describe(probe, health) + (f' – {health.hint}' if health.hint else '')
    data['_modell'] = endpoint
    data['_werkzeuge'] = names
    data['_browser'] = ('verfügbar: ' if browser_ok else 'ausgeblendet: ') + browser_note
    data['_web_search'] = ('verfügbar: ' if search_ok else 'ausgeblendet: ') + search_note
    data['_web_fetch'] = 'verfügbar' if cfg.web else 'ausgeblendet: web = false'
    from .github import github_available
    from .permissions import Permissions
    from .sandbox import Workspace
    gh_ok, gh_note = github_available(cfg, repo, git(Workspace(repo), 'rev-parse', '--is-inside-work-tree').returncode != 0)
    data['_github'] = ('verfügbar: ' if gh_ok else 'ausgeblendet: ') + gh_note
    data['_berechtigungen'] = Permissions.from_config(cfg, repo).describe()
    data['_vorgaben'] = used or 'keine (.kch.md, AGENTS.md, CLAUDE.md, .cursorrules, ~/.config/kch/instructions.md)'
    notes: list = []
    specs = [s for s in specs_from_config(cfg, notes) if s.enabled]
    if specs and not getattr(args, 'no_mcp', False):
        # schema sizes need the real tool lists; a display command never starts a ToolHive container
        hub = MCPHub(specs, notes=notes, cwd=str(repo), start_thv=False).start()
        try:
            data['_werkzeuge'] = names + [t.wire for t in hub.tools]
            data['_mcp'] = {'werkzeuge': hub.report(), 'hinweise': hub.notes,
                            'schema_tokens_ca_gesamt': sum(t.schema_chars for t in hub.tools) // 3}
        finally:
            hub.close()
    elif specs:
        data['_mcp'] = 'nicht gestartet (--no-mcp): ' + ', '.join(s.name for s in specs)
    print(json.dumps(data, indent=2, ensure_ascii=False))
    return 0


def _mcp_config(args):
    repo = Path(args.repo).resolve()
    return load_config(args.config, repo=repo if repo.is_dir() else None)


def mcp_command(args, out=None) -> int:
    """kch mcp list | add-from-thv | test."""
    out = out or sys.stdout
    if args.mcp_command == 'add-from-thv':
        workload = next((w for w in thv_list(all_=True) if w.get('name') == args.workload), None)
        if workload is None:
            known = ', '.join(str(w.get('name')) for w in thv_list(all_=True)) or 'keine'
            print(f'Fehler: ToolHive-Server {args.workload!r} nicht gefunden (thv list --all: {known}).', file=sys.stderr)
            return 2
        name = args.name or args.workload
        if not NAME.match(name):
            print(f'Fehler: Servername {name!r}: erlaubt sind Buchstaben, Ziffern, _ und - (--name wählen).', file=sys.stderr)
            return 2
        entry = thv_entry(workload)
        if args.include:
            entry['tools'] = {'include': [p.strip() for p in args.include.split(',') if p.strip()]}
        path = Path(args.config).expanduser() if args.config else global_config_path()
        text = path.read_text(encoding='utf-8') if path.is_file() else ''
        import tomllib
        data = tomllib.loads(text) if text else {}
        nested = 'kch' in data or not text
        table = data.get('kch', {}) if nested else data
        if name in (table.get('mcp_servers') or {}):
            print(f'Fehler: mcp_servers.{name} gibt es schon in {path}; anderen --name wählen.', file=sys.stderr)
            return 2
        lines = [f'[{"kch." if nested else ""}mcp_servers.{name}]', f'thv = {json.dumps(entry["thv"])}']
        if 'transport' in entry:
            lines.append(f'transport = {json.dumps(entry["transport"])}')
        if 'tools' in entry:
            lines.append(f'tools = {{ include = {json.dumps(entry["tools"]["include"])} }}')
        new = text + ('' if not text or text.endswith('\n') else '\n') + ('\n' if text else '') + '\n'.join(lines) + '\n'
        try:
            parsed = tomllib.loads(new)  # checked before anything is written
            check_servers((parsed.get('kch', parsed) if nested else parsed).get('mcp_servers') or {}, str(path))
        except (ValueError, tomllib.TOMLDecodeError) as err:
            print(f'Fehler: Eintrag passt nicht in {path} ({err}); nichts geschrieben. Bitte von Hand eintragen:\n'
                  + '\n'.join(lines), file=sys.stderr)
            return 2
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + '.kch-tmp')
        tmp.write_text(new, encoding='utf-8')
        tmp.replace(path)
        print(f'Eingetragen in {path}: mcp_servers.{name} (ToolHive {args.workload}). Prüfen: kch mcp test {name}', file=out)
        return 0
    if args.mcp_command == 'add-github':
        return _add_github(args, out)
    cfg = _mcp_config(args)
    notes: list = []
    specs = specs_from_config(cfg, notes)
    repo = str(Path(args.repo).resolve())
    if args.mcp_command == 'list':
        print('Konfiguriert:' if specs else 'Konfiguriert: keine (siehe docs/mcp.md)', file=out)
        for note in notes:
            print(f'  Hinweis: {note}', file=out)
        for s in specs:
            raw = cfg.mcp_servers.get(s.name) or {}  # as written: ${VAR} is never shown filled in
            where = (f'ToolHive {s.thv}' if s.thv else
                     (raw.get('url') or ' '.join([str(raw.get('command') or ''), *map(str, raw.get('args') or [])])
                      or '(aus Hermes)'))
            tools = (f' nur {", ".join(sorted(s.include))}' if s.include else '') + \
                    (f' ohne {", ".join(sorted(s.exclude))}' if s.exclude else '')
            print(f'  {s.name}: {s.kind}, {where}{"" if s.enabled else " (aus)"}{tools}', file=out)
        if thv_available():
            known = {s.thv for s in specs if s.thv}
            running = [w for w in thv_list() if w.get('name') not in known]
            print('ToolHive (laufend, nicht eingetragen):' + ('' if running else ' keine'), file=out)
            for w in running:
                print(f'  {w.get("name")}: {w.get("url")} – kch mcp add-from-thv {w.get("name")}', file=out)
        else:
            print('ToolHive: thv nicht installiert', file=out)
        return 0
    chosen = [s for s in specs if s.enabled and (not args.server or s.name == args.server)]
    if not chosen:
        print(f'Fehler: kein (eingeschalteter) MCP-Server {args.server or ""} konfiguriert.', file=sys.stderr)
        return 2
    import tempfile
    log = Path(tempfile.gettempdir()) / f'kch-mcp-test-{os.getpid()}.log'
    hub = MCPHub(chosen, log_path=log, notes=notes, cwd=repo).start()
    try:
        for note in hub.notes:
            print(f'Hinweis: {note}', file=out)
        for item in hub.report():
            print(f'  {item["werkzeug"]}: Schema {item["schema_zeichen"]} Zeichen ≈ {item["schema_tokens_ca"]} Tokens', file=out)
        print(f'Zusammen ≈ {sum(t.schema_chars for t in hub.tools) // 3} Tokens im Systemteil jedes Requests.', file=out)
        if hub.notes:
            print(f'Ausgabe der Server: {log}', file=out)
        if args.call:
            if len(chosen) > 1:
                print('Fehler: --call braucht einen Server (kch mcp test <server> --call …).', file=sys.stderr)
                return 2
            server = chosen[0].name
            if not any(t.server == server and t.name == args.call for t in hub.tools):
                print(f'Fehler: {args.call!r} ist kein freigegebenes Werkzeug von {server} (tools.include/exclude).',
                      file=sys.stderr)
                return 2
            try:
                print(hub.call(server, args.call, json.loads(args.args)), file=out)
            except (RuntimeError, ValueError) as err:
                print(f'Fehler: {err}', file=sys.stderr)
                return 1
        connected = {t.server for t in hub.tools} | {n for n, s in hub.servers.items() if s.session is not None}
        return 0 if all(s.name in connected for s in chosen) else 1
    finally:
        hub.close()


# Read tools of the official GitHub MCP server that a coding agent needs (the full schema is large).
GITHUB_MCP_TOOLS = ['get_issue', 'list_issues', 'search_issues', 'get_pull_request*', 'list_pull_requests',
                    'search_code', 'list_workflow_runs', 'get_workflow_run*', 'get_job_logs', 'list_commits']


def _add_github(args, out) -> int:
    """kch mcp add-github: the official github-mcp-server as an entry of the user's config (token only as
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
        print(f'Fehler: Servername {name!r}: erlaubt sind Buchstaben, Ziffern, _ und -.', file=sys.stderr)
        return 2
    lines = [f'[kch.mcp_servers.{name}]']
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
    if name in ((data.get('kch') or data).get('mcp_servers') or {}):
        print(f'Fehler: mcp_servers.{name} gibt es schon in {path}; anderen --name wählen.', file=sys.stderr)
        return 2
    if text and 'kch' not in data:
        lines[0] = f'[mcp_servers.{name}]'
    new = text + ('' if not text or text.endswith('\n') else '\n') + ('\n' if text else '') + '\n'.join(lines) + '\n'
    parsed = tomllib.loads(new)
    check_servers((parsed.get('kch') or parsed).get('mcp_servers') or {}, str(path))
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + '.kch-tmp')
    tmp.write_text(new, encoding='utf-8')
    tmp.replace(path)
    print(f'Eingetragen in {path}: mcp_servers.{name} ({via}{", nur lesend" if not args.write else ""}). Token nur aus der '
          f'Umgebung: export GITHUB_PERSONAL_ACCESS_TOKEN=… (nie in die Datei). Prüfen: kch mcp test {name}', file=out)
    return 0


def model_command(args, out=None, ask=None) -> int:
    """kch model list | check NAME | use NAME | start/stop/switch NAME."""
    from . import models as mp
    out = out or sys.stdout
    repo = Path(args.repo).resolve()
    in_repo = repo.is_dir()
    over = {'state_dir': args.state_dir}
    cfg = load_config(args.config, over, repo=repo if in_repo else None)
    plist = mp.profiles(cfg.models, load_config(args.config, {**over, 'profile': mp.STANDARD},
                                                 repo=repo if in_repo else None))
    if args.action != 'list' and not args.name:
        print(f'Fehler: kch model {args.action} braucht einen Profilnamen ({", ".join(p.name for p in plist)}).',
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
        print(f'Aktiv: {active} (* ; wählen: kch model use NAME, --profile NAME, KCH_PROFILE, /model in der TUI)',
              file=out)
        return 0
    prof = mp.find(plist, args.name)
    if prof is None:
        print(f'Fehler: Profil {args.name!r} unbekannt; konfiguriert: {", ".join(p.name for p in plist)}', file=sys.stderr)
        return 2
    if args.action == 'check':
        health = mp.check_health(prof, plist)
        print(f'{prof.name}: {prof.label}\n  Endpoint {prof.base_url}, Modell-ID {prof.model}, '
              f'Kontext {prof.context_window}', file=out)
        print(f'  Status: {mp.describe(prof, health)}', file=out)
        if health.served:
            print(f'  Angebotene IDs: {", ".join(health.served)}', file=out)
        if health.hint:
            print(f'  Vorschlag: {health.hint}', file=out)
        return 0 if health.usable else 1
    if args.action == 'use':
        if not in_repo:
            print(f'Fehler: {repo} ist kein Ordner (--repo); global wählt default_model in der Konfiguration.',
                  file=sys.stderr)
            return 2
        mp.remember_profile(cfg.runs_dir(), repo, prof.name)
        print(f'Profil {prof.name} für {repo} gemerkt (neue Sitzungen; laufende Sitzungen behalten ihr Modell).',
              file=out)
        return 0
    command = getattr(prof, args.action)
    if not command:
        print(f'Fehler: Profil {prof.name} hat keinen {args.action}-Befehl. ' + mp.start_hint(prof), file=sys.stderr)
        return 2
    print(f'{args.action} für {prof.name}: {command}', file=out)
    if not args.yes:
        confirm = ask or (lambda: _ask_terminal('Ausführen? [j/N] '))
        if not confirm():
            print('Nichts ausgeführt (ohne Terminal: --yes).', file=sys.stderr)
            return 1
    log = mp.run_service_command(command, cfg.runs_dir().parent / 'dienste')
    print(f'Gestartet (läuft im Hintergrund, Log: {log}). Status: kch model check {prof.name}', file=out)
    return 0


def _brief(result: RunResult) -> str:
    """Chat view of a report: everything before the notepad section."""
    text = result.report.split('\n## Notizblock', 1)[0].rstrip()
    return f'{text}\n\nBericht: {result.report_path}'


def _exit_code(result: Optional[RunResult]) -> int:
    if result is None:
        return 0
    return {'abgeschlossen': 0, 'abgeschlossen_mit_offenen_punkten': 1}.get(result.status, 3)


def _read_input(prompt_text: str = 'kch> ') -> Optional[str]:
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
            print('\n(Eingabe verworfen – /exit oder Strg-D beendet)')
            return ''
        if line.endswith('\\'):
            lines.append(line[:-1])
            continue
        lines.append(line)
        return '\n'.join(lines)


def chat_loop(agent: Agent, first: Optional[str], out=sys.stdout, reader=_read_input) -> Optional[RunResult]:
    last: Optional[RunResult] = None
    print(f'kch chat – {agent.ws.repo} – Lauf {agent.run_dir.name}. /help für Befehle.', file=out)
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
                    print((stat or '(kein Diff versionierter Dateien)') + (('\nneu: ' + ', '.join(new)) if new else ''), file=out)
                elif command == '/notes':
                    print(agent.notepad.render(), file=out)
                elif command == '/report':
                    print(last.report if last else '(noch kein Bericht)', file=out)
                elif command == '/status':
                    procs = ', '.join(f'{p.ident} {p.state()}' for p in agent.ctx.procs.procs.values()) or 'keine'
                    browser = 'offen' if agent.ctx.browser is not None and agent.ctx.browser.running else 'zu'
                    print(f'Aufträge {len(agent.tasks)}, Modellschritte {agent.facts.step}, Kompaktierungen '
                          f'{agent.facts.compactions}, Prozesse: {procs}, Browser: {browser}, '
                          f'Erlaubnisse: {", ".join(agent.shell.grants) or "keine"}, Lauf: {agent.run_dir}', file=out)
                elif command == '/effort':
                    level = text.split()[1] if len(text.split()) > 1 else ''
                    if not level:
                        print(f'Denkstufe: {agent.effort_label(agent.next_effort)} (/effort STUFE ändert sie ab dem nächsten Auftrag)', file=out)
                    else:
                        try:
                            agent.set_effort(level)
                            print(f'Denkstufe ab dem nächsten Auftrag: {agent.effort_label(agent.next_effort)}', file=out)
                        except ValueError as err:
                            print(str(err), file=out)
                elif command == '/undo':
                    label, done = agent.undo()
                    if not label:
                        print('Nichts zurückzunehmen (kein Auftrag in dieser Sitzung).', file=out)
                    else:
                        print(f'Zurückgenommen ({label}): ' + (', '.join(done) or 'keine Dateiänderungen'), file=out)
                else:
                    print(f'Unbekannter Befehl {command!r}. /help zeigt die Befehle.', file=out)
                text = None
                continue
            if text.startswith('@') and len(text.split()) == 1:
                try:
                    text = _task_text(text)
                except OSError as err:
                    print(f'Datei nicht lesbar: {err}', file=out)
                    text = None
                    continue
            last = agent.ask(text, grant_text)
            print(_brief(last), file=out)
            text = None
    except KeyboardInterrupt:
        print('\nAbgebrochen (Strg-C).', file=out)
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
        raise FileNotFoundError(f'keine gespeicherte Sitzung unter {runs}')
    if (runs / name / 'session.json').is_file():
        return runs / name
    matches = sorted(p for p in runs.glob(f'*{name}*') if (p / 'session.json').is_file())
    if len(matches) == 1:
        return matches[0]
    shown = ', '.join(p.name for p in matches[:10]) or 'keine'
    raise FileNotFoundError(f'Lauf {name!r} nicht eindeutig/gefunden unter {runs}; passend: {shown}')


def _last_run_of_repo(cfg, repo: Path) -> Path:
    runs = sorted((p for p in cfg.runs_dir().glob('*') if (p / 'session.json').is_file()),
                  key=lambda p: (p / 'session.json').stat().st_mtime, reverse=True)
    for run in runs:
        try:
            if Path(json.loads((run / 'session.json').read_text(encoding='utf-8'))['repo']) == repo:
                return run
        except (ValueError, KeyError, OSError):
            continue
    raise FileNotFoundError(f'kein gespeicherter Lauf für {repo} unter {cfg.runs_dir()}')


def _ask_terminal(question: str) -> bool:
    return sys.stdin.isatty() and input(question).strip().lower() in ('j', 'ja', 'y', 'yes')


def undo_run(args, confirm=None, confirm_conflicts=None) -> int:
    """``kch undo``: takes back what the last task of a stored run wrote, hunk by hunk. Changes of
    others to the same files (a human edit during or after the run) stay; a stretch where both
    overlap is asked about separately (with --yes: the later version stays and is named). The
    current state is saved first, so nothing is lost."""
    cfg = load_config(args.config, {'state_dir': args.state_dir})
    run_dir = (_last_run_of_repo(cfg, Path(args.repo).resolve()) if args.run == 'last' else _find_run(cfg, args.run))
    path = run_dir / 'session.json'
    data = json.loads(path.read_text(encoding='utf-8'))
    stack = data.get('undo') or []
    if not stack:
        print(f'Nichts zurückzunehmen in {run_dir.name}.', file=sys.stderr)
        return 1
    entry = stack[-1]
    commit, label = entry[0], entry[1]
    journal = entry[2] if len(entry) > 2 else None
    stored = data.get('checkpoint_dir')
    cp = Checkpoints(Path(data['repo']), Path(stored).parent if stored else cfg.runs_dir().parent / 'checkpoints')
    if journal is None and not commit:
        print(f'Rücknahme nicht möglich: für {label!r} wurde kein Schattenstand gespeichert.', file=sys.stderr)
        return 1
    changes = cp.changes_since(commit) if commit else []
    if journal is None:  # session of an older version: whole files back to the snapshot
        if not changes:
            print(f'Keine Dateiänderungen seit {label!r} in {data["repo"]}.')
            return 0
        print(f'Lauf {run_dir.name}, {data["repo"]} – zurück auf den Stand {label!r}:')
        for status, rel in changes:
            print(f'  {"entfernen" if status == "A" else "wiederherstellen"}: {rel}')
        print('Achtung: auch spätere Änderungen an diesen Dateien (vom Menschen oder anderen Läufen) gehen zurück.')
    else:
        written = list(dict.fromkeys(e[0] for e in journal))
        gaps = (entry[3] or {}).get('gaps') if len(entry) > 3 and isinstance(entry[3], dict) else []
        if not written and not gaps:
            print(f'Der Auftrag {label!r} hat keine Dateien geschrieben ({data["repo"]}).')
            return 0
        print(f'Lauf {run_dir.name}, {data["repo"]} – Änderungen des Auftrags {label!r} zurücknehmen:')
        for rel in written:
            print(f'  zurücknehmen: {rel}')
        others = [rel for _, rel in changes if rel not in written]
        if others:
            print('  bleibt (nicht vom Lauf geschrieben): ' + ', '.join(others))
        print('Nur die Stellen des Laufs gehen zurück; Änderungen anderer an diesen Dateien bleiben. Überschneidet sich '
              'eine Stelle mit einer späteren Änderung, fragt kch einzeln (mit --yes: spätere Änderung bleibt).')
    # One confirmation: without an overlap one question for all of the above; with overlaps only one
    # question per overlapping stretch (everything else of the run goes back without asking).
    overlaps = cp.overlaps(journal) if journal is not None and not args.yes else []
    if overlaps:
        if confirm_conflicts is None and not sys.stdin.isatty():
            print('Nichts geändert: Überschneidung mit einer späteren Änderung bei ' + ', '.join(overlaps)
                  + '. Die Rückfrage dazu braucht ein Terminal: kch undo im Terminal ausführen (fragt je Stelle) '
                  'oder kch undo --yes (diese Stellen bleiben im späteren Stand, alles andere geht zurück).',
                  file=sys.stderr)
            return 1
        print('Alles oben Genannte geht ohne weitere Frage zurück; gefragt wird nur je Überschneidung mit einer '
              'späteren Änderung (u. a. ' + ', '.join(overlaps) + '). Strg-C bricht ab; der Stand davor ist gesichert.')
    elif not args.yes:
        ask = confirm or (lambda: _ask_terminal('Zurücknehmen? [j/N] '))
        if not ask():
            print('Nichts geändert (ohne Terminal: --yes).', file=sys.stderr)
            return 1
    safety = cp.snapshot(f'vor kch undo von {label}')

    def ask_overlap(rel: str, text: str) -> bool:
        print('Überschneidung mit einer späteren Änderung (nicht vom Lauf):\n' + text)
        return _ask_terminal('Diese Stelle auf den Stand vor dem Auftrag setzen? Die spätere Änderung darin geht '
                             'dabei verloren (gesichert im Schatten-Git). [j/N] ')
    from .checkpoints import undo_entry
    try:
        # --yes takes back the run's own hunks; an overlapping stretch then keeps the later version.
        outcome = undo_entry(cp, entry, None if args.yes else (confirm_conflicts or ask_overlap))
    except (KeyboardInterrupt, EOFError):
        print(f'\nAbgebrochen: Rücknahme unvollständig. Stand vor kch undo gesichert (Schatten-Git {cp.git_dir}, '
              f'Commit {safety[:12]}); kch undo erneut aufrufen nimmt den Rest zurück.', file=sys.stderr)
        return 130
    if outcome.kept:
        print('Behalten (Überschneidung, Stand der späteren Änderung; von Hand prüfen): ' + ', '.join(outcome.kept))
    if outcome.ok:
        stack.pop()
        data['undo'] = stack
    if outcome.done:
        data['pending_note'] = prompt.UNDO_NOTE.format(files=', '.join(outcome.done))
    tmp = path.with_suffix('.json.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
    tmp.replace(path)
    print(f'Zurückgenommen: {", ".join(outcome.lines()) or "nichts"}')
    print(f'Stand vor der Rücknahme gesichert (Schatten-Git {cp.git_dir}, Commit {safety[:12]}).')
    if not outcome.ok:
        print('Nicht alles zurückgenommen (siehe FEHLER); der Eintrag bleibt, kch undo erneut versucht den Rest.',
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
        return f'Profil {cfg.profile}: {mp.describe(probe, health)}' + (f' – {health.hint}' if health.hint else '')
    return ''


def _interactive() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def _tui(args) -> int:
    if not _interactive():
        print('Fehler: die TUI braucht ein Terminal; ohne Terminal: kch run "…" oder kch chat.', file=sys.stderr)
        return 2
    try:
        from .tui.app import run_tui
    except ImportError as err:
        print(f'Die TUI braucht das Extra [tui] ({err}): pip install -e ".[tui]" – '
              'die klassische REPL geht ohne: kch chat (oder kch --cli).', file=sys.stderr)
        return 2
    return run_tui(args)


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] in (['--version'], ['-V']):
        print(f'kch {__version__}')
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
        argv = ['tui' if _interactive() else 'chat', *argv]  # kch --profile X / --repo P
    args = _parser().parse_args(argv)
    if args.command == 'tui':
        return _tui(args)
    if args.command in ('model', 'models'):
        try:
            return model_command(args)
        except (ValueError, OSError) as err:
            print(f'Fehler: {err}', file=sys.stderr)
            return 2
    if args.command == 'undo':
        try:
            return undo_run(args)
        except (ValueError, OSError, RuntimeError, KeyError) as err:
            print(f'Fehler: {err}', file=sys.stderr)
            return 2
    if args.command == 'mcp':
        try:
            return mcp_command(args)
        except (ValueError, OSError) as err:
            print(f'Fehler: {err}', file=sys.stderr)
            return 2
    if args.command == 'config':
        try:
            return show_config(args)
        except (ValueError, OSError) as err:
            print(f'Konfigurationsfehler: {err}', file=sys.stderr)
            return 2
    log = None if args.quiet else sys.stderr
    try:
        if args.command == 'resume':
            cfg = load_config(args.config, {**_overrides(args), 'profile': None})
            run_dir = _find_run(cfg, args.run)
            if args.fork:
                run_dir = fork_run(run_dir, cfg.runs_dir())
                print(f'Verzweigt: {run_dir.name} (Kopie; die alte Sitzung bleibt unverändert)', file=sys.stderr)
            stored = json.loads((run_dir / 'session.json').read_text(encoding='utf-8'))
            repo = stored['repo']
            # a session stored before profiles existed ran on the [kch] values ('' = standard)
            cfg = load_config(args.config, _overrides(args), repo=repo, session_profile=stored.get('profile', ''))
        else:
            repo = Path(args.repo).resolve()
            cfg = load_config(args.config, _overrides(args), repo=repo if repo.is_dir() else None)
    except (ValueError, OSError) as err:
        print(f'Konfigurationsfehler: {err}', file=sys.stderr)
        return 2
    problem = endpoint_problem(cfg) or _checkpoint_problem(cfg)
    if problem:
        print(f'Fehler: {problem}', file=sys.stderr)
        return 2
    # Questions go to the human (terminal) unless --non-interactive; "Alles erlaubt" (--yes) is the mode,
    # so sudo and ask rules still reach the human.
    approver = approver_for('deny' if cfg.approval == 'deny' else 'ask')
    as_json = getattr(args, 'json', False)
    listener = _json_listener() if as_json else None
    try:
        if args.command == 'resume':
            agent = Agent.resume(cfg, OpenAIChatModel(cfg), run_dir, approver=approver, log=log,
                                 confirm=confirm_for(cfg.approval), listener=listener)
            print(f'Sitzung fortgesetzt: {run_dir} ({len(agent.tasks)} Aufträge bisher)', file=sys.stderr)
        else:
            agent = Agent(cfg, OpenAIChatModel(cfg), args.repo, approver=approver, log=log,
                          confirm=confirm_for(cfg.approval), listener=listener)
    except (RuntimeError, OSError, KeyError, ValueError) as err:
        print(f'Fehler: {err}', file=sys.stderr)
        return 2
    if args.command == 'chat' or (args.command == 'resume' and not args.task):
        first = args.task if getattr(args, 'task', None) and args.command == 'chat' else None  # chat_loop expands it
        return _exit_code(chat_loop(agent, first))
    result = agent.run(*_task_and_grants(args.task, agent.ws.repo))
    if as_json:
        print(json.dumps(_json_result(agent, result), ensure_ascii=False), flush=True)
    else:
        print(result.report)
    print(f'Bericht: {result.report_path}', file=sys.stderr)
    return _exit_code(result)
