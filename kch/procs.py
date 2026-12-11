"""Background processes of a run (dev servers, watchers): start, read logs, stop.

* A process runs like a shell command (same risk check, same sandbox), in its own session so
  its whole process group can be ended; output goes to ``procs/P<n>.log`` in the run directory.
* Only processes this run started are known by id (``P1``, ``P2`` …) and only their exact
  process group is signalled – never a name pattern (no pkill/killall).
* ``wait_for`` waits until a log line matches a regex or a TCP port accepts connections, so the
  model does not have to poll with sleep.
* At the end of the run (or chat session) every process still running is stopped.
* A shell/run_tests command still running after ``shell_background_s`` is adopted as such a process
  (``adopt``): it keeps running, its output keeps streaming to its shell log, and the model gets the
  control back with the id – no fixed kill timeout, and no hang blocks the model.
"""
from __future__ import annotations

import os
import re
import signal
import socket
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from .sandbox import child_env
from .storage import page_lines
from .tools import ToolContext, ToolError


@dataclass
class Proc:
    ident: str
    command: str
    popen: subprocess.Popen
    log: Path
    started: float

    def state(self) -> str:
        code = self.popen.poll()
        if code is None:
            return 'läuft'
        if ProcessManager.group_alive(self):
            return f'Startprozess beendet (exit {code}), Kindprozesse laufen noch'
        return f'beendet (exit {code})'


class ProcessManager:
    def __init__(self, shell, run_dir: Path):
        self.shell = shell
        self.dir = Path(run_dir) / 'procs'
        self.procs: dict[str, Proc] = {}
        self.on_adopt = None  # the agent's note (trace + terminal) when a command is handed over
        # Ids continue after a resume (old logs stay readable, nothing is overwritten).
        self.offset = len(list(self.dir.glob('P*.log'))) if self.dir.is_dir() else 0

    def start(self, command: str, cwd: Optional[str] = None) -> Proc:
        """Start exactly the checked command (the working directory is bound apart, not prepended to it), with the
        approval the check gave it."""
        self.dir.mkdir(parents=True, exist_ok=True)
        ident = self._next_ident()
        log = self.dir / f'{ident}.log'
        argv = self.shell.argv_for(command, approved=command in self.shell.approved, cwd=cwd)
        env = child_env(PYTHONUNBUFFERED='1', BROWSER='none', CI='1')
        with log.open('wb') as fh:
            popen = subprocess.Popen(argv, cwd=self.shell.ws.repo / (cwd or '.'), stdout=fh, stderr=subprocess.STDOUT,
                                     stdin=subprocess.DEVNULL, env=env, start_new_session=True)
        proc = Proc(ident, command, popen, log, time.time())
        self.procs[ident] = proc
        return proc

    def _next_ident(self) -> str:
        return f'P{self.offset + len(self.procs) + 1}'

    def adopt(self, command: str, popen: subprocess.Popen, log: Path, seconds: float) -> Proc:
        """A shell command still running at the handover time becomes a background process: the same process
        group (own session), its log is the shell log it already streams to (``procs/P<n>.log`` links to it)."""
        self.dir.mkdir(parents=True, exist_ok=True)
        ident = self._next_ident()
        try:
            (self.dir / f'{ident}.log').symlink_to(Path(log).resolve())
        except OSError:
            pass  # only the id counting after a resume uses the link
        proc = Proc(ident, command, popen, Path(log), time.time() - seconds)
        self.procs[ident] = proc
        if self.on_adopt is not None:
            try:
                self.on_adopt(proc, seconds)
            except Exception:  # a display problem never changes the result
                pass
        return proc

    def get(self, ident: str) -> Proc:
        proc = self.procs.get(ident.strip().upper())
        if proc is None:
            known = ', '.join(f'{p.ident} ({p.state()}: {p.command[:40]})' for p in self.procs.values()) or 'keine'
            raise ToolError(f'Prozess {ident!r} unbekannt; vorhanden: {known}')
        return proc

    @staticmethod
    def group_alive(proc: Proc) -> bool:
        """The process group may outlive its leader (a server forked into the background)."""
        try:
            os.killpg(proc.popen.pid, 0)
            return True
        except (ProcessLookupError, PermissionError):
            return False

    def stop(self, proc: Proc, grace_s: float = 5.0) -> str:
        pgid = proc.popen.pid  # start_new_session: pid == pgid of exactly this process group
        for sig, wait in ((signal.SIGTERM, grace_s), (signal.SIGKILL, 5.0)):
            if not self.group_alive(proc):
                break
            try:
                os.killpg(pgid, sig)
            except ProcessLookupError:
                break
            deadline = time.monotonic() + wait
            while time.monotonic() < deadline and self.group_alive(proc):
                try:
                    proc.popen.wait(0.1)
                except subprocess.TimeoutExpired:
                    pass
        try:
            proc.popen.wait(1)
        except subprocess.TimeoutExpired:
            pass
        return proc.state()

    def stop_all(self) -> list[str]:
        return [f'{p.ident}: {self.stop(p)}' for p in self.procs.values()
                if p.popen.poll() is None or self.group_alive(p)]

    def read_log(self, proc: Proc) -> str:
        if not proc.log.exists():
            return ''
        from .sandbox import _LEFTOVER  # the sandbox wrapper's marker at the end of a handed-over command
        return proc.log.read_bytes().decode('utf-8', 'replace').replace(_LEFTOVER + '\n', '').replace(_LEFTOVER, '')


def _q(text: str) -> str:
    import shlex
    return shlex.quote(text)


def _port_open(port: int, host: str = '127.0.0.1') -> bool:
    with socket.socket() as sock:
        sock.settimeout(0.3)
        return sock.connect_ex((host, port)) == 0


def _port_spec(spec: str) -> Optional[int]:
    m = re.fullmatch(r'(?:port:)?(\d{2,5})', spec.strip())
    return int(m.group(1)) if m else None


def wait_until(mgr: ProcessManager, proc: Proc, spec: str, timeout_s: float) -> str:
    """``port:<n>``, ``exit`` (the process ends) or a regex over the log; returns a short status line."""
    spec = spec.strip()
    port = None
    m = re.fullmatch(r'(?:port:)?(\d{2,5})', spec)
    if spec.lower() == 'exit':
        rx = None
    elif m:
        port = int(m.group(1))
        rx = None
    else:
        try:
            rx = re.compile(spec)
        except re.error as err:
            raise ToolError(f'wait_for erhalten {spec!r}: kein gültiger Regex ({err}); erlaubt: Regex oder "port:3000"')
    deadline = time.monotonic() + timeout_s
    localnet = getattr(mgr.shell, 'localnet', None)
    probe = localnet.port_open if localnet is not None else _port_open
    while time.monotonic() < deadline:
        if port is not None and probe(port):
            return f'Port {port} erreichbar'
        if rx is not None and rx.search(mgr.read_log(proc)):
            return f'Log enthält {spec!r}'
        if proc.popen.poll() is not None:
            time.sleep(0.3)  # the output reader writes the last lines to the log
            return f'Prozess vorher beendet (exit {proc.popen.returncode})'
        time.sleep(0.2)
    return f'Wartezeit {timeout_s:.0f}s um: {spec!r} nicht erreicht (Prozess {proc.state()}, nicht beendet)'


def _tail(mgr: ProcessManager, proc: Proc, lines: int = 30) -> str:
    text = mgr.read_log(proc).rstrip()
    rows = text.splitlines()
    shown = rows[-lines:]
    skipped = len(rows) - len(shown)
    return ((f'… {skipped} frühere Zeilen: proc_logs(id={proc.ident!r}, offset=1)\n' if skipped else '')
            + '\n'.join(shown)) if rows else '(noch keine Ausgabe)'


def handed_over(ctx: ToolContext, result, tool: str = 'shell') -> str:
    """The tool result of a command handed over to the background (``ShellResult.background``): it runs on as
    P<n>; the output so far, the log and the calls that wait for it, read it or end it."""
    popen, seconds = result.background
    proc = ctx.procs.adopt(result.command, popen, Path(result.log), seconds)
    output = result.output.rstrip()
    rows = output.splitlines()
    shown = '\n'.join(rows[-30:]) if rows else '(noch keine Ausgabe)'
    skipped = f'… {len(rows) - 30} frühere Zeilen im Log\n' if len(rows) > 30 else ''
    return (f'[läuft weiter im Hintergrund als {proc.ident}] {tool}: Der Befehl lief nach {seconds:.0f}s noch und '
            f'wurde NICHT beendet (pid {popen.pid}): {result.command}\n'
            f'Log: {result.log}\nBisherige Ausgabe (letzte Zeilen):\n{skipped}{shown}\n'
            f'Weiter: auf das Ende warten mit proc_logs(id={proc.ident!r}, wait_for="exit", timeout_s=…) bzw. auf eine '
            f'Logzeile mit wait_for="<Regex>"; Log lesen mit proc_logs(id={proc.ident!r}) (offset=1 seitenweise); '
            f'hängt er, beenden mit proc_stop(id={proc.ident!r}). Endet spätestens am Laufende.')


def t_proc_start(ctx: ToolContext, a: dict) -> str:
    command = a['command']
    from .sandbox import ESCALATION
    if ESCALATION.search(command):  # said before any question: an approval could not be used in the background
        raise ToolError(f'proc_start: {command!r} braucht erhöhte Rechte (sudo & Co.) – die laufen nur im Vordergrund mit '
                        'dem Terminal des Menschen (shell), nicht als Hintergrundprozess. Erlaubt: shell für diesen Schritt.')
    cwd = None
    if a.get('cwd'):
        cwd = ctx.ws.rel(ctx.ws.resolve(a['cwd'], must_exist=True))
    refusal = ctx.shell.check(command)
    if refusal:
        raise ToolError(refusal)
    port = _port_spec(a.get('wait_for') or '')
    localnet = getattr(ctx.shell, 'localnet', None)
    probe = localnet.port_open if localnet is not None else _port_open  # the same network wait_until looks at
    busy = port is not None and probe(port)  # already taken: a later "reachable" would not be this process
    proc = ctx.procs.start(command, cwd)
    status = ''
    if busy:
        status = (f'\nWarten: Port {port} war schon vor dem Start belegt (anderer Prozess) – kein Beleg für {proc.ident}; '
                  'Log prüfen oder anderen Port wählen.')
    elif a.get('wait_for'):
        status = '\nWarten: ' + wait_until(ctx.procs, proc, a['wait_for'], a.get('timeout_s') or 60)
    else:
        time.sleep(0.5)
    return (f'{proc.ident} gestartet (pid {proc.popen.pid}, {proc.state()}): {command}{status}\n'
            f'Log ({proc.log.name}), letzte Zeilen:\n{_tail(ctx.procs, proc)}\n'
            f'Weiter mit proc_logs(id={proc.ident!r}) / proc_stop(id={proc.ident!r}); endet spätestens am Laufende.')


def t_proc_logs(ctx: ToolContext, a: dict) -> str:
    if not a.get('id'):
        rows = [f'{p.ident}: {p.state()}, seit {time.time() - p.started:.0f}s – {p.command}' for p in ctx.procs.procs.values()]
        return 'Prozesse:\n' + '\n'.join(rows) if rows else 'Keine Hintergrundprozesse gestartet.'
    proc = ctx.procs.get(a['id'])
    status = ''
    if a.get('wait_for'):
        status = 'Warten: ' + wait_until(ctx.procs, proc, a['wait_for'], a.get('timeout_s') or 60) + '\n'
    text = ctx.procs.read_log(proc)
    if not a.get('offset'):
        return f'{proc.ident} {proc.state()}: {proc.command}\n{status}{_tail(ctx.procs, proc, a.get("limit", 60))}'
    page, first, last, total = page_lines(text, a['offset'], a.get('limit', 200), ctx.inline_chars - 300)
    if total and a['offset'] > total:
        raise ToolError(f'proc_logs: offset erhalten {a["offset"]}; erlaubt: 1–{total}')
    more = total - last
    tail = f'\n… weitere {more} Zeilen: proc_logs(id={proc.ident!r}, offset={last + 1})' if more > 0 else ''
    return f'{proc.ident} {proc.state()} – Log Zeilen {first}–{last} von {total}:\n{status}{page}{tail}'


def t_proc_stop(ctx: ToolContext, a: dict) -> str:
    proc = ctx.procs.get(a['id'])
    state = ctx.procs.stop(proc)
    return f'{proc.ident} {state}. Letzte Zeilen:\n{_tail(ctx.procs, proc, 15)}'
