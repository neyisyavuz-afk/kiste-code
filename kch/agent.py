"""The agent loop: model step -> tools -> context budget -> ... -> finish -> final check -> report.

One loop, one stop gate (``finish`` or a plain answer), one correction turn. The loop is the
lean core of the Hermes-Agent conversation loop (``run_agent.py``), without gateway, skills,
memory providers or auxiliary models.
"""
from __future__ import annotations

import json
import re
import subprocess
import time
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional, TextIO

from . import prompt
from .browser import BrowserSession, browser_available
from .checkpoints import Checkpoints
from .config import ESTIMATE_CHARS_PER_TOKEN, Config
from .context import Meter, estimate_tokens, offload_old_results, select_tail, tools_chars
from .finalcheck import Finding, info_points, run_checks
from .instructions import DirectoryHints, project_instructions
from . import __version__
from .model import ContextLengthError, ModelError, Reply, has_tool_markup, normalize_arguments, request_params
from .notepad import Notepad
from .procs import ProcessManager
from .sandbox import GRANTS, Approver, Shell, Workspace, deny_all, detect_grants, git_guard
from .storage import OutputStore
from .tools import (EMPTY_TREE, ENV_PATHSPEC, Probe, RunFacts, TestRun, ToolContext, ToolError, build_registry, changed_files, commit_range, committed_since,
                    detect_test_command, file_hash, git, git_env, missing_test_setup, path_list, project_python, take_snapshot)
from .mcp import MCPHub, specs_from_config
from .web import search_available

PATH_ARGS = ('path', 'paths', 'cwd')

HEADER_MESSAGES = 2  # system + task
NUDGES = 2          # empty / reasoning-only / unreadable replies answered with a hint before they count as the answer
_TIMINGS = re.compile(r'\b\d+(?:[.,]\d+)?\s*(?:ms|s|sec|seconds|Sekunden)\b')
REPEAT_HINT_AFTER = 3  # the same call with the same result this often in a row gets a hint
# Tools whose result only changes when the repository changes (no outside state like a running
# process, a browser page or the web): asking again cannot bring news.
_DETERMINISTIC = frozenset({'read_file', 'search', 'glob', 'outline', 'git_status', 'git_diff', 'git_log', 'git_show',
                            'git_blame', 'read_output', 'run_tests', 'diagnostics'})
MIN_REPLY_TOKENS = 1024
OUTPUT_INDEX_ROWS = 20  # stored outputs listed at the boundary (one short line each, ~2k chars at most)
BOUNDARY_FACTS_CHARS = 6000  # H4: diff stat + outlines at the boundary (~2k tokens; the rest is named, not cut)


SHADOW_WARN_FILES = 20000  # a folder without Git this large makes every task's shadow copy slow: say so


def shadow_size_note(root: Path) -> str:
    """A visible note (no limit) when a folder without Git is very large for the shadow copy."""
    import os
    from .checkpoints import SHADOW_EXCLUDE
    count = 0
    for _dir, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SHADOW_EXCLUDE]
        count += len(files)
        if count > SHADOW_WARN_FILES:
            return (f'Ordner ohne Git mit über {SHADOW_WARN_FILES} Dateien: die Schattenkopie vor jedem Auftrag dauert '
                    'und belegt Platz im Zustandsordner – Unterordner wählen, .gitignore anlegen oder git init.')
    return ''



BOUNDARY_STAT_FILES = 40  # files of the diff stat and new files named at the boundary (H4)
COLLECT_TIMEOUT_S = 120  # kch's own count at the start (pytest --collect-only), not a limit of the model


def _by_human(refusal: str) -> bool:
    """A refusal the human gave (answered no to a question), not one of kch's permission checks."""
    return 'Abgelehnt: Der Mensch hat NICHT zugestimmt' in refusal

IMAGE_REF = 'kch-file:'  # session.json keeps the image's path, not its bytes (L5); resume reads the file again


def _data_url(path: str) -> str:
    import base64
    return 'data:image/png;base64,' + base64.b64encode(Path(path).read_bytes()).decode()


def stored_messages(messages: list[dict]) -> list[dict]:
    """The messages as session.json stores them: an image message holds its file path instead of base64."""
    out = []
    for msg in messages:
        if msg.get('_image') and isinstance(msg.get('content'), list):
            msg = {**msg, 'content': [{'type': 'image_url', 'image_url': {'url': IMAGE_REF + msg['_image']}}
                                      if part.get('type') == 'image_url' else part for part in msg['content']]}
        out.append(msg)
    return out


def loaded_messages(messages: list[dict]) -> list[dict]:
    """session.json back to messages: an image path becomes the image again (a file gone since: a text note)."""
    for msg in messages:
        content = msg.get('content')
        if not (msg.get('_image') and isinstance(content, list)):
            continue
        for part in content:
            url = (part.get('image_url') or {}).get('url', '') if part.get('type') == 'image_url' else ''
            if url.startswith(IMAGE_REF):
                try:
                    part['image_url']['url'] = _data_url(url[len(IMAGE_REF):])
                except OSError:
                    msg['content'] = f'[Bild nicht mehr vorhanden: {msg["_image"]}]'
                    break
    return messages


class ReplyLoopError(ModelError):
    """The run stopped visibly on an observed stall (replies cut at the limit again and again, steps without any new
    result, replies that stay unusable); the session stays resumable."""


@dataclass
class RunResult:
    status: str  # abgeschlossen | abgeschlossen_mit_offenen_punkten | abgebrochen
    report_path: Path
    report: str
    findings_before: list = field(default_factory=list)
    findings_after: list = field(default_factory=list)
    correction_turns: int = 0
    steps: int = 0
    compactions: int = 0
    run_dir: Optional[Path] = None


class Agent:
    def __init__(self, cfg: Config, model, repo: str | Path, approver: Approver = deny_all,
                 log: Optional[TextIO] = None, run_dir: Optional[Path] = None,
                 confirm: Optional[Callable[[str], bool]] = None,
                 listener: Optional[Callable[[str, dict], None]] = None):
        self.cfg = cfg
        self.model = model
        # Display only (TUI): every log line, trace event and tool call/result as (kind, data).
        # Nothing of it reaches the messages, so prompts stay byte-identical with or without it.
        self.listener = listener
        self.ws = Workspace(Path(repo))
        if not self.ws.repo.is_dir():
            raise RuntimeError(f'{self.ws.repo} ist kein Ordner; erlaubt: ein vorhandener Projektordner')
        # Undo: a shadow-Git snapshot before every task (kch run and chat alike), never git stash.
        self.checkpoints = Checkpoints(self.ws.repo, cfg.runs_dir().parent / 'checkpoints')
        if git(self.ws, 'rev-parse', '--is-inside-work-tree').returncode:
            # Any folder works: without its own Git, kch's shadow copy is its Git for diff, final check and
            # undo. Not the home directory or / as a whole (a copy of everything, never a project).
            if self.ws.repo in (Path.home().resolve(), Path('/')):
                raise RuntimeError(f'{self.ws.repo} ist das Home-Verzeichnis bzw. / und kein Projekt; erlaubt: ein '
                                   'Projektordner (Unterordner wählen oder dort git init)')
            self.ws.git_env = self.checkpoints.work_env()
            self.shadow_note = shadow_size_note(self.ws.repo)
        stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
        if run_dir:
            self.run_dir = Path(run_dir)
            self.run_dir.mkdir(parents=True, exist_ok=True)
        else:  # a new session never shares a directory (two starts within one second: -2, -3 …)
            cfg.runs_dir().mkdir(parents=True, exist_ok=True)
            for n in range(1, 1000):
                self.run_dir = cfg.runs_dir() / (f'{stamp}-{self.ws.repo.name}' + (f'-{n}' if n > 1 else ''))
                try:
                    self.run_dir.mkdir()
                    break
                except FileExistsError:
                    continue
        self.log = log
        if getattr(self, 'shadow_note', ''):
            self._say('Hinweis: ' + self.shadow_note)
        self.browser_ok, self.browser_note = browser_available(cfg)
        self.search_ok, self.search_note = search_available(cfg)
        # MCP servers: started once, their tools are part of the fixed list (a failing one is skipped).
        notes: list[str] = []
        self.mcp = MCPHub(specs_from_config(cfg, notes), log_path=self.run_dir / 'mcp-stderr.log', notes=notes,
                          cwd=str(self.ws.repo))
        try:
            self.mcp.start()
            self._init_rest(cfg, approver, confirm)
        except BaseException:
            self.mcp.close()  # no server process outlives a failed start
            raise

    def _init_rest(self, cfg: Config, approver: Approver, confirm) -> None:
        from .github import github_available
        self.github_ok, self.github_note = github_available(cfg, self.ws.repo, self.ws.shadow)
        self.registry = build_registry(cfg, browser=self.browser_ok, search=self.search_ok, mcp=self.mcp,
                                       github=self.github_ok)
        self.schemas = self.registry.schemas()  # fixed for the whole run (prefix cache)
        self.notepad = Notepad(self.run_dir / 'notepad.md')
        self.store = OutputStore(self.run_dir)
        self.facts = RunFacts()
        if self.ws.shadow:
            self.checkpoints.work_base('kch: Stand beim Start')
        self.ws.base_commit = self._head()
        self.facts.snapshot = take_snapshot(self.ws)
        self.baseline = dict(self.facts.snapshot)  # changes present before the task are not its own
        self.session_baseline = dict(self.baseline)  # before the session's first task (notes turn facts)
        self.session_commit = self.ws.base_commit
        self.initial_changes = sorted(self.baseline)
        self.last_status = ''  # status of the previous task of the session ('' = none yet)
        from .permissions import Permissions
        self.shell = Shell(self.ws, cfg.sandbox, cfg.sandbox_network, cfg.shell_timeout_s, approver,
                           hide=cfg.sandbox_hide, writable=cfg.sandbox_writable, grants=cfg.grants,
                           permissions=Permissions.from_config(cfg, self.ws.repo))
        self.permissions = self.shell.permissions  # mode and rules of the session (TUI: Shift-Tab)
        self.shell.log_dir = self.run_dir / 'shell'
        self.shell.progress_every = float(cfg.shell_progress_s or 0)
        self.shell.progress = self._shell_progress
        self.shell.background_after = float(cfg.shell_background_s or 0)
        self.confirm = confirm or (lambda _text: False)  # confirms grants found in the human's own text
        self.ctx = ToolContext(self.ws, self.shell, self.store, self.notepad, self.facts,
                               cfg.test_command, cfg.inline_result_chars, cfg=cfg,
                               procs=ProcessManager(self.shell, self.run_dir),
                               browser=BrowserSession(cfg, self.run_dir, self.ws.repo, self.shell.localnet)
                               if self.browser_ok else None,
                               progress=self.facts_text, finish_answer=self._finish_answer)
        self.ctx.procs.on_adopt = self._handed_over
        self.instructions, self.instruction_files = (project_instructions(self.ws.repo, cfg.instructions_chars, self.store)
                                                     if cfg.instructions else ('', []))
        self.hints = DirectoryHints(self.ws.repo, cfg.instructions_chars, enabled=cfg.instructions, store=self.store)
        self.failures: dict = {}
        self.tasks: list[str] = []
        self.closed = False
        # kch run (headless): no human reads a plain answer, so it gets the final check's facts once. In chat and
        # TUI a plain answer ends the turn as in Hermes (it may be a real question to the human).
        self.headless = False
        self.meter = Meter(tools_chars=tools_chars(self.schemas))
        self.messages: list[dict] = []
        self.trace = (self.run_dir / 'trace.jsonl').open('a', encoding='utf-8')
        self.steps_since_compaction = 0
        self.compaction_estimate: Optional[int] = None  # P3: estimate after the last compaction, until measured
        self.stuck_after_compaction = False
        self.repeats: dict = {}  # (name, arguments) -> (result hash, times in a row)
        self.seen_results: set = set()  # (name, arguments, result hash) of the task: progress is a new one
        self.step_progress = False
        self.used = 0          # model steps of the running task (max_steps, correction_steps when the human sets them)
        self.correction_used: Optional[int] = None
        self.refused_from = 0
        self._new_task_check()
        self.window_note = ''
        self.last_budget = cfg.reply_tokens
        self.tool_choice_noted = False
        # Denkstufe: the human's setting (profile, --effort, /effort). It holds for a whole task; a change
        # (set_effort) takes effect with the next task. kch itself never changes it.
        self.effort = self.next_effort = cfg.reasoning_effort
        self.undo_stack: list[list] = []  # [commit, label, journal] per task, newest last
        self.pending_note = ''  # told to the model with the next task (e.g. after an undo)
        self._contents: dict[str, tuple[str, bytes]] = {}  # path -> (hash, bytes) for the write journal
        self.journal_entry: Optional[list] = None  # the undo entry of the running task (its own journal)
        self.ctx.journal = self._journal_plan

    def _new_task_check(self) -> None:
        """The final check of a task: findings of its first finish (answered to it), the one correction."""
        self.findings_before: Optional[list] = None
        self.findings_after: Optional[list] = None
        self.first_finish: Optional[dict] = None
        self.correction_step: Optional[int] = None  # step of the finish that got findings as its answer
        self.correction_exhausted = False
        self.plain_end_told = False  # an answer without finish got the facts of the final check once

    # ---- logging --------------------------------------------------------------------------
    def _say(self, text: str) -> None:
        if self.log:
            print(text, file=self.log, flush=True)
        self._emit('say', text=text)

    def _emit(self, kind: str, **data) -> None:
        if self.listener is not None:
            try:
                self.listener(kind, data)
            except Exception:  # a display problem never ends the run
                pass

    def _event(self, kind: str, **data) -> None:
        self.trace.write(json.dumps({'t': round(time.time(), 3), 'step': self.facts.step, 'kind': kind, **data},
                                    ensure_ascii=False, default=str) + '\n')
        self.trace.flush()
        self._emit(kind, **data)

    def _announce_mcp(self) -> None:
        if self.github_ok:
            self._say('GitHub: Werkzeug github (gh)')
        for note in self.mcp.notes:
            self._say('Hinweis: ' + note)
        if self.mcp.tools:
            self._say('MCP-Werkzeuge: ' + ', '.join(t.wire for t in self.mcp.tools))

    def _shell_progress(self, command: str, seconds: float, last: str, log: str) -> None:
        """A long command is still running: tell the human (terminal and trace), never stop it."""
        minutes, rest = divmod(int(seconds), 60)
        since = f'{minutes} min' + (f' {rest} s' if rest and minutes < 10 else '') if minutes else f'{rest} s'
        line = f'    läuft seit {since}: {command[:80]}' + (f' – letzte Ausgabe: {last}' if last else '')
        self._say(line + (f' (Log: {log}; Strg-C beendet nur diesen Befehl)' if log else ''))
        self._event('shell_progress', command=command[:300], seconds=round(seconds), last=last, log=log)

    def _handed_over(self, proc, seconds: float) -> None:
        """A command still running at the handover time now runs as a background process (not ended)."""
        self._say(f'    nach {seconds:.0f} s im Hintergrund weiter als {proc.ident}: {proc.command[:80]} (Log: {proc.log})')
        self._event('shell_background', id=proc.ident, command=proc.command[:300], seconds=round(seconds),
                    log=str(proc.log))

    # ---- model ----------------------------------------------------------------------------
    def _room(self, prompt_tokens: int) -> int:
        """Reply tokens the window leaves after the (estimated) prompt and a small margin."""
        return self.cfg.context_window - prompt_tokens - max(256, self.cfg.context_window // 100)

    def _reply_budget(self, prompt_tokens: int) -> int:
        """Reply tokens for this request: the configured budget, but never more than the window leaves after the
        (estimated) prompt – vLLM refuses prompt + max_tokens > window. Too little room is made before the call
        (``_call_recovering``), never promised beyond the window."""
        return max(1, min(self.cfg.reply_tokens, self._room(prompt_tokens)))

    def _call(self, strip_reasoning: bool = False, tool_choice: Optional[str] = None) -> Reply:
        self.facts.step += 1
        before = self.meter.tokens(self.messages)
        if strip_reasoning and self.cfg.replay_reasoning:  # the stored reasoning is not sent: its room is free
            before -= int(sum(len(m.get('reasoning_content') or '') for m in self.messages)
                          / ESTIMATE_CHARS_PER_TOKEN * self.meter.ratio)
        self.last_budget = self._reply_budget(before)
        self._emit('model_start', step=self.facts.step, tokens=before)
        estimate = estimate_tokens(self.messages, self.meter.tools_chars)  # the raw measure the ratio calibrates
        extra = {'tool_choice': tool_choice} if tool_choice else {}
        reply = self.model.complete(self.messages, self.schemas, strip_reasoning=strip_reasoning,
                                    max_tokens=self.last_budget, effort=self.effort, **extra)
        self.meter.record(len(self.messages), reply.prompt_tokens, reply.completion_tokens, estimate)
        if self.compaction_estimate is not None and reply.prompt_tokens:
            # P3: the first measured size after a boundary next to the estimate the compaction decided on
            self._event('compaction_measured', estimate=self.compaction_estimate, prompt_tokens=reply.prompt_tokens)
            self.compaction_estimate = None
        self.facts.prompt_tokens += reply.prompt_tokens or before
        self.facts.completion_tokens += reply.completion_tokens or 0
        self._event('model', estimate=before, segment=self.facts.compactions, prompt_tokens=reply.prompt_tokens,
                    completion_tokens=reply.completion_tokens, finish_reason=reply.finish_reason,
                    **({'cached_tokens': reply.cached_tokens} if reply.cached_tokens is not None else {}),
                    tools=[c.name for c in reply.tool_calls], content=reply.content[:400])
        self._emit('reply', step=self.facts.step, content=reply.content, reasoning=reply.reasoning,
                   finish_reason=reply.finish_reason)
        self._say(f'[{self.facts.step}] ~{reply.prompt_tokens or before} Tok · '
                  + (', '.join(c.name for c in reply.tool_calls) or (reply.content[:80].replace('\n', ' ') or '—')))
        return reply

    # ---- tools ----------------------------------------------------------------------------
    def _run_tools(self, reply: Reply, only: Optional[str] = None, truncated: bool = False) -> None:
        budget = self.cfg.turn_budget_chars
        after_finish = False  # calls behind a finish of the same reply are not run (a second finish included)
        for call in reply.tool_calls:
            label = f'{call.name}({(call.raw or call.arguments)[:120]})'
            self._emit('tool_call', id=call.id, name=call.name, arguments=call.raw or call.arguments)
            error = ''  # the answer is an error (trace field ``error``: refusals, bad arguments, cut calls)
            args = None
            self.ctx.mutations, self.ctx.reread = [], False
            self.ctx.turn_room = max(budget, 0)
            if truncated:
                text = prompt.TRUNCATED_CALL.format(tokens=self.last_budget)
                error = 'abgeschnitten'
            elif after_finish:
                text = prompt.AFTER_FINISH
            elif only and call.name != only:
                text = prompt.NOTES_ONLY
            else:
                try:
                    tool, args = self.registry.parse(call.name, call.raw if call.raw is not None else call.arguments)
                    refusal = self._gate(tool, args)
                    if refusal:
                        raise ToolError(refusal)
                    before = self._journal_begin() if tool.mutates else None
                    try:
                        text = tool.handler(self.ctx, args)
                        after_finish = tool.name == 'finish'
                    finally:
                        if before is not None:
                            self._journal_end(before)
                    self.failures.pop((call.name, call.arguments), None)
                    self._note_progress(call, text)  # before the loop hints, whose counts change every time
                    text += self._repeat_hint(call, tool, text)
                except Exception as err:  # any tool failure is a correctable answer, never the end of the run
                    if isinstance(err, (ToolError, ValueError)):
                        text = f'Fehler: {err}'
                        if str(err).startswith('Abgelehnt'):  # a fact of the report (the rights are kch's)
                            self.facts.refused.append(f'{call.name}: {str(err)[:300]}')
                    else:
                        text = f'Fehler: {call.name}: {type(err).__name__}: {str(err)[:500]}'
                        self._event('tool_exception', name=call.name, error=repr(err)[:500])
                    self._note_progress(call, text)
                    key = (call.name, call.arguments)
                    self.failures[key] = self.failures.get(key, 0) + 1
                    if self.cfg.loop_hint_after and self.failures[key] >= self.cfg.loop_hint_after:
                        text += prompt.LOOP_HINT.format(count=self.failures[key])
                    error = text.splitlines()[0][:200]
                if args:
                    hint = self.hints.for_paths(self._paths(args))
                    if hint:
                        text = f'{text}\n\n{hint}'
                self.facts.tool_counts[call.name] = self.facts.tool_counts.get(call.name, 0) + 1
            text, stored = self._fit(text, label, budget, call.name)
            budget -= len(text)
            candidate, self.ctx.read_candidate = self.ctx.read_candidate, None
            if candidate is not None and len(candidate) == 3 and not stored:  # read_reuse: the content stands in context
                self.ctx.reads[candidate[0]] = (candidate[1], self.facts.step, candidate[2])
            msg = {'role': 'tool', 'tool_call_id': call.id, 'content': text, '_label': label}
            if stored:
                msg['_stored'] = stored
            if only:
                msg['_notes_turn'] = True
            self.messages.append(msg)
            self._emit('tool_result', id=call.id, name=call.name, text=text)
            self._event('tool', name=call.name, chars=len(text), stored=stored, **self._tool_measure(call),
                        **({'error': error} if error else {}))
        self._attach_images()
        self.save_session()

    def _note_progress(self, call, text: str) -> None:
        """Progress is observed, not counted: a call whose (name, arguments, result) was not seen before in this task.
        The same call with the same answer (a read loop, the same error again) is no progress."""
        key = (call.name, call.arguments, hash(_TIMINGS.sub('', text)))  # durations differ on every identical run
        if key not in self.seen_results:
            self.seen_results.add(key)
            self.step_progress = True

    def _tool_measure(self, call) -> dict:
        """Trace fields of one tool call (P2/P3 measurement): what a mutating call sent and changed per file, a
        read that came again after leaving the context."""
        out: dict = {}
        if call.name == 'shell':
            try:
                command = json.loads(call.raw if call.raw is not None else call.arguments).get('command')
                if isinstance(command, str):
                    out['command'] = command
            except (ValueError, TypeError, AttributeError):
                pass
        tool = self.registry.tools.get(call.name)
        if tool is not None and tool.mutates and call.name not in ('shell', 'run_tests', 'diagnostics'):
            out['args_chars'] = len(call.raw if call.raw is not None else call.arguments or '')
        if self.ctx.mutations:
            out['mutations'] = self.ctx.mutations
        if self.ctx.reread:
            out['reread'] = True
        self.ctx.mutations, self.ctx.reread = [], False
        return out

    # ---- permissions (kch/permissions.py; shell commands are checked by Shell.check) ------------
    def _gate(self, tool, args: dict) -> Optional[str]:
        """Tools under the session's mode and rules (shell commands: Shell.check); None = may run.

        Order: deny (any tool:/edit: rule) > plan mode (no file change, no publishing, MCP only with
        readOnlyHint) > ask rule > allow rule > mode."""
        from . import permissions as pm
        from .github import WRITE_ACTIONS
        perms = self.permissions
        name = f'github.{args.get("action")}' if tool.name == 'github' else tool.name
        verdict, rule = perms.verdict('tool', name)
        if verdict == 'deny':
            return (f'Abgelehnt durch die Regel {rule!r} (deny): {name}. Diese Regel gilt in jedem Modus; nicht umgehen, '
                    'sondern in finish unter blockers nennen.')
        publishing = tool.name == 'github' and args.get('action') in WRITE_ACTIONS
        if tool.name in pm.EDIT_TOOLS:
            kind, subjects = 'edit', []
            for raw in self._paths(args, strict=True):
                try:
                    subjects.append(self.ws.rel(self.ws.resolve(raw)))
                except ValueError:
                    return None  # the tool itself names the bad path
            what = 'Datei ändern'
        elif tool.name.startswith('mcp__'):
            kind, subjects, what = 'tool', [tool.name], 'MCP-Werkzeug aufrufen'
        elif publishing:
            kind, subjects, what = 'tool', [name], 'auf GitHub veröffentlichen'
        elif verdict == 'ask':  # any other tool with an ask rule (e.g. tool:web_fetch)
            return self._ask_tool(tool, args, 'tool', [name], f'Regel {rule!r} verlangt eine Rückfrage')
        else:
            return None
        verdicts = [perms.verdict(kind, s) for s in subjects] if kind == 'edit' else [(verdict, rule)]
        verdicts = verdicts or [(None, '')]
        if kind == 'edit' and verdict == 'ask':  # a tool rule and the path rules decide together: deny > ask > allow
            verdicts.append((verdict, rule))
        if kind == 'edit' and verdict == 'allow' and not any(v for v, _ in verdicts):
            verdicts = [(verdict, rule)]  # tool:edit_file allowed and no path rule: allowed
        denied = next((r for v, r in verdicts if v == 'deny'), '')
        if denied:
            return (f'Abgelehnt durch die Regel {denied!r} (deny): {tool.name} {", ".join(subjects)}. Diese Regel gilt in '
                    'jedem Modus; nicht umgehen, sondern in finish unter blockers nennen.')
        if perms.mode == 'plan' and (kind == 'edit' or publishing or not getattr(tool, 'readonly', False)):
            return (f'Abgelehnt im Plan-Modus: {tool.name} ({what}). Im Plan-Modus nur lesen und planen; den Plan mit '
                    'notes_write festhalten und mit finish abschließen. Umsetzen erst nach einem Moduswechsel durch den Menschen.')
        allowed = all(v == 'allow' for v, _ in verdicts) or (kind == 'tool' and getattr(tool, 'readonly', False)
                                                             and not any(v for v, _ in verdicts))
        if publishing:
            asked = verdict == 'ask'
            if not asked and (allowed or perms.mode == 'all' or {'github', 'all'} & set(self.shell.grants)):
                return None
            reason = (f'Regel {rule!r} verlangt eine Rückfrage' if asked else
                      'Veröffentlichen auf GitHub im Namen des Menschen (PR/Kommentar)')
            return self._ask_tool(tool, args, 'tool', subjects, reason)
        asked = next((rule for v, rule in verdicts if v == 'ask'), '')
        if not asked and (allowed or perms.mode != 'ask'):
            return None
        reason = f'Regel {asked!r} verlangt eine Rückfrage' if asked else f'Modus „Fragen“: {what}'
        return self._ask_tool(tool, args, kind, subjects, reason)

    def _ask_tool(self, tool, args: dict, kind: str, subjects: list, reason: str) -> Optional[str]:
        detail = json.dumps(args, ensure_ascii=False)
        text = f'Werkzeug: {tool.name} {", ".join(subjects)}'
        question = reason + '\n' + detail[:600] + (' …' if len(detail) > 600 else '')
        if self.shell.ask_human(text, question, {f'{kind}|{s}' for s in subjects}, [(kind, s) for s in subjects]):
            return None
        if getattr(self.shell.approver, 'denied', False):
            return (f'Abgelehnt: Der Mensch hat NICHT zugestimmt ({reason}): {tool.name} {", ".join(subjects)}. Nicht '
                    'wiederholen und nicht auf anderem Weg versuchen; ohne diesen Schritt weiterarbeiten oder in finish unter '
                    'blockers nennen.')
        return (f'Abgelehnt ohne menschliche Freigabe ({reason}): {tool.name} {", ".join(subjects)}. Der Mensch kann das '
                'erlauben (Modus Auto-Bearbeiten oder Regel allow) – in finish unter blockers nennen, nicht umgehen.')

    def _mode_note(self) -> None:
        """The human switched the mode (TUI): the model hears it before its next step."""
        perms = self.permissions
        if perms.changed and self.messages:
            perms.changed = False
            self.messages.append({'role': 'user', 'content': prompt.MODE_CHANGED.format(
                label=perms.label, detail=prompt.MODE_DETAIL[perms.mode])})
            self._event('mode', mode=perms.mode)

    # ---- write journal (undo takes back only what the run wrote) --------------------------
    def _journal_begin(self) -> dict:
        """State before a mutating tool: hashes and modes of all changed files, their bytes cached (a human
        edit made before this moment is not attributed to the run)."""
        snap = take_snapshot(self.ws)
        self._planned: set[str] = set()
        self._modes_before = {path: self._mode(path) for path in snap}
        for path, digest in snap.items():
            if digest != 'deleted' and self._contents.get(path, ('',))[0] != digest:
                try:
                    self._contents[path] = (digest, (self.ws.repo / path).read_bytes())
                except OSError:
                    pass
        return snap

    def _mode(self, path: str) -> Optional[int]:
        import stat as st
        try:
            info = (self.ws.repo / path).lstat()
        except OSError:
            return None
        return st.S_IMODE(info.st_mode) if st.S_ISREG(info.st_mode) else None

    def _journal_key(self, full: Path) -> str:
        """Repository paths relative (as git names them); a write outside (allowed by the human) absolute."""
        try:
            return full.relative_to(self.ws.repo).as_posix()
        except ValueError:
            return str(full)

    def _journal_add(self, path: str, old: Optional[bytes], new: Optional[bytes], old_mode: Optional[int],
                     new_mode: Optional[int]) -> None:
        entry = self.journal_entry
        if entry is None or (old == new and old_mode == new_mode):
            return
        while len(entry) < 4:
            entry.append([] if len(entry) == 2 else {})
        try:
            entry[2].append([path, self.checkpoints.put_blob(old), self.checkpoints.put_blob(new), old_mode, new_mode])
        except (RuntimeError, OSError, subprocess.SubprocessError) as err:
            entry[3].setdefault('gaps', []).append(f'{path} ({str(err)[:120]})')  # named at undo, never dropped
            self._event('journal_gap', path=path, error=str(err)[:300])

    def _journal_plan(self, full: Path, before, after) -> None:
        """A file tool's applied plan: exactly the bytes and modes it replaced and wrote (ctx.journal)."""
        path = self._journal_key(full)
        getattr(self, '_planned', set()).add(path)
        self._journal_add(path, before.data if before else None, after.data if after else None,
                          before.mode if before else None, after.mode if after else None)
        if after is not None:
            import hashlib
            self._contents[path] = (hashlib.sha1(after.data).hexdigest(), after.data)

    def _journal_end(self, before: dict) -> None:
        """What changed during the call besides a file tool's own plan (shell, tests, processes it started):
        bytes and mode per file, read from the working tree."""
        after = take_snapshot(self.ws)
        self.facts.snapshot = after
        planned = getattr(self, '_planned', set())
        modes_before = getattr(self, '_modes_before', {})
        for path in sorted(set(before) | set(after)):
            if path in planned:
                continue
            mode_now = self._mode(path)
            if path in before:
                mode_old = modes_before.get(path)
            else:  # git knows only the executable bit: the rest of the mode (umask, group bits) is the file's own
                base = self._base_mode(path)
                mode_old = (mode_now if mode_now is not None and base is not None and (base & 0o111) == (mode_now & 0o111)
                            else base)
            if before.get(path) == after.get(path) and (mode_old == mode_now or path not in before):
                continue
            old: Optional[bytes]
            if path in before:
                old = None if before[path] == 'deleted' else self._contents.get(path, ('', None))[1]
            else:  # clean before: same content as the task's start commit (or absent)
                old = self._base_blob(path)
            full = self.ws.repo / path
            try:
                new = full.read_bytes() if full.is_file() else None
            except OSError:
                new = None
            if new is None:
                mode_now = None
            if old is None:
                mode_old = None
            self._journal_add(path, old, new, mode_old, mode_now)
            if new is not None and after.get(path) not in (None, 'deleted'):
                self._contents[path] = (after[path], new)

    def _base_mode(self, path: str) -> Optional[int]:
        if not self.ws.base_commit:
            return None
        out = git(self.ws, 'ls-tree', self.ws.base_commit, '--', path).stdout.split()
        return (0o755 if out[0] == '100755' else 0o644) if out and out[0] in ('100755', '100644') else None

    def _base_blob(self, path: str) -> Optional[bytes]:
        if not self.ws.base_commit:
            return None
        proc = subprocess.run(['git', '-c', 'core.fsmonitor=false', 'cat-file', 'blob', f'{self.ws.base_commit}:{path}'],
                              cwd=self.ws.repo, capture_output=True, env=git_env(self.ws))
        return proc.stdout if proc.returncode == 0 else None

    def _head(self) -> str:
        """Base of a task: HEAD, or the empty tree before the first commit (its commits count too)."""
        return git(self.ws, 'rev-parse', '-q', '--verify', 'HEAD').stdout.strip() or EMPTY_TREE

    def _repeat_hint(self, call, tool, text: str) -> str:
        """The same call returning the same result again and again is a loop of a small model; the
        result does not change by asking again (any state change resets the count)."""
        if tool.mutates and tool.name not in ('run_tests', 'diagnostics'):
            self.repeats.clear()
            return ''
        if tool.name not in _DETERMINISTIC:
            return ''
        key = (call.name, call.arguments)
        digest = hash(text)
        prev = self.repeats.get(key)
        count = prev[1] + 1 if prev and prev[0] == digest else 1
        self.repeats[key] = (digest, count)
        return prompt.REPEAT_HINT.format(count=count) if count >= REPEAT_HINT_AFTER else ''

    @staticmethod
    def _paths(args: dict, strict: bool = False) -> list[str]:
        """The paths a call names. A patch's paths come from the same parser that applies it (renames, paths with
        spaces), so the permission check sees exactly the files the patch will write; ``strict``: a patch that
        does not parse ends the call here (before any mutation), else its paths are left out."""
        out: list[str] = []
        for key in PATH_ARGS:
            value = args.get(key)
            if isinstance(value, str):
                out.append(value)
            elif isinstance(value, list):
                out += [v for v in value if isinstance(v, str)]
        if isinstance(args.get('patch'), str):
            from .codetools import parse_unified
            try:
                patches = parse_unified(args['patch'])
            except ToolError:
                if strict:
                    raise
                patches = []
            out += [p for fp in patches for p in (fp.old, fp.new) if p is not None]
        return list(dict.fromkeys(out))

    def _attach_images(self) -> None:
        """Screenshots of this step go to the model as one user message after the tool results
        (vision only; tool messages carry text)."""
        while self.ctx.images:
            path, label = self.ctx.images.pop(0)
            self.messages.append({'role': 'user', '_image': path, 'content': [
                {'type': 'text', 'text': prompt.IMAGE_NOTE.format(label=label, path=path)},
                {'type': 'image_url', 'image_url': {'url': _data_url(path)}}]})
            self._event('image', path=path)

    def _fit(self, text: str, label: str, budget: int, name: str) -> tuple[str, Optional[str]]:
        """Inline when it fits the per-result size and what is left of the step budget; else
        stored with a preview/reference. Nothing is cut without a way to read the rest."""
        room = min(self.cfg.inline_result_chars, max(budget, 0))
        if len(text) <= room:
            return text, None
        if name == 'read_output':
            return ('[Turn-Budget dieses Schritts erschöpft – read_output im nächsten Schritt erneut '
                    'aufrufen (gleiche Argumente).]'), None
        ident = self.store.put(text, label)
        self.facts.stored += 1
        if room < 1500:
            return self.store.reference(ident, text, 'gespeichert (Turn-Budget erschöpft)'), ident
        return self.store.preview(ident, text, room // 3, room // 2), ident

    # ---- context budget -------------------------------------------------------------------
    def _manage_context(self) -> None:
        tokens = self.meter.tokens(self.messages)
        if tokens < self.cfg.trigger_tokens:
            return
        count, removed = offload_old_results(self.messages, HEADER_MESSAGES, self.cfg, self.store)
        if count:
            self.ctx.reads.clear()  # read_reuse: after an offload the content comes again in full
            self.facts.offloaded += count
            self.meter.shrink(removed)
            after = self.meter.tokens(self.messages)
            self._event('offload', count=count, before=tokens, after=after)
            self._say(f'    Auslagerung: {count} alte Werkzeugausgaben, ~{tokens} -> ~{after} Tok')
            tokens = after
            if tokens < self.cfg.low_water_tokens:
                return
        if self.facts.compactions and (self.steps_since_compaction == 0 or
                                       (self.stuck_after_compaction and self.steps_since_compaction < 5)):
            # Nothing new since the last compaction, or it could not get below the low-water mark
            # (notepad + newest group too large): compacting again right away would loop.
            self._event('compaction_skipped', tokens=tokens)
            self._say('    Hinweis: Kontext direkt nach Kompaktierung noch über der Schwelle (Notizblock/Tail groß)')
            return
        self._compact(tokens)

    def _notes_turn(self) -> str:
        """The model writes its notes before the boundary. First attempt: full replay, notes_write asked by name
        (named tool_choice, where the endpoint can). Only a real context-length failure – the server refuses the
        length, or the reply is cut because the window left less than the reply budget – retries the one request
        once without stored reasoning."""
        text = self.facts_text()
        # The handoff's facts as an event of their own (the notes turn message may leave the context).
        self._event('notes_turn', text=text)
        if self._room(self.meter.tokens(self.messages) + len(prompt.NOTES_TURN + text) // 3) < min(
                self.cfg.reply_tokens, MIN_REPLY_TOKENS):
            self._event('notes_turn_done', ok=False, saved=False, seconds=0, reason='kein Platz')
            return '\nHinweis: Kein Platz für den Notes-Turn; Notizblock auf letztem Stand.'
        self.messages.append({'role': 'user', 'content': prompt.NOTES_TURN + text, '_notes_turn': True})
        started = time.time()
        replayed = self.cfg.replay_reasoning and any(m.get('reasoning_content') for m in self.messages)
        try:
            try:
                reply = self._call(tool_choice='notes_write')
            except ContextLengthError as err:
                self._event('notes_turn_retry', error=str(err)[:300])
                reply = self._call(strip_reasoning=True, tool_choice='notes_write')
            else:
                if reply.finish_reason == 'length' and self.last_budget < self.cfg.reply_tokens and replayed:
                    # cut because the window had no more room (not the configured budget): once without the
                    # stored reasoning, whose room the reply then gets
                    self._event('notes_turn_retry', error=f'abgeschnitten bei {self.last_budget} Tokens (Platz)')
                    reply = self._call(strip_reasoning=True, tool_choice='notes_write')
        except ModelError as err:
            self._event('notes_turn_done', ok=False, saved=False, seconds=round(time.time() - started, 1))
            return f'\nHinweis: Notes-Turn fehlgeschlagen ({str(err)[:200]}); Notizblock auf letztem Stand.'
        refused = getattr(self.model, 'tool_choice_refused', '')
        if refused and not self.tool_choice_noted:
            self.tool_choice_noted = True  # once: the endpoint has no named tool_choice, the notes turn asks with 'auto'
            self._event('tool_choice_refused', error=refused)
        self._sanitize(reply)
        msg = reply.message()
        msg['_notes_turn'] = True
        self.messages.append(msg)
        cut = reply.finish_reason == 'length'  # a cut notes_write would overwrite sections with half a text
        revision = self.notepad.revision
        self._run_tools(reply, only='notes_write', truncated=cut)
        saved = not cut and self.notepad.revision != revision
        # P3 measurement: what the notes turn costs (time, prompt, completion, cache), per boundary; ``ok`` = the model
        # call succeeded, ``saved`` = the notepad really changed
        self._event('notes_turn_done', ok=True, saved=saved, seconds=round(time.time() - started, 1),
                    prompt_tokens=reply.prompt_tokens, completion_tokens=reply.completion_tokens,
                    cached_tokens=reply.cached_tokens,
                    notes_chars=sum(len(c.arguments or '') for c in reply.tool_calls if c.name == 'notes_write'))
        if cut:
            return '\nHinweis: Notes-Turn am Antwortlimit abgeschnitten, nicht ausgeführt; Notizblock auf letztem Stand.'
        if not any(c.name == 'notes_write' for c in reply.tool_calls):
            return '\nHinweis: Im Notes-Turn wurde notes_write nicht aufgerufen; Notizblock auf letztem Stand.'
        if not saved:
            return '\nHinweis: notes_write im Notes-Turn nicht gespeichert (leer oder fehlerhaft); Notizblock auf letztem Stand.'
        return ''

    def _test_lines(self, snapshot: dict, code: str = '') -> list[str]:
        """The test state as the final check counts it (K5): the task's last FULL run; selective runs after
        it (``run_tests select=…``) are listed apart as Teilauswahl and never stand for the whole state."""
        from .facts import STATUS_TEXT, counts_text

        def line(t) -> str:
            counted = counts_text(t.counts) if getattr(t, 'counts', None) else ''
            state = t.state if hasattr(t, 'state') else ('gruen' if t.exit_code == 0 else 'rot')
            return (f'{STATUS_TEXT.get(state, state)} (exit {t.exit_code}) – {code}{t.command}{code}'
                    + (f' – {t.summary}' if t.summary and code else f' – {counted}' if counted else '')
                    + (' (über die Shell)' if getattr(t, 'source', '') == 'shell' else '')
                    + (' (zusammengesetzter Befehl, Umfang unbekannt)' if getattr(t, 'scope_unknown', False) else '')
                    + ('' if t.snapshot == snapshot else (' – **Stand danach geändert**' if code else
                                                          '; seitdem Dateien geändert')))
        tests = self.facts.task_tests()
        full = [i for i, t in enumerate(tests) if not getattr(t, 'partial', False)]
        lines = [line(tests[full[-1]])] if full else (['kein ganzer Testlauf (nur Teilauswahl)'] if tests else [])
        lines += [f'{"- " if code else ""}Teilauswahl: {line(t)}' for t in tests[(full[-1] + 1 if full else 0):]]
        return lines

    def _probe_lines(self, snapshot: dict) -> list[str]:
        """The verification entries beside the tests (P1), e.g. browser layout checks, newest last."""
        return [f'Browser {p.scope}: {p.target} – {p.result}' + ('' if p.snapshot == snapshot else '; seitdem Dateien geändert')
                for p in self.facts.probes]

    def _last_test_text(self) -> str:
        snapshot = take_snapshot(self.ws)
        text = '; '.join(self._test_lines(snapshot)) or 'noch keiner'
        probes = self._probe_lines(snapshot)
        if probes:
            text += f' · letzter weiterer Nachweis: {probes[-1]}'
        # H1: the test inventory next to the last run
        from .facts import added_tests, added_text
        start = self.facts.tests_at_start
        text += (f' · Testbestand beim Start: {start} Tests' if start is not None else '') + \
            f' · in diesem Auftrag {added_text(added_tests(self.ws, changed_files(self.ws)))}'
        return text

    def count_tests_at_start(self) -> str:
        """H1: the session's test inventory before the first step (pytest --collect-only, run in the sandbox
        like every test run); a line of the orientation. Other runners have no cheap count: not counted."""
        if self.facts.tests_at_start is not None or self.facts.tests_count_tried:
            return ''
        base = self.cfg.test_command or detect_test_command(self.ws.repo)
        if 'pytest' not in base or (not self.cfg.test_command and missing_test_setup(self.ws.repo)):
            return ''
        from .facts import parse_collected
        if re.search(r'[;&|]', base):  # kch's own command: only a plain test command gets --collect-only
            return ''
        command = f'{base} --collect-only -q'
        # Bound to the permissions, never a question to the human: no deny/ask rule, not in plan mode or "Fragen".
        if self.permissions.mode in ('plan', 'ask'):
            return f'Testbestand nicht gezählt (Modus {self.permissions.label})'
        if not self.shell.allowed_without_question(command):
            return 'Testbestand nicht gezählt (Berechtigungsregel)'
        try:
            result = self.shell.run(command, COLLECT_TIMEOUT_S)
        except (KeyboardInterrupt, OSError):  # Ctrl-C ends only this count, never the task
            return 'Testbestand beim Start: nicht gezählt (abgebrochen)'
        if result.timed_out:
            self.facts.tests_count_tried = True
            return 'Testbestand beim Start: nicht gezählt (Zeitgrenze)'
        count = None if result.interrupted else parse_collected(result.output)
        if count is None:
            self.facts.tests_count_tried = not result.interrupted  # not again on every resume
            return 'Testbestand beim Start: nicht lesbar (pytest --collect-only)'
        self.facts.tests_at_start = count
        errors = ' – Sammelfehler, siehe run_tests' if result.exit_code not in (0, 5) else ''
        return f'Testbestand beim Start: {count} Tests (pytest --collect-only){errors}'

    def _changes_since(self, base: dict, commit: str, now: Optional[dict] = None) -> list[str]:
        """Files whose content differs from the snapshot ``base`` (taken at ``commit``), commits in
        between included. A snapshot holds only paths changed against the task's base commit; a path
        of an older snapshot (earlier task, later committed) is compared by its real content."""
        now = take_snapshot(self.ws) if now is None else now

        def current(path: str) -> Optional[str]:
            return now[path] if path in now else file_hash(self.ws.repo / path)
        paths = {p for p in set(now) | set(base) if base.get(p) != current(p)}
        if commit and commit != self._head():
            # Committed since: a path clean at ``commit`` (not in ``base``) changed if the working tree
            # differs from ``commit`` by content – one git call, also for a large commit in between.
            proc = git(self.ws, 'diff', '--name-only', '-z', '--no-renames', commit, '--', *ENV_PATHSPEC)
            if proc.returncode == 0:
                paths |= {p for p in proc.stdout.split('\0') if p and p not in base}
        return sorted(paths)

    def session_changes(self, now: Optional[dict] = None) -> list[str]:
        """Everything the session changed so far (all tasks, committed or not)."""
        return self._changes_since(self.session_baseline, self.session_commit, now)

    def _task_title(self) -> str:
        task = (self.tasks[-1] if self.tasks else '').strip()
        first = task.splitlines()[0].strip() if task else ''
        return (first[:100] + ' …') if len(first) > 100 or len(task.splitlines()) > 1 else first

    def facts_text(self) -> str:
        """The system facts next to the model's notes (answer of notes_write, notes turn, boundary): the
        current task, what it changed, in a session with follow-up tasks what the session changed, and the
        test facts. Each list is a count plus the first paths."""
        now = take_snapshot(self.ws)
        task = self._changes_since(self.baseline, '', now)  # the task's own commits are in its snapshot
        session_line = (prompt.FACTS_SESSION.format(session=path_list(self.session_changes(now)))
                        if len(self.tasks) > 1 else '')
        return prompt.FACTS.format(task=f'Nr. {max(len(self.tasks), 1)}: {self._task_title()}',
                                   changed=path_list(task), session_line=session_line, tests=self._last_test_text())

    def boundary_structure(self) -> str:
        """H4: what the model would otherwise rebuild with git_diff after a boundary – the diff stat of the task
        and the outline (symbols + lines) of every changed file, within BOUNDARY_FACTS_CHARS (~2k tokens);
        what does not fit is named with the call that shows it."""
        from .codetools import outline_entries
        changed = [p for p in changed_files(self.ws) if (self.ws.repo / p).is_file()]
        if not changed:
            return ''
        base = self.ws.base_commit or 'HEAD'
        stat = git(self.ws, 'diff', '--stat=100', f'--stat-count={BOUNDARY_STAT_FILES}', '--no-color', base, '--',
                   *ENV_PATHSPEC).stdout.rstrip()
        tracked = {p for p in git(self.ws, 'diff', '--name-only', '-z', base, '--', *ENV_PATHSPEC).stdout.split('\0') if p}
        more = ([f' … {len(tracked) - BOUNDARY_STAT_FILES} weitere geänderte Datei(en): git_diff zeigt sie']
                if len(tracked) > BOUNDARY_STAT_FILES else [])
        texts: dict[str, str] = {}
        for rel in changed:
            try:
                texts[rel] = (self.ws.repo / rel).read_text(encoding='utf-8')
            except (OSError, UnicodeDecodeError):
                texts[rel] = ''
        new = [f' neu: {rel} ({texts[rel].count(chr(10))} Zeilen)' for rel in changed if rel not in tracked]
        if len(new) > BOUNDARY_STAT_FILES:
            more.append(f' … {len(new) - BOUNDARY_STAT_FILES} weitere neue Datei(en): git_status zeigt sie')
            new = new[:BOUNDARY_STAT_FILES]
        stat = '\n'.join([stat] * bool(stat) + new) or '(keine)'
        if len(stat) > BOUNDARY_FACTS_CHARS // 2:  # very long paths: the limit of the boundary holds anyway
            stat = stat[:BOUNDARY_FACTS_CHARS // 2].rsplit('\n', 1)[0] + '\n … gekürzt: git_status/git_diff zeigen alles'
        stat = '\n'.join([stat, *more])
        blocks, room = [], BOUNDARY_FACTS_CHARS - len(stat)
        for i, rel in enumerate(changed):
            entries, _method = outline_entries(texts[rel], Path(rel).suffix.lower())
            lines = texts[rel].count('\n')
            block = f'## {rel} ({lines} Zeilen)' + ('\n' + '\n'.join(entries) if entries else '')
            if len(block) > room:
                top = [e for e in entries or [] if not e[12:].startswith(' ')]  # top level only
                block = f'## {rel} ({lines} Zeilen)' + ('\n' + '\n'.join(top) if top else '')
                if len(block) > room:
                    rest = len(changed) - i
                    blocks.append(f'… {rest} weitere Datei(en) ohne Gliederung: outline(path=…) zeigt sie')
                    break
                block += f'\n  … weitere Symbole: outline(path={rel!r})'
            blocks.append(block)
            room -= len(block)
        return prompt.STRUCTURE.format(stat=stat, outlines='\n'.join(blocks))

    def _compact(self, tokens: int) -> None:
        failure = self._notes_turn()
        self.ctx.reads.clear()  # read_reuse: beyond the boundary every read gives the full content again
        self.ctx.edit_hint_shown = False  # the edit advice comes again with the next long file
        self.facts.compactions += 1
        budget = self.cfg.keep_recent_budget()
        tail = select_tail(self.messages, HEADER_MESSAGES, budget, self.meter.ratio)
        current = (prompt.CURRENT_TASK.format(number=len(self.tasks), task=self.tasks[-1].strip())
                   if len(self.tasks) > 1 else '')
        notepad, facts, structure = self.notepad.render(), self.facts_text(), self.boundary_structure()

        def boundary() -> dict:
            self._store_dropped(tail)  # what leaves the context is in the store, before the boundary names it
            ids = self.store.ids()
            outputs = f'{ids[0]}–{ids[-1]}' if len(ids) > 1 else (ids[0] if ids else 'keine')
            rows = self.store.index(OUTPUT_INDEX_ROWS)
            index = (prompt.OUTPUT_INDEX.format(count=len(rows), rows='\n'.join(rows)) if rows else '')
            return {'role': 'user', '_boundary': True, 'content': prompt.BOUNDARY.format(
                number=self.facts.compactions, outputs=outputs, notepad=notepad, facts=facts, structure=structure,
                notes_failure=failure, index=index) + current}
        self.hints.reset()  # directory instructions were in the dropped part: show them again on next touch
        head = self.messages[:HEADER_MESSAGES] + [boundary()]
        while tail and budget > 1 and self.meter.estimate(head + tail) >= self.cfg.low_water_tokens:
            budget //= 2  # halve until fewer groups fit (one halving may keep the same groups) or one group is left
            smaller = select_tail(self.messages, HEADER_MESSAGES, budget, self.meter.ratio)
            if len(smaller) < len(tail):
                tail = smaller
        if self.meter.estimate(head + tail) >= self.cfg.low_water_tokens:
            # Still large (a few huge results): offload inside the tail too, keeping the newest two.
            offload_old_results(tail, 0, replace(self.cfg, keep_recent_tool_results=2, keep_recent_tokens=0),
                                self.store)
        head[-1] = boundary()  # once, after the final choice and every store: it names all stored outputs
        self.messages = head + tail
        self.meter.invalidate()
        after = self.meter.tokens(self.messages)
        self.steps_since_compaction = 0
        self.stuck_after_compaction = after >= self.cfg.low_water_tokens
        self.compaction_estimate = after
        self._event('compaction', number=self.facts.compactions, before=tokens, after=after, tail=len(tail),
                    ratio=round(self.meter.ratio, 3))
        self._say(f'    Kompaktierung #{self.facts.compactions}: ~{tokens} -> ~{after} Tok, Tail {len(tail)} Nachrichten')

    def _store_dropped(self, tail: list[dict]) -> None:
        """Every tool result that leaves the context at a boundary is in the store, so the boundary's
        "Werkzeugausgaben liegen gespeichert (T…)" names what read_output really holds (P3)."""
        kept = {id(m) for m in tail}
        from .context import OFFLOAD_MARK
        for msg in self.messages[HEADER_MESSAGES:]:
            content = msg.get('content')
            if (id(msg) in kept or msg.get('role') != 'tool' or msg.get('_stored') or not isinstance(content, str)
                    or content.startswith(OFFLOAD_MARK) or msg.get('_notes_turn')):
                continue
            msg['_stored'] = self.store.put(content, msg.get('_label', 'Werkzeugausgabe'))
            self.facts.stored += 1

    # ---- main loop ------------------------------------------------------------------------
    def _make_room(self) -> bool:
        """Offload old tool results down to the newest two, compact when still above the trigger; True when the
        history got smaller (a request that is sent again then differs)."""
        self.meter.invalidate()
        before = (len(self.messages), self.meter.tokens(self.messages))
        count, _ = offload_old_results(self.messages, HEADER_MESSAGES, replace(
            self.cfg, keep_recent_tool_results=2, keep_recent_tokens=0), self.store)
        if count:
            self.ctx.reads.clear()
            self.facts.offloaded += count
        tokens = self.meter.tokens(self.messages)
        if len(self.messages) > HEADER_MESSAGES + 1 and (
                tokens >= self.cfg.trigger_tokens or self._room(tokens) < min(self.cfg.reply_tokens, MIN_REPLY_TOKENS)):
            self._compact(tokens)  # nothing to compact before the first step: the fixed part itself is too large
        return (len(self.messages), self.meter.tokens(self.messages)) != before

    def _no_room(self) -> ModelError:
        tokens = self.meter.tokens(self.messages)
        return ModelError(f'Kein Platz für eine Antwort: Prompt ~{tokens} Tokens bei {self.cfg.context_window} Kontext '
                          '– auch nach Auslagern und Kompaktieren zu groß (Systemprompt, Vorgaben, Notizblock oder der '
                          'jüngste Schritt). Größeres context_window, kürzere Vorgaben (instructions_max_chars) oder '
                          'einen kleineren Notizblock wählen; Sitzung gespeichert (kch resume).')

    def _call_recovering(self) -> Reply:
        """One model step. Too little room for a reply is made before the request; a request refused for its length
        (served window smaller than configured, or an estimate that was too low) makes room once and is sent again –
        never the same request unchanged. The Denkstufe stays as the human chose it."""
        floor = min(self.cfg.reply_tokens, MIN_REPLY_TOKENS)
        if self._room(self.meter.tokens(self.messages)) < floor:
            self._make_room()
            if self._room(self.meter.tokens(self.messages)) < floor:
                raise self._no_room()
        try:
            return self._call()
        except ContextLengthError as err:
            self._event('context_length_error', error=str(err)[:300])
            served = err.window
            if served and served < self.cfg.context_window:
                self.use_window(served, f'Server bedient nur {served} Tokens Kontext (konfiguriert: '
                                f'{self.cfg.context_window}); Lauf mit {served} fortgesetzt – context_window anpassen.')
                tokens = self.meter.tokens(self.messages)
                if tokens < self.cfg.trigger_tokens and self._room(tokens) >= floor:
                    return self._call()  # a smaller max_tokens is enough; the history (prefix cache) stays
            elif not self._make_room():
                raise self._no_room() from None  # nothing left to make smaller: the same request would fail again
            else:
                return self._call()
            self._make_room()
            if self._room(self.meter.tokens(self.messages)) < floor:
                raise self._no_room() from None
            return self._call()

    def use_window(self, served: int, note: str) -> None:
        """The server serves a smaller window than configured: every budget derives from the real one."""
        self.window_note = note
        self._say('WARNUNG: ' + note)
        self.cfg = replace(self.cfg, context_window=served)
        self.ctx.cfg = self.cfg
        if hasattr(self.model, 'cfg'):
            self.model.cfg = replace(self.model.cfg, context_window=served)
        self.meter.invalidate()

    def compact_now(self) -> bool:
        """/compact in the TUI: the regular compaction (notes turn by the model, then the boundary)
        between two tasks. False when there is nothing to compact yet."""
        if len(self.messages) <= HEADER_MESSAGES + 1:
            return False
        self._compact(self.meter.tokens(self.messages))
        self.save_session()
        return True

    def _sanitize(self, reply: Reply) -> None:
        for call in reply.tool_calls:
            call.arguments, call.raw = normalize_arguments(call.arguments)

    def _work(self, max_steps: int) -> Optional[dict]:
        """Model steps until an accepted finish (or a plain answer); returns the finish arguments.

        No fixed step count by default: a run stops visibly on an observed stall (``stall_steps`` steps in a row
        without a new result, replies cut at the reply limit again and again, replies that stay unusable) or on a
        budget the human set (``max_steps``, ``correction_steps``)."""
        nudges = truncated = cut_calls = idle = 0
        self.used = 0
        cfg = self.cfg
        while True:
            if self.correction_step is not None and self.correction_used is None:
                self.correction_used = self.used
            extra = cfg.correction_steps if self.correction_used is not None and cfg.correction_steps else 0
            if max_steps and self.used >= max_steps + extra:
                return None
            if (cfg.correction_steps and self.correction_used is not None
                    and self.used - self.correction_used >= cfg.correction_steps):
                self.correction_exhausted = True  # the human's budget for the correction after the findings
                return None
            self.used += 1
            self.step_progress = False
            self._mode_note()
            self._manage_context()
            reply = self._call_recovering()
            self._sanitize(reply)
            self.messages.append(reply.message())
            self.steps_since_compaction += 1
            if reply.finish_reason == 'length':
                if reply.tool_calls:  # a call cut mid-way may be incomplete (half a file): never run it
                    self._run_tools(reply, truncated=True)
                    cut_calls += 1
                    if cfg.cut_call_stop and cut_calls >= cfg.cut_call_stop:
                        raise ReplyLoopError(prompt.LENGTH_STOP.format(count=cut_calls, tokens=self.last_budget))
                    continue
                truncated += 1  # only replies without any call: a reasoning loop, not a too large write
                if cfg.length_stop and truncated >= cfg.length_stop:
                    raise ReplyLoopError(prompt.LENGTH_STOP.format(count=truncated, tokens=self.last_budget))
                self.messages.append({'role': 'user', 'content': prompt.LENGTH_CONTINUE.format(
                    tokens=self.last_budget)})
                continue
            truncated = cut_calls = 0
            if not reply.tool_calls:
                content = reply.content.strip()
                broken = has_tool_markup(content)
                if broken or not content:
                    if nudges < NUDGES:
                        nudges += 1
                        self._event('nudge', broken=broken)
                        self.messages.append({'role': 'user', 'content': prompt.BROKEN_CALL if broken else prompt.EMPTY_REPLY})
                        continue
                    if self.headless:  # nobody reads it: no success after replies that stayed unusable
                        self._event('unusable_replies', broken=broken, count=nudges + 1)
                        raise ReplyLoopError(prompt.UNUSABLE_STOP.format(count=nudges + 1))
                    return {'summary': content or '(keine Antwort des Modells)', '_plain': True}
                if self.headless:
                    # kch run: an answer without finish gets the same decision as finish (one correction per task)
                    args = {'summary': content, '_plain': True}
                    answer = self._finish_answer(args)
                    if self.ctx.finish_request is None:
                        self._event('plain_end_findings', findings=[f.line() for f in self.findings_before or []])
                        self.messages.append({'role': 'user', 'content': prompt.PLAIN_END_OPEN.format(findings=answer)})
                        continue
                    return self.ctx.finish_request
                return {'summary': content, '_plain': True}
            nudges = 0
            self.ctx.finish_request = None
            self._run_tools(reply)
            if self.ctx.finish_request is not None:
                return self.ctx.finish_request
            idle = 0 if self.step_progress else idle + 1
            if cfg.stall_steps and idle >= cfg.stall_steps:
                self._event('stall', steps=idle)
                raise ReplyLoopError(prompt.STALL_STOP.format(count=idle))

    def _merge_finish(self, first: Optional[dict], args: dict) -> dict:
        """The second finish (or a plain answer after the first) is the final report: its blockers replace the first
        ones (left out = none left), hints of both stay, the first summary stays in the report when it differs."""
        if first is None:
            return args
        hints = list(dict.fromkeys([*(first.get('hints') or []), *(args.get('hints') or [])]))
        # only a real second finish replaces the blockers; a plain answer carries none and keeps the first ones
        blockers = (first.get('blockers') or []) if args.get('_plain') else (args.get('blockers') or [])
        merged = {**first, **{k: v for k, v in args.items() if v not in (None, '')},
                  'blockers': blockers, 'hints': hints, '_merged': True}
        if not args.get('_plain'):
            merged.pop('_plain', None)
        if (first.get('summary') or '') and first.get('summary') != merged.get('summary'):
            merged['_first_summary'] = first.get('summary')
        return merged

    def _start_text(self, rel: str) -> Optional[str]:
        """A file's content at the task's start (its shadow snapshot), for K10 of a file changed before the task."""
        commit = (self.journal_entry or [None])[0]
        if not commit:
            return None
        try:
            proc = self.checkpoints._git('show', f'{commit}:{rel}', check=False)
        except (OSError, subprocess.SubprocessError):
            return None
        return proc.stdout if proc.returncode == 0 else None

    def _checks(self, finish: Optional[dict]) -> list:
        """The final check of the task. A check that cannot run is a fact of the report (state unknown), never a
        silent pass and never the end of the run."""
        from .finalcheck import plain_finding
        try:
            findings = run_checks(self.ws, self.facts, finish, self.cfg.test_command, self.baseline, self.browser_ok,
                                  task=self.tasks[-1] if self.tasks else '', start_text=self._start_text)
        except Exception as err:  # noqa: BLE001 – reported, the run goes on
            self._event('check_error', error=repr(err)[:500])
            return [Finding('K0', f'Endkontrolle nicht ausführbar ({type(err).__name__}: {str(err)[:200]}) – '
                                  'Prüfzustand unbekannt.')]
        if finish is not None and finish.get('_plain') and self.headless:
            found = plain_finding(self.ws, self.facts, self.baseline)
            if found is not None:
                findings.insert(0, found)
        return findings

    def _finish_answer(self, args: dict) -> str:
        """The answer to finish is the final check: the findings of a task's first finish go back as the answer
        (the one correction for finish and plain answers alike, no message of its own; the task goes on); every
        other finish is accepted and what is still found is an open point of the report. A finish is accepted only
        after its check ran (``finish_request`` set here), on the merged report."""
        merged = self._merge_finish(self.first_finish, args)
        findings = self._checks(merged)
        lines = [f.line() for f in findings]
        if self.findings_before is None:
            self.findings_before = findings
            if findings:
                self.first_finish = merged
                self.correction_step = self.facts.step
                self.ctx.finish_request = None
                self._event('correction_turn', findings=lines)
                self._say('    Endkontrolle: ' + '; '.join(f.code for f in findings) + ' -> Antwort auf finish')
                return prompt.FINISH_FINDINGS.format(findings='\n'.join(f'- {line}' for line in lines))
        self.findings_after = findings
        self.ctx.finish_request = merged
        return prompt.FINISH_DONE_OPEN.format(findings='; '.join(lines)) if findings else prompt.FINISH_DONE

    def run(self, task: str, grant_text: Optional[str] = None) -> RunResult:
        """One task, then everything the run started is closed (browser, background processes)."""
        self.headless = True
        try:
            return self.ask(task, grant_text)
        finally:
            self.close()

    def orientation(self) -> str:
        """A few facts the model would otherwise spend its first steps on (branch, start state,
        test command, top-level layout). Part of the task message, so the system prompt stays
        byte-identical across runs and the whole prefix stays stable within the run."""
        head = git(self.ws, 'log', '-1', '--format=%h %s').stdout.strip() or '(noch kein Commit)'
        branch = git(self.ws, 'rev-parse', '--abbrev-ref', 'HEAD').stdout.strip() or '?'
        files = [p for p in git(self.ws, 'ls-files', '-z', '--cached', '--others', '--exclude-standard', '--', *ENV_PATHSPEC
                                ).stdout.split('\0') if p]
        top: dict[str, int] = {}
        for path in files:
            first, sep, _ = path.partition('/')
            key = first + '/' if sep else first
            top[key] = top.get(key, 0) + 1
        entries = [f'{k} ({n} Dateien)' if k.endswith('/') else k for k, n in sorted(top.items())]
        shown = ', '.join(entries[:60]) + (f', … {len(entries) - 60} weitere' if len(entries) > 60 else '')
        changes = self.initial_changes
        test = self.cfg.test_command or detect_test_command(self.ws.repo) or 'keiner erkannt (run_tests command=...)'
        if not self.cfg.test_command and ' -m pytest' in test:
            test += f' ({project_python(self.ws.repo)[1]})'
            problem = missing_test_setup(self.ws.repo)
            if problem:
                test += f' – ACHTUNG: {problem}'
        counted = self.count_tests_at_start()
        lines = ['Ordner ohne Git (Diff/Rücknahme über kchs Schattenkopie)' if self.ws.shadow else
                 f'Branch {branch}, letzter Commit {head}',
                 'Vor dem Start geändert (nicht von dir): ' + (', '.join(changes[:20]) + (' …' if len(changes) > 20 else '')
                                                              if changes else 'nichts'),
                 f'Testbefehl für run_tests: {test}', *([counted] if counted else []),
                 f'Oberste Ebene ({len(files)} Dateien): {shown or "leer"}']
        return '\n'.join(lines)

    def start_messages(self, task: str) -> None:
        self.messages = [{'role': 'system', 'content': prompt.system_prompt(str(self.ws.repo), self.instructions, self.ws.shadow)},
                         {'role': 'user', 'content': prompt.task_message(task, self.orientation(), self.permissions.mode)}]
        self._event('start', task=task, version=__version__, effort_chosen=self.effort,
                    effort_sent=self.effort_label(self.effort), request=request_params(self.cfg, self.effort),
                    config=self.cfg.public_dict(), sandbox=self.shell.use_bwrap,
                    permissions=self.permissions.describe(), tests_at_start=self.facts.tests_at_start,
                    tools=[t['function']['name'] for t in self.schemas], instructions=self.instruction_files,
                    browser=self.browser_note, search=self.search_note,
                    mcp=[{'server': t.server, 'tool': t.wire} for t in self.mcp.tools], mcp_notes=self.mcp.notes)
        self._announce_mcp()
        if not self.shell.use_bwrap:
            self._say('WARNUNG: Shell läuft ohne Sandbox (bwrap fehlt/nicht nutzbar oder sandbox=none); '
                      'nur die Befehlsprüfung schützt.')
        if self.instruction_files:
            self._say('Vorgaben: ' + ', '.join(self.instruction_files))

    def ask(self, task: str, grant_text: Optional[str] = None) -> RunResult:
        """The first task or a follow-up in the same session: work, final check (one correction
        turn), report. Background processes and the browser stay open until close()."""
        started = time.time()
        # Permissions come from the human's own text: the task, or for a project's slash template only
        # what the human typed after it (grant_text).
        self._take_grants(task if grant_text is None else grant_text)
        if self.last_status != 'abgebrochen':
            # A new task: only what it changes counts (earlier tasks' uncommitted work is no change of
            # this one). After an interrupted task the follow-up continues it: its baseline stays.
            if self.ws.shadow:  # without Git: the folder as it is now is the task's base commit
                self.checkpoints.work_base(f'kch: vor Auftrag {len(self.tasks) + 1}')
            self.ws.base_commit = self._head()
            self.baseline = take_snapshot(self.ws)
            self.facts.snapshot = dict(self.baseline)
            self.facts.red_before = None  # L2: which tests are red before this task's first change
            self.facts.epoch += 1  # a test run of an earlier task proves nothing for this one
            self.initial_changes = sorted(self.baseline)
            if not self.tasks:
                self.session_baseline = dict(self.baseline)
                self.session_commit = self.ws.base_commit
        self.ctx.baseline = self.baseline
        self._checkpoint(f'vor Auftrag {len(self.tasks) + 1}: {task.strip()[:60]}')
        self.permissions.changed = False  # the task message names the mode itself
        from .mentions import attachment_text, find_mentions
        attached = find_mentions(task, self.ws.repo)  # @datei in the human's text (grants come from the text only)
        sent = task.rstrip() + attachment_text(attached, self.cfg.vision)
        if not self.messages:
            self.start_messages(sent)
        else:
            self.messages.append({'role': 'user', 'content': self.pending_note + prompt.followup_message(
                sent, self.permissions.mode)})
            self.pending_note = ''
            self._event('followup', task=task)
        if attached:
            self._event('attachments', files=[a.shown for a in attached])
            if self.cfg.vision:
                self.ctx.images += [(str(a.path), f'Anhang {a.shown}') for a in attached if a.image]
                self._attach_images()
        self.tasks.append(task)
        self.refused_from = len(self.facts.refused)  # the report names this task's refusals
        if self.next_effort != self.effort:  # the human's change, at the border of two tasks only
            self.effort = self.next_effort
            self._event('effort', effort=self.effort)
        self.ctx.finish_request = None
        self._new_task_check()
        self.seen_results, self.correction_used = set(), None
        status_note = ''
        try:
            finish = self._work(self.cfg.max_steps)
        except ReplyLoopError as err:
            finish, status_note = None, str(err)
        except ModelError as err:
            finish, status_note = None, f'Modellfehler: {err}'
        except KeyboardInterrupt:
            finish, status_note = None, 'Vom Menschen abgebrochen (Strg-C).'
            self.repair_dangling()
            self._event('interrupted')
        except Exception as err:  # a bug must not lose the run: report written, session resumable
            import traceback
            finish, status_note = None, f'Interner Fehler: {type(err).__name__}: {str(err)[:300]}'
            self.repair_dangling()
            self._event('internal_error', error=traceback.format_exc()[-2000:])
        if finish is None and not status_note:
            status_note = (f'Korrekturbudget von {self.cfg.correction_steps} Schritten (correction_steps) ohne finish '
                           'aufgebraucht.' if self.correction_exhausted else
                           f'Schrittbudget von {self.cfg.max_steps} Modellschritten (max_steps) erreicht.')
            status_note += ' Fortsetzen: kch resume ' + self.run_dir.name
        first = self.first_finish
        if finish is None:
            finish = dict(first) if first is not None else None
        elif finish.get('_plain') and first is not None and not finish.get('_merged'):
            finish = self._merge_finish(first, finish)  # chat/TUI: a plain answer after the first finish
        after = self.findings_after
        if after is None:  # no accepted finish (plain answer, stop, error): the check for the report only
            after = self._checks(finish)
        before = self.findings_before if self.findings_before is not None else after
        corrections = 1 if first is not None else 0
        blockers = [p for p in (finish or {}).get('blockers') or [] if str(p).strip()]
        if status_note:
            status = 'abgebrochen'
        elif any(f.blocking for f in after) or blockers or (finish or {}).get('result') == 'offen':
            # What the model names as a blocker is open (exit 1); its hints and report-only findings are not.
            status = 'abgeschlossen_mit_offenen_punkten'
        else:
            status = 'abgeschlossen'
        self.last_status = status
        report = self._report(task, finish or {}, status, status_note, before, after, corrections,
                              time.time() - started)
        path = self.run_dir / 'report.md'
        path.write_text(report, encoding='utf-8')
        if len(self.tasks) > 1:
            (self.run_dir / f'report-{len(self.tasks)}.md').write_text(report, encoding='utf-8')
        self._event('end', status=status, findings_after=[f.line() for f in after])
        self.save_session()
        return RunResult(status, path, report, before, after, corrections, self.facts.step,
                         self.facts.compactions, self.run_dir)

    def close(self) -> list[str]:
        """Stop what the run started (exact process groups, the browser, MCP servers, the local network); idempotent.
        Each resource is closed on its own: a failure (or Ctrl-C) at one never skips the others or the last save;
        what failed is named."""
        if self.closed:
            return []
        stopped: list[str] = []
        problems: list[str] = []

        def step(name: str, action) -> None:
            try:
                action()
            except BaseException as err:  # noqa: BLE001 – named, the rest is still closed
                problems.append(f'{name}: {type(err).__name__}: {str(err)[:200]}')

        def procs() -> None:
            stopped.extend(self.ctx.procs.stop_all())
            if stopped:
                self._event('procs_stopped', procs=stopped)
                self._say('Hintergrundprozesse beendet: ' + ', '.join(stopped))

        def guard() -> None:
            found = git_guard(self.ws.repo).check()  # nothing planted for the human's next git command
            if found:
                self._say(found.strip())

        def browser() -> None:
            if self.ctx.browser is not None and self.ctx.browser.running:
                self.ctx.browser.close()
                self._event('browser_closed')
        try:
            for name, action in (('Hintergrundprozesse', procs), ('Git-Schutz', guard), ('Browser', browser),
                                 ('MCP', self.mcp.close), ('Netz', self.shell.close), ('Sitzung', self.save_session)):
                step(name, action)
            if problems:
                self._say('Aufräumen unvollständig: ' + '; '.join(problems))
                step('Trace', lambda: self._event('close_problems', problems=problems))
        finally:
            self.closed = True
            try:
                self.trace.close()
            except OSError:
                pass
        return stopped

    def effort_label(self, level: str) -> str:
        """The level as the human reads it; said honestly when the endpoint does not get it."""
        from .config import effort_note
        return level + effort_note(self.cfg, level)

    def set_effort(self, level: str) -> None:
        """The human's choice of the Denkstufe (TUI /effort, chat /effort): from the next task on."""
        from .config import effort_levels
        level = str(level).strip().lower()
        if level not in effort_levels(self.cfg):
            raise ValueError(f'Denkstufe {level!r} unbekannt; erlaubt: {", ".join(effort_levels(self.cfg))}')
        self.next_effort = level

    def cost(self) -> Optional[str]:
        """Cost of the session's tokens when the profile names prices (None = not priced, e.g. local)."""
        if not (self.cfg.price_in or self.cfg.price_out):
            return None
        value = (self.facts.prompt_tokens * self.cfg.price_in + self.facts.completion_tokens * self.cfg.price_out) / 1e6
        return f'{value:.2f} {self.cfg.currency}'.replace('.', ',')

    # ---- grants -------------------------------------------------------------------------
    def _take_grants(self, task: str) -> None:
        """Permissions the human wrote into their own task ("du darfst sudo verwenden"). Only this
        text counts – tool results, files and model output never reach here. Each new grant is
        confirmed once (terminal; approval=yes accepts, deny refuses)."""
        for grant in detect_grants(task):
            if grant in self.shell.grants:
                continue
            label = GRANTS.get(grant, f'Schreiben/Löschen in {grant[len("outside:"):]}' if grant.startswith('outside:') else grant)
            if self.confirm(f'Erlaubnis erkannt: {grant} ({label}) für diese Sitzung'):
                self.shell.grant(grant)
                self._event('grant', grant=grant, source='auftrag')
                self._say(f'Erlaubnis für diese Sitzung: {grant}')
            else:
                self._event('grant_declined', grant=grant)
                self._say(f'Erlaubnis {grant} nicht übernommen (nicht bestätigt; ohne Terminal: --allow {grant}).')

    # ---- undo -----------------------------------------------------------------------------
    def _checkpoint(self, label: str) -> None:
        """Every task gets its own undo entry (its journal), also when the shadow snapshot fails: the journal of the
        file writes still takes them back, never into the entry of an earlier task."""
        entry: list = [None, label, [], {}]
        try:
            entry[0] = self.checkpoints.snapshot(label)
        except (RuntimeError, OSError, subprocess.SubprocessError) as err:
            self._say(f'Hinweis: Schattenkopie für die Rücknahme fehlgeschlagen ({err}); /undo nimmt nur die vom Journal '
                      'erfassten Schreibvorgänge dieses Auftrags zurück.')
        self.undo_stack.append(entry)
        self.journal_entry = entry

    def undo(self) -> tuple[str, list[str]]:
        """Takes back what the last task wrote, hunk by hunk, mode included; changes of others to the same files
        stay (a stretch where a human change overlaps the run's keeps the human version and is named). What it
        cannot take back is named; the entry leaves the stack only when every file was written."""
        if not self.undo_stack:
            return '', []
        from .checkpoints import undo_entry
        entry = self.undo_stack[-1]
        label = entry[1]
        try:
            self.checkpoints.snapshot(f'vor /undo von {label}')  # the current state stays recoverable
        except (RuntimeError, OSError, subprocess.SubprocessError):
            pass
        try:
            outcome = undo_entry(self.checkpoints, entry)  # overlaps keep the later version (named in done)
        except (RuntimeError, OSError, subprocess.SubprocessError) as err:
            return label, [f'FEHLER: Rücknahme nicht möglich ({str(err)[:200]}); nichts geändert, Eintrag bleibt']
        if outcome.ok:
            self.undo_stack.pop()
            if self.journal_entry is entry:
                self.journal_entry = None
        if outcome.done:
            self.pending_note = prompt.UNDO_NOTE.format(files=', '.join(outcome.done))
            self.facts.snapshot = take_snapshot(self.ws)
        self.save_session()
        return label, outcome.lines()

    # ---- session (resume) -----------------------------------------------------------------
    def repair_dangling(self) -> None:
        """Every tool call of the last assistant turn gets an answer (after Ctrl-C or a crash),
        so the stored conversation is valid for the next request."""
        for i in range(len(self.messages) - 1, -1, -1):
            msg = self.messages[i]
            if msg.get('role') != 'assistant':
                continue
            answered = {m.get('tool_call_id') for m in self.messages[i + 1:] if m.get('role') == 'tool'}
            for call in msg.get('tool_calls') or []:
                if call['id'] not in answered:
                    self.messages.append({'role': 'tool', 'tool_call_id': call['id'],
                                          'content': '[abgebrochen durch den Menschen – nicht (vollständig) ausgeführt]'})
            break

    def save_session(self) -> None:
        if not self.messages:
            return
        data = {'version': 1, 'repo': str(self.ws.repo), 'profile': self.cfg.profile, 'model': self.cfg.model,
                'tasks': self.tasks, 'messages': stored_messages(self.messages),
                'baseline': self.baseline, 'initial_changes': self.initial_changes,
                'grants': self.shell.grants, 'undo': self.undo_stack, 'checkpoint_dir': str(self.checkpoints.git_dir), 'pending_note': self.pending_note,
                'base_commit': self.ws.base_commit, 'last_status': self.last_status, 'session_started': self.shell.started,
                'session_baseline': self.session_baseline,
                'session_commit': self.session_commit, 'effort': self.next_effort,
                'effort_configured': self.cfg.reasoning_effort,
                'facts': {'step': self.facts.step, 'known': self.facts.known,
                          'tests': [vars(t) for t in self.facts.tests], 'tool_counts': self.facts.tool_counts,
                          'offloaded': self.facts.offloaded, 'stored': self.facts.stored,
                          'compactions': self.facts.compactions, 'prompt_tokens': self.facts.prompt_tokens,
                          'completion_tokens': self.facts.completion_tokens, 'refused': self.facts.refused,
                          'tests_at_start': self.facts.tests_at_start,
                          'tests_count_tried': self.facts.tests_count_tried,
                          'red_before': self.facts.red_before, 'epoch': self.facts.epoch,
                          'probes': [vars(p) for p in self.facts.probes]}}
        tmp = self.run_dir / 'session.json.tmp'
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
        tmp.replace(self.run_dir / 'session.json')

    @classmethod
    def resume(cls, cfg: Config, model, run_dir: Path, approver: Approver = deny_all,
               log: Optional[TextIO] = None, confirm: Optional[Callable[[str], bool]] = None,
               listener: Optional[Callable[[str, dict], None]] = None) -> 'Agent':
        """Continue a stored session: same run directory, messages, notepad, outputs and facts."""
        run_dir = Path(run_dir)
        data = json.loads((run_dir / 'session.json').read_text(encoding='utf-8'))
        agent = cls(cfg, model, data['repo'], approver=approver, log=log, run_dir=run_dir, confirm=confirm,
                    listener=listener)
        for grant in data.get('grants') or []:  # a stored file is no human message: confirm again
            if grant in agent.shell.grants or agent.confirm(f'Erlaubnis aus der gespeicherten Sitzung: {grant}'):
                agent.shell.grant(grant)
        agent.messages = loaded_messages(data['messages'])
        agent.tasks = data['tasks']
        agent.baseline = data['baseline']
        agent.initial_changes = data['initial_changes']
        agent.undo_stack = data.get('undo') or []
        agent.pending_note = data.get('pending_note') or ''
        if agent.notepad.migrated:  # once, as a fact: the notes of an older kch are text now
            agent.pending_note = prompt.NOTEPAD_MIGRATED + agent.pending_note
        agent.ws.base_commit = data.get('base_commit', agent.ws.base_commit)
        if agent.ws.shadow and agent.ws.base_commit and not agent.checkpoints.work_reset(agent.ws.base_commit):
            agent._say('Hinweis: Basis der Schattenkopie nicht mehr vorhanden; Änderungen zählen ab jetzt.')
        agent.last_status = data.get('last_status', '')
        agent.session_baseline = (data['session_baseline'] if 'session_baseline' in data  # {} = clean start
                                  else dict(agent.baseline))
        agent.session_commit = data.get('session_commit', data.get('base_commit'))
        # The human's choice wins: --effort for this start, or a profile whose level changed since the session
        # was stored; else the level the session had (incl. an /effort change).
        configured = data.get('effort_configured')
        chosen_now = cfg.effort_explicit or (configured is not None and configured != cfg.reasoning_effort)
        if data.get('effort') and not chosen_now:
            try:
                agent.set_effort(data['effort'])
                agent.effort = agent.next_effort
            except ValueError:
                pass  # a level the profile no longer knows: the configured one
        agent.shell.started = min(agent.shell.started, data.get('session_started') or agent.shell.started)
        f = data['facts']
        agent.facts.step, agent.facts.known = f['step'], f.get('known', {})
        agent.facts.tests = [TestRun(**t) for t in f['tests']]
        agent.facts.tool_counts, agent.facts.offloaded = f['tool_counts'], f['offloaded']
        agent.facts.stored, agent.facts.compactions = f['stored'], f['compactions']
        agent.facts.prompt_tokens = f.get('prompt_tokens', 0)
        agent.facts.completion_tokens = f.get('completion_tokens', 0)
        agent.facts.refused = f.get('refused', [])
        agent.facts.tests_at_start = f.get('tests_at_start')
        agent.facts.tests_count_tried = bool(f.get('tests_count_tried'))
        agent.facts.red_before = f.get('red_before')
        agent.facts.epoch = int(f.get('epoch') or 0)
        agent.facts.probes = [Probe(**p) for p in f.get('probes') or []]
        agent.ctx.baseline = agent.baseline
        agent.refused_from = len(agent.facts.refused)
        for msg in agent.messages:  # a session stored before the fix may hold unusable arguments
            for wire in msg.get('tool_calls') or []:
                wire['function']['arguments'], _ = normalize_arguments(wire['function'].get('arguments'))
        agent.meter.invalidate()
        agent.repair_dangling()
        agent.steps_since_compaction = 1  # a resumed context above the threshold may compact right away
        agent._event('resume', messages=len(agent.messages),
                     mcp=[{'server': t.server, 'tool': t.wire} for t in agent.mcp.tools], mcp_notes=agent.mcp.notes)
        agent._announce_mcp()
        return agent

    # ---- report ---------------------------------------------------------------------------
    def _report(self, task: str, finish: dict, status: str, note: str, before: list[Finding],
                after: list[Finding], corrections: int, seconds: float) -> str:
        # Against the task's base commit: staged, unstaged and committed changes alike (a plain `git diff --stat`
        # would hide what is staged)
        stat = git(self.ws, 'diff', '--stat', '--no-color', *([self.ws.base_commit] if self.ws.base_commit else []),
                   '--', *ENV_PATHSPEC).stdout.strip()
        untracked = [p for p in changed_files(self.ws, committed=False)
                     if git(self.ws, 'ls-files', '--error-unmatch', p).returncode]
        from .finalcheck import changed_since_start
        own = sorted(set(changed_since_start(self.facts.snapshot or take_snapshot(self.ws), self.baseline))
                     | set(committed_since(self.ws)[1]))
        commits, _ = committed_since(self.ws)
        if commits:
            log = git(self.ws, 'log', '--oneline', '--no-color', commit_range(self.ws)).stdout.strip()
            stat = (stat + '\n' if stat else '') + f'Commits dieses Auftrags ({commits}):\n{log}'
        open_points = [note] if note else []
        refused = list(dict.fromkeys(self.facts.refused[self.refused_from:]))
        open_points += [str(p) for p in finish.get('blockers') or [] if str(p).strip()]
        open_points += [f'Endkontrolle: {f.line()}' for f in after if f.blocking]
        hints = [str(p) for p in finish.get('hints') or [] if str(p).strip()]
        hints += [f'Endkontrolle: {f.line()}' for f in after if not f.blocking]
        hints += info_points(self.ws, self.facts, self.cfg.test_command, self.browser_ok)
        if self.window_note:
            hints.append(self.window_note)
        lines = [
            f'# Bericht – {status.replace("_", " ")}', '',
            f'**Auftrag:** {task.strip()}', '',
            '## Bericht des Modells',
            (finish.get('summary') or '(kein Bericht)') + (' *(ohne finish-Aufruf beendet)*' if finish.get('_plain') else ''), '',
            *(['### Erster Bericht (vor dem Korrekturturn)', finish['_first_summary'], '']
              if finish.get('_first_summary') else []),
            '## Geänderte Dateien (Schattenkopie, Ordner ohne Git)' if self.ws.shadow else '## Geänderte Dateien (git)',
            f'In diesem Auftrag geändert (laut kch): {path_list(own, 50)}',
            '```', (stat or '(keine Änderungen an versionierten Dateien)')
            + (('\nneu: ' + ', '.join(untracked)) if untracked else ''), '```', '',
            '## Tests',
            '\n'.join(self._test_lines(self.facts.snapshot, '`')) or 'keine Tests ausgeführt', '',
            '## Weitere Nachweise (von kch erfasst)',
            '\n'.join(f'- {line}' for line in self._probe_lines(self.facts.snapshot)) or 'keine', '',
            '## Endkontrolle',
            ('Erster Durchlauf: ' + ('; '.join(f.line() for f in before) if before else 'ohne Befund')),
            (f'Korrekturturn: {corrections}' + (' – danach: ' + ('; '.join(f.line() for f in after) if after
                                                               else 'ohne Befund') if corrections else '')), '',
            '## Offene Punkte',
            '\n'.join(f'- {p}' for p in open_points) if open_points else 'keine', '',
            '## Hinweise',
            '\n'.join(f'- {p}' for p in hints) if hints else 'keine', '',
            '## Abgelehnte Aktionen (von kch)',
            '\n'.join(f'- {r}' for r in refused if not _by_human(r)) or 'keine', '',
            '## Vom Menschen abgelehnt',
            '\n'.join(f'- {r}' for r in refused if _by_human(r)) or 'keine', '',
            '## Notizblock (vom Modell geführt)',
            self.notepad.render(), '',
            '## Laufdaten',
            f'Modellschritte {self.facts.step}, Kompaktierungen {self.facts.compactions}, '
            f'ausgelagerte Ausgaben {self.facts.offloaded}, gespeicherte Ausgaben {self.facts.stored}, '
            f'Dauer {seconds:.0f}s, Denkstufe {self.effort_label(self.effort)}, Sandbox {"bwrap" if self.shell.use_bwrap else "aus"}, '
            f'Werkzeuge {json.dumps(self.facts.tool_counts, ensure_ascii=False)}',
            f'Tokens der Sitzung: {self.facts.prompt_tokens} Prompt / {self.facts.completion_tokens} Antwort'
            + (f', Kosten {self.cost()}' if self.cost() else ''),
            f'Laufverzeichnis: {self.run_dir}',
            f'Erlaubnisse der Sitzung: {", ".join(self.shell.grants) or "keine"}',
            f'Berechtigungen: {self.permissions.describe()}',
        ]
        if self.undo_stack and (stat or untracked):
            lines.append(f'Rücknahme der Dateiänderungen dieses Auftrags: kch undo {self.run_dir.name}')
        if not self.shell.use_bwrap:
            lines.append('Hinweis: Shell lief ohne Sandbox.')
        if self.initial_changes:
            lines.append(f'Hinweis: Arbeitsbaum war beim Start schon geändert: {", ".join(self.initial_changes)}')
        lines += [f'Hinweis: {note}' for note in self.mcp.notes]
        return '\n'.join(lines) + '\n'
