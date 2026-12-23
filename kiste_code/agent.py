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
from .checkpoints import Checkpoints, UndoOutcome, entry_to_undo, nothing_to_undo, undo_entry, undo_plan, wrote_nothing
from .config import ESTIMATE_CHARS_PER_TOKEN, REPLY_DIVISOR, Config
from .context import (BOUNDARY_LISTS_CHARS, Meter, condense_tool_result, estimate_tokens, offload_old_results,
                      select_tail, tools_chars)
from .facts import test_counts
from .finalcheck import Finding, changed_since_start, info_points, run_checks
from .gitguard import own_git
from .instructions import DirectoryHints, project_instructions
from . import __version__
from .model import ContextLengthError, ModelError, Reply, has_tool_markup, normalize_arguments, request_params
from .notepad import Notepad
from .procs import ProcessManager
from .sandbox import GRANTS, Approver, Shell, Workspace, deny_all, detect_grants, git_guard
from .storage import OutputStore, split_lines
from .tools import (EMPTY_TREE, ENV_PATHSPEC, Probe, RunFacts, StagedChanges, TestRun, ToolContext, ToolError, at_rev, build_registry, changed_files, commit_range, committed_since,
                    detect_test_command, file_hash, file_text, git, git_env, missing_test_setup, path_list, project_python, read_finish,
                    take_snapshot)
from .mcp import MCPHub, specs_from_config
from .mentions import ATTACHED_HEAD
from .prompt import FOLLOWUP_HEAD, ORIENTATION_HEAD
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
            return (f'folder without Git with more than {SHADOW_WARN_FILES} files: the shadow copy before every task takes '
                    'time and uses space in the state directory – choose a subfolder, add a .gitignore or run git init.')
    return ''



MIN_RESULT_CHARS = 1000  # what every tool result of a step may show, however little of its budget is left
TASK_MIN_CHARS = 2000  # a very long task text keeps at least this much (beginning and end) at a compaction
BOUNDARY_STAT_FILES = 40  # files of the diff stat and new files named at the boundary (H4)
COLLECT_TIMEOUT_S = 120  # kcode's own count at the start (pytest --collect-only), not a limit of the model


def _by_human(refusal: str) -> bool:
    """A refusal the human gave (answered no to a question), not one of kcode's permission checks."""
    # The second form is the German text of sessions stored before the translation.
    return ('Refused: the human did NOT agree' in refusal
            or 'Abgelehnt: Der Mensch hat NICHT zugestimmt' in refusal)

IMAGE_REF = 'kcode-file:'  # session.json keeps the image's path, not its bytes (L5); resume reads the file again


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
                    msg['content'] = f'[image no longer present: {msg["_image"]}]'
                    break
    return messages


class ReplyLoopError(ModelError):
    """The run stopped visibly on an observed stall (replies cut at the limit again and again, steps without any new
    result, replies that stay unusable); the session stays resumable."""


def _result_importance(label: str, core: str) -> int:
    """Order cores at the boundary by usefulness: errors/tests/edits before plain reads."""
    low = f'{label} {core}'.lower()
    if label.startswith('notes_write('):  # the notepad itself stands in the boundary
        return 4
    if core.lower().startswith('error:') or 'refused' in low or 'failed' in low or ' red' in low:
        return 0
    if any(name in label for name in ('edit_file', 'write_file', 'multi_edit', 'apply_patch', 'run_tests', 'git_diff')):
        return 1
    if any(name in label for name in ('read_file', 'search', 'glob', 'outline', 'read_output', 'git_status',
                                      'git_log')):
        return 3
    return 2


def _cut_notes(call) -> str:
    """The text of a notes_write call that was cut or came as broken JSON, as far as it was written."""
    raw = call.arguments if isinstance(call.arguments, str) else json.dumps(call.arguments)
    if call.name != 'notes_write' or not (m := re.search(r'"text"\s*:\s*"((?:[^"\\]|\\.)*)', raw, re.S)):
        return ''
    try:
        return json.loads(f'"{m.group(1)}"', strict=False).strip()
    except ValueError:
        return m.group(1).strip()


# The status of a task as a session stored before 0.6 has it.
_OLD_STATUS = {'abgeschlossen': 'completed', 'abgeschlossen_mit_offenen_punkten': 'completed_with_open_points',
               'abgebrochen': 'aborted'}


def argument_lines(value, name: str = '') -> list[str]:
    """All arguments of a tool call for the human's approval: "path: a.py", a text of several lines indented below its
    name, a nested value as "edits.1.old_string: …"."""
    if isinstance(value, (dict, list)) and (value or not name):
        items = value.items() if isinstance(value, dict) else enumerate(value, 1)
        return [line for key, item in items for line in argument_lines(item, f'{name}.{key}' if name else str(key))]
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return [f'{name}:', *(f'  {line}' for line in text.split('\n'))] if '\n' in text else [f'{name}: {text}']


@dataclass
class RunResult:
    status: str  # completed | completed_with_open_points | aborted (also in `--json` and the stored session)
    report_path: Path
    report: str
    findings_before: list = field(default_factory=list)
    findings_after: list = field(default_factory=list)
    correction_turns: int = 0
    steps: int = 0
    compactions: int = 0
    run_dir: Optional[Path] = None
    files: list[str] = field(default_factory=list)  # what the task changed, also by commit (report, `--json`)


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
            raise RuntimeError(f'{self.ws.repo} is not a folder; allowed: an existing project folder')
        # First of all: from here on kcode's own programs and git calls are kept apart from the project.
        from .permissions import Permissions
        self.shell = Shell(self.ws, cfg.sandbox, cfg.sandbox_network, cfg.shell_timeout_s, approver,
                           hide=cfg.sandbox_hide, writable=cfg.sandbox_writable, grants=cfg.grants,
                           permissions=Permissions.from_config(cfg, self.ws.repo))
        # Undo: a shadow-Git snapshot before every task (kcode run and chat alike), never git stash.
        self.checkpoints = Checkpoints(self.ws.repo, cfg.runs_dir().parent / 'checkpoints')
        if git(self.ws, 'rev-parse', '--is-inside-work-tree').returncode:
            # Any folder works: without its own Git, kcode's shadow copy is its Git for diff, final check and
            # undo. Not the home directory or / as a whole (a copy of everything, never a project).
            if self.ws.repo in (Path.home().resolve(), Path('/')):
                raise RuntimeError(f'{self.ws.repo} is the home directory or / and no project; allowed: a '
                                   'project folder (choose a subfolder or run git init there)')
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
        for note in self.shell.notes:
            self._say('Note: ' + note)
        if getattr(self, 'shadow_note', ''):
            self._say('Note: ' + self.shadow_note)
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
        self.registry.tools['finish'].prepare = self._read_finish
        self.schemas = self.registry.schemas()  # fixed for the whole run (prefix cache)
        self.notepad = Notepad(self.run_dir / 'notepad.md')
        self.store = OutputStore(self.run_dir)
        self.facts = RunFacts()
        if self.ws.shadow:
            self.checkpoints.work_base('kcode: state at start')
        self.ws.base_commit = self._head()
        self.facts.snapshot = take_snapshot(self.ws)
        self.baseline = dict(self.facts.snapshot)  # changes present before the task are not its own
        self.session_baseline = dict(self.baseline)  # before the session's first task (notes turn facts)
        self.session_commit = self.ws.base_commit
        self.initial_changes = sorted(self.baseline)
        self.last_status = ''  # status of the previous task of the session ('' = none yet)
        self.running = False   # a task is running: a session stored now counts as aborted when it is resumed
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
                               progress=self.facts_text, finish_answer=self._finish_answer, notify=self._say)
        self.ctx.procs.on_adopt = self._handed_over
        if self.browser_ok:
            self.shell.keep_readonly.append(Path(self.ctx.browser.executable).parent)
        self.instructions, self.instruction_files = (project_instructions(self.ws.repo, cfg.instructions_chars, self.store)
                                                     if cfg.instructions else ('', []))
        self.hints = DirectoryHints(self.ws.repo, cfg.instructions_chars, enabled=cfg.instructions, store=self.store)
        self.failures: dict = {}
        self.tasks: list[str] = []
        self.shown_rule_hints: set = set()  # (kind, call key) said once per context segment
        self.closed = False
        # kcode run (headless): no human reads a plain answer, so it gets the final check's facts once. In chat and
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
        self.core_records: dict[str, dict] = {}  # stored output cores kept across compactions (bounded at the boundary)
        self.step_progress = False
        self.used = 0          # model steps of the running task (max_steps, correction_steps when the human sets them)
        self.correction_used: Optional[int] = None
        self.refused_from = 0
        self._new_task_check()
        self.window_note = ''
        self.last_budget = cfg.reply_tokens
        self.reply_growth = 1  # doubled after a reply cut at the limit (a small window's share may be too short)
        if hasattr(self.model, 'on_retry'):  # a wait for the model server is visible, never a silent pause
            self.model.on_retry = self._model_retry
        self.tool_choice_noted = False
        # Reasoning effort: the human's setting (profile, --effort, /effort). It holds for a whole task; a change
        # (set_effort) takes effect with the next task. kcode itself never changes it.
        self.effort = self.next_effort = cfg.reasoning_effort
        self.undo_stack: list[list] = []  # [commit, label, journal] per task, newest last
        self.undone: list = []  # [snapshot before it, entry] of the last undo, until the next task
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
        self.result_asked = False  # finish without a readable result while nothing changed: asked back once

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
            self._say('GitHub: tool github (gh)')
        for note in self.mcp.notes:
            self._say('Note: ' + note)
        if self.mcp.tools:
            self._say('MCP tools: ' + ', '.join(t.wire for t in self.mcp.tools))

    def _shell_progress(self, command: str, seconds: float, last: str, log: str) -> None:
        """A long command is still running: tell the human (terminal and trace), never stop it."""
        minutes, rest = divmod(int(seconds), 60)
        since = f'{minutes} min' + (f' {rest} s' if rest and minutes < 10 else '') if minutes else f'{rest} s'
        line = f'    running for {since}: {command[:80]}' + (f' – last output: {last}' if last else '')
        ends = 'aborts the task' if self.shell.interrupt_ends_task else 'ends only this command'
        self._say(line + (f' (log: {log}; Ctrl-C {ends})' if log else ''))
        self._event('shell_progress', command=command[:300], seconds=round(seconds), last=last, log=log)

    def _handed_over(self, proc, seconds: float) -> None:
        """A command still running at the handover time now runs as a background process (not ended)."""
        self._say(f'    after {seconds:.0f} s continuing in the background as {proc.ident}: {proc.command[:80]} (log: {proc.log})')
        self._event('shell_background', id=proc.ident, command=proc.command[:300], seconds=round(seconds),
                    log=str(proc.log))

    def _model_retry(self, text: str) -> None:
        self._say('    ' + text)
        self._event('model_retry', reason=text)

    # ---- model ----------------------------------------------------------------------------
    def _room(self, prompt_tokens: int) -> int:
        """Reply tokens the window leaves after the (estimated) prompt and a small margin."""
        return self.cfg.context_window - prompt_tokens - max(256, self.cfg.context_window // 100)

    def _reply_budget(self, prompt_tokens: int) -> int:
        """Reply tokens for this request: the configured budget, but never more than the window leaves after the
        (estimated) prompt – the server refuses prompt + max_tokens > window. Too little room is made before the call
        (``_call_recovering``), never promised beyond the window. A seventh of a 32k window is short for one file or
        thought, and a cut reply costs all of it again: it is doubled while that keeps the next prompt below the trigger,
        and after a cut it grows, up to the budget of the reference window."""
        limit, room = self.cfg.reply_tokens, self._room(prompt_tokens)
        if not self.cfg.max_reply_tokens:  # a budget the human set stays
            free = prompt_tokens + 2 * limit < self.cfg.trigger_tokens
            limit = max(limit, min(limit * max(self.reply_growth, 1 + free), Config.context_window // REPLY_DIVISOR))
        return max(1, min(limit, room))

    def _stripped(self, strip_reasoning: bool) -> int:
        """Estimated tokens of the stored reasoning a request with ``strip_reasoning`` leaves out."""
        if not (strip_reasoning and self.cfg.replay_reasoning):
            return 0
        return sum(len(m.get('reasoning_content') or '') for m in self.messages) // ESTIMATE_CHARS_PER_TOKEN

    def _prompt_before(self, strip_reasoning: bool = False) -> int:
        return self.meter.tokens(self.messages) - int(self._stripped(strip_reasoning) * self.meter.ratio)

    def _call(self, strip_reasoning: bool = False, tool_choice: Optional[str] = None,
              max_tokens: Optional[int] = None) -> Reply:
        self.facts.step += 1
        before = self._prompt_before(strip_reasoning)
        if max_tokens is None:
            self.last_budget = self._reply_budget(before)
        else:  # an explicit retry budget: never more than the window leaves
            self.last_budget = max(1, min(max_tokens, self._room(before)))
        self.last_budget = request_params(self.cfg, self.effort, self.last_budget)['max_tokens']  # as it is sent
        self._emit('model_start', step=self.facts.step, tokens=before)
        # the raw measure of what is sent; the ratio is calibrated on it
        estimate = estimate_tokens(self.messages, self.meter.tools_chars) - self._stripped(strip_reasoning)
        extra = {'tool_choice': tool_choice} if tool_choice else {}
        try:
            reply = self.model.complete(self.messages, self.schemas, strip_reasoning=strip_reasoning,
                                        max_tokens=self.last_budget, effort=self.effort, **extra)
        except ContextLengthError as err:  # what the refusal names is measured: the next request is sized with it
            if err.prompt_tokens:
                self.meter.refused(err.prompt_tokens, estimate)
            if err.window and err.window < self.cfg.context_window:
                self.use_window(err.window, f'server serves only {err.window} tokens of context (configured: '
                                f'{self.cfg.context_window}); run continued with {err.window} – adjust context_window.')
            raise
        if reply.completion_tokens == self.last_budget:  # cut, whatever the server calls it ("tool_calls" with half a file)
            reply.finish_reason = 'length'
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
        self._say(f'[{self.facts.step}] ~{reply.prompt_tokens or before} tok · '
                  + (', '.join(c.name for c in reply.tool_calls) or (reply.content[:80].replace('\n', ' ') or '—')))
        return reply

    # ---- tools ----------------------------------------------------------------------------
    def _run_tools(self, reply: Reply, only: Optional[str] = None, truncated: bool = False) -> None:
        budget, count = self._step_chars(), len(reply.tool_calls)
        least = min(MIN_RESULT_CHARS, 2 * budget // max(count, 1))  # shown of every result, however many calls
        after_finish = False  # calls behind a finish of the same reply are not run (a second finish included)
        failed: list[str] = []  # calls of this reply whose error the model has not seen yet
        for waiting, call in zip(range(count - 1, -1, -1), reply.tool_calls):  # ``waiting``: calls still to come
            label = f'{call.name}({(call.raw or call.arguments)[:120]})'
            self._emit('tool_call', id=call.id, name=call.name, arguments=call.raw or call.arguments)
            error = ''  # the answer is an error (trace field ``error``: refusals, bad arguments, cut calls)
            args = None
            parse_notes: list[str] = []
            self.ctx.mutations, self.ctx.reread = [], False
            # A tool that pages its answer gets this call's share of the step, so that the page ends on a whole line
            # with the call for the next one (a page cut afterwards costs further steps to read its middle).
            share = min(self.cfg.inline_result_chars, max(budget // (waiting + 1), least))
            hint, notes = '', ''  # kcode's own words beside the answer: they never push it out of its room
            self.ctx.inline_chars = self.ctx.turn_room = share
            if truncated:
                text = prompt.TRUNCATED_CALL.format(tokens=self.last_budget, next=self._reply_budget(self.meter.tokens(self.messages)))
                error = 'truncated'
            elif after_finish:
                text = prompt.AFTER_FINISH
            elif only and call.name != only:
                text = prompt.NOTES_ONLY
            elif failed and call.name == 'finish':  # the report was written before the model knew of the error
                text, error = prompt.FINISH_AFTER_ERROR.format(calls=', '.join(failed)), 'finish after an error'
            else:
                try:
                    tool, args = self.registry.parse(call.name, call.raw if call.raw is not None else call.arguments)
                    parse_notes = self.registry.last_notes
                    hint = self.hints.for_paths(self._paths(args))
                    if hint:  # instructions of the directory: beside the answer, not at its cost
                        hint = '\n\n' + self._fit(hint, 'instructions of the directory', share // 2)[0]
                        self.ctx.inline_chars = self.ctx.turn_room = max(share - len(hint), least)
                    refusal = self._gate(tool, args)
                    if refusal:
                        raise ToolError(refusal)
                    before = self._journal_begin() if tool.mutates else None
                    self.ctx.defer_reads = True
                    try:
                        text = tool.handler(self.ctx, args)
                        after_finish = tool.name == 'finish'
                    finally:
                        self.ctx.defer_reads = False
                        if before is not None:
                            self._journal_end(before)
                    self.failures.pop((call.name, call.arguments), None)
                    self._note_progress(call, text)  # before the loop hints, whose counts change every time
                    notes = self._repeat_hint(call, tool, text)
                except Exception as err:  # any tool failure is a correctable answer, never the end of the run
                    if isinstance(err, (ToolError, ValueError)):
                        text = f'Error: {err}'
                        if str(err).startswith('Refused'):  # a fact of the report (the rights are kcode's)
                            self.facts.refused.append(f'{call.name}: {str(err)[:300]}')
                    else:
                        text = f'Error: {call.name}: {type(err).__name__}: {str(err)[:500]}'
                        self._event('tool_exception', name=call.name, error=repr(err)[:500])
                    self._note_progress(call, text)
                    key = (call.name, call.arguments)
                    self.failures[key] = self.failures.get(key, 0) + 1
                    if self.failures[key] == 1:
                        failed.append(call.name)
                    if (self.cfg.loop_hint_after and self.failures[key] >= self.cfg.loop_hint_after
                            and ('loop', key) not in self.shown_rule_hints):
                        self.shown_rule_hints.add(('loop', key))
                        notes = prompt.LOOP_HINT.format(count=self.failures[key])
                    error = text.splitlines()[0][:200]
                if parse_notes:
                    notes += '\n' + '\n'.join(f'[Read: {note}]' for note in parse_notes)
                notes += hint
                self.facts.tool_counts[call.name] = self.facts.tool_counts.get(call.name, 0) + 1
            room = min(self.cfg.inline_result_chars, max(budget - waiting * least, share))
            text, stored = self._fit(text, label, room)
            text += notes
            budget -= len(text)
            candidate, self.ctx.read_candidate = self.ctx.read_candidate, None
            if candidate is not None and len(candidate) >= 6:
                self._record_read(candidate, text)
            if candidate is not None and not stored:  # read_reuse: the content stands in context
                self.ctx.reads[candidate[0]] = (candidate[1], self.facts.step, candidate[2])
            msg = {'role': 'tool', 'tool_call_id': call.id, 'content': text, '_label': label}
            if stored:
                msg['_stored'] = stored
                msg['_core'] = condense_tool_result(text)
            if only:
                msg['_notes_turn'] = True
            self.messages.append(msg)
            self._emit('tool_result', id=call.id, name=call.name, text=text)
            self._event('tool', name=call.name, chars=len(text), stored=stored, **self._tool_measure(call),
                        **({'error': error} if error else {}))
            self._stop_when_interrupted()
        self.ctx.inline_chars = self.ctx.turn_room = self.cfg.inline_result_chars
        self._attach_images()
        if only is None:  # in the notes turn a long new message is held back: the state before it stays stored
            self.save_session()

    def _record_read(self, candidate: tuple, text: str) -> None:
        """Record only complete lines present in the final tool text (after the step budget)."""
        rel, digest, rows = candidate[3], candidate[4], candidate[5]
        present, runs = set(text.splitlines()), []
        for row, number in rows:
            if row not in present:
                continue
            if runs and number == runs[-1][1] + 1:
                runs[-1][1] = number
            else:
                runs.append([number, number])
        for first, last in runs:
            self.ctx.read_register.record(rel, digest, first, last)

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

    # ---- permissions (kcode/permissions.py; shell commands are checked by Shell.check) ------------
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
            return (f'Refused by rule {rule!r} (deny): {name}. This rule applies in every mode; do not work around it, '
                    'name it in finish under blockers.')
        publishing = tool.name == 'github' and args.get('action') in WRITE_ACTIONS
        if tool.name in pm.EDIT_TOOLS:
            kind, subjects = 'edit', []
            for raw in self._paths(args, strict=True):
                try:
                    subjects.append(self.ws.rel(self.ws.resolve(raw)))
                except ValueError:
                    return None  # the tool itself names the bad path
            what = 'change a file'
        elif tool.name.startswith('mcp__'):
            kind, subjects, what = 'tool', [tool.name], 'call an MCP tool'
        elif publishing:
            kind, subjects, what = 'tool', [name], 'publish on GitHub'
        elif verdict == 'ask':  # any other tool with an ask rule (e.g. tool:web_fetch)
            return self._ask_tool(tool, args, 'tool', [name], f'rule {rule!r} requires asking')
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
            return (f'Refused by rule {denied!r} (deny): {tool.name} {", ".join(subjects)}. This rule applies in '
                    'every mode; do not work around it, name it in finish under blockers.')
        if perms.mode == 'plan' and (kind == 'edit' or publishing or not getattr(tool, 'readonly', False)):
            return (f'Refused in plan mode: {tool.name} ({what}). In plan mode read and plan only; record the plan with '
                    'notes_write and finish with finish. Implement only after the human switches the mode.')
        allowed = all(v == 'allow' for v, _ in verdicts) or (kind == 'tool' and getattr(tool, 'readonly', False)
                                                             and not any(v for v, _ in verdicts))
        if publishing:
            asked = verdict == 'ask'
            if not asked and (allowed or perms.mode == 'all' or {'github', 'all'} & set(self.shell.grants)):
                return None
            reason = (f'rule {rule!r} requires asking' if asked else
                      'publishing on GitHub in the human\'s name (PR/comment)')
            return self._ask_tool(tool, args, 'tool', subjects, reason)
        asked = next((rule for v, rule in verdicts if v == 'ask'), '')
        if not asked and (allowed or perms.mode != 'ask'):
            return None
        reason = f'rule {asked!r} requires asking' if asked else f'mode "Ask": {what}'
        return self._ask_tool(tool, args, kind, subjects, reason)

    def _ask_tool(self, tool, args: dict, kind: str, subjects: list, reason: str) -> Optional[str]:
        text = f'Tool: {tool.name} {", ".join(subjects)}'
        if self.shell.ask_human(text, reason, {f'{kind}|{s}' for s in subjects}, [(kind, s) for s in subjects],
                                '\n'.join(argument_lines(args)) or '(no arguments)'):
            return None
        if getattr(self.shell.approver, 'denied', False):
            return (f'Refused: the human did NOT agree ({reason}): {tool.name} {", ".join(subjects)}. Do not '
                    'repeat it and do not try another way; continue without this step or name it in finish under '
                    'blockers.')
        return (f'Refused without human approval ({reason}): {tool.name} {", ".join(subjects)}. The human can '
                'permit it (mode Auto-edit or an allow rule) – name it in finish under blockers, do not work around it.')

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
            if full.is_dir() and (old is None or mode_old is None):
                # It was no file: a nested repository (git names its folder only, undo does not see into it) or a link to a
                # folder. In the place of a file that the task replaced before, it belongs to the journal.
                if self.journal_entry is None or all(e[0] != path for e in self.journal_entry[2]):
                    continue
            try:
                new = full.read_bytes() if full.is_file() else None
            except OSError:
                new = None
            if new is None:
                mode_now = None
            if old is None:
                mode_old = None
            self._journal_add(path, old, new, mode_old, mode_now)
            if self.journal_entry is not None and path not in (seen := self.journal_entry[3].setdefault('commands', [])):
                seen.append(path)  # anybody's change in that time looks the same: named before an undo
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
        proc = own_git(['cat-file', 'blob', at_rev(self.ws, self.ws.base_commit, path)], self.ws.repo, git_env(self.ws))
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
        if count >= REPEAT_HINT_AFTER and ('repeat', key) not in self.shown_rule_hints:
            self.shown_rule_hints.add(('repeat', key))
            return prompt.REPEAT_HINT.format(count=count)
        return ''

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

    def _fit(self, text: str, label: str, room: int) -> tuple[str, Optional[str]]:
        """Inline when it fits the room this result has in the step; else stored with a preview/reference.
        Nothing is cut without a way to read the rest."""
        if len(text) <= room:
            return text, None
        ident = self.store.put(text, label)
        self.facts.stored += 1
        if room < 600:
            return self.store.reference(ident, text, 'stored, no room left in this step'), ident
        return self.store.preview(ident, text, room // 3, room // 2), ident

    def _step_chars(self) -> int:
        """Characters the results of one step may add. The planned value counts with the densest output (2 characters per
        token); once this model's real ratio is measured, a step shows up to 1.6 times as much of it, as far as the
        prompt stays below the compaction trigger."""
        planned = self.cfg.turn_budget_chars
        if self.meter.ratio == 1.0:  # nothing measured
            return planned
        free = max(0, self.cfg.trigger_tokens - self.meter.tokens(self.messages))
        return int(max(planned, min(1.6 * planned, 0.85 * free * ESTIMATE_CHARS_PER_TOKEN / self.meter.ratio)))

    # ---- context budget -------------------------------------------------------------------
    @property
    def _crowded(self) -> int:
        """A prompt of this size leaves less than half of the room a compaction is meant to make."""
        return (self.cfg.low_water_tokens + self.cfg.trigger_tokens) // 2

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
            self._say(f'    offload: {count} old tool outputs, ~{tokens} -> ~{after} tok')
            tokens = after
            if tokens < self._crowded:  # room for a few steps again: no boundary (and no notes turn) for so little
                return
        if self.facts.compactions and (self.steps_since_compaction == 0 or
                                       (self.stuck_after_compaction and self.steps_since_compaction < 5)):
            # Nothing new since the last compaction, or it could not make real room (fixed part, notepad and
            # newest group too large): compacting again right away would loop.
            self._event('compaction_skipped', tokens=tokens)
            self._say('    Note: context still above the threshold right after compaction (notepad/tail large)')
            return
        self._compact(tokens)

    def _notes_turn(self) -> str:
        """The model writes its notes before the boundary; returns '' or what the boundary says when nothing was saved
        (with the model's own last words). A model server that fails here (or Ctrl-C) ends the task with the whole
        history kept: a boundary without notes would lose the state for good."""
        text = self.facts_text()
        # The handoff's facts as an event of their own (the notes turn message may leave the context).
        self._event('notes_turn', text=text)
        floor = min(self.cfg.reply_tokens, MIN_REPLY_TOKENS)

        def no_room() -> bool:
            return self._room(self.meter.tokens(self.messages) + len(prompt.NOTES_TURN + text) // 3) < floor
        held: list[dict] = []
        while no_room() and len(self.messages) > HEADER_MESSAGES and (
                self.messages[-1].get('_task') or self.messages[-1].get('_image')):
            held.insert(0, self.messages.pop())  # a long new message of the human: the notes are about the work before it
        if no_room():
            self._offload_most()  # notes with fewer old outputs in view beat a boundary without notes
        start = len(self.messages)
        try:
            if no_room():
                self._event('notes_turn_done', ok=False, saved=False, seconds=0, reason='no room')
                return '\nNote: no room for the notes turn; notepad unchanged.' + self._last_words()
            self.messages.append({'role': 'user', 'content': prompt.NOTES_TURN + text, '_notes_turn': True})
            return self._write_notes()
        except BaseException:
            del self.messages[start:]  # "only write the notes now" must not stand in a history that goes on
            raise
        finally:
            self.messages += held

    def _write_notes(self) -> str:
        """The request of the notes turn. First attempt: full replay, notes_write asked by name (named tool_choice,
        where the endpoint can). Only a real context-length failure – the server refuses the length, or the reply is
        cut because the window left less than the reply budget – retries the one request once without stored
        reasoning."""
        started = time.time()
        try:
            try:
                reply = self._call(tool_choice='notes_write')
            except ContextLengthError as err:
                self._event('notes_turn_retry', error=str(err)[:300])
                # a refusal that names no size: half the reply, never the same request again
                reply = self._call(strip_reasoning=True, tool_choice='notes_write',
                                   max_tokens=None if err.prompt_tokens else self.last_budget // 2)
            else:
                if reply.finish_reason == 'length':
                    # Cut off: one retry with more room (the stored reasoning's room goes to the reply, and the
                    # configured reply budget may be raised up to what the window leaves). Same call with the
                    # same budget would just cut again; a cut answer is never used as notes.
                    more = self._room(self._prompt_before(strip_reasoning=True))
                    if more > self.last_budget:
                        self._event('notes_turn_retry', error=f'cut at {self.last_budget} tokens; retrying '
                                                             f'with {more} tokens')
                        reply = self._call(strip_reasoning=True, tool_choice='notes_write', max_tokens=more)
        except ContextLengthError as err:  # nothing but the boundary makes this history smaller
            self._event('notes_turn_done', ok=False, saved=False, seconds=round(time.time() - started, 1))
            return f'\nNote: notes turn failed ({str(err)[:200]}); notepad unchanged.' + self._last_words()
        refused = getattr(self.model, 'tool_choice_refused', '')
        if refused and not self.tool_choice_noted:
            self.tool_choice_noted = True  # once: the endpoint has no named tool_choice, the notes turn asks with 'auto'
            self._event('tool_choice_refused', error=refused)
        words = '\n\n'.join(t for t in [reply.content.strip(), *map(_cut_notes, reply.tool_calls)] if t)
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
        if saved:
            return ''
        why = ('notes turn cut at the reply limit, not run' if cut else
               'the notes turn did not call notes_write' if not any(c.name == 'notes_write' for c in reply.tool_calls)
               else 'notes_write in the notes turn not saved (empty or invalid)')
        return f'\nNote: {why}; notepad unchanged.' + self._last_words(words)

    def _last_words(self, words: str = '') -> str:
        """Notes that were not saved: the model's own words for the boundary – what it wrote in the notes turn, else its
        newest texts of the history (within one step's budget; the whole text stays stored)."""
        limit = self.cfg.turn_budget_chars
        if not words:
            texts: list[str] = []
            for msg in reversed(self.messages[HEADER_MESSAGES:]):
                text = str(msg.get('content') or '').strip() if msg.get('role') == 'assistant' else ''
                if text and sum(map(len, texts)) + len(text) <= limit:
                    texts.insert(0, text)
            words = '\n\n'.join(texts)
        if len(words) > limit:
            words = self.store.preview(self.store.put(words, 'unsaved notes'), words, limit // 2, limit // 2)
        return prompt.UNSAVED_NOTES.format(text=words) if words else ''

    def _test_lines(self, snapshot: dict, code: str = '') -> list[str]:
        """The test state as the final check counts it (K5): the task's last FULL run; selective runs after
        it (``run_tests select=…``) are listed apart as a partial selection and never stand for the whole state."""
        from .facts import STATUS_TEXT, counts_text

        def line(t) -> str:
            counted = counts_text(t.counts) if getattr(t, 'counts', None) else ''
            state = t.state if hasattr(t, 'state') else ('gruen' if t.exit_code == 0 else 'rot')
            return (f'{STATUS_TEXT.get(state, state)} (exit {t.exit_code}) – {code}{t.command}{code}'
                    + (f' – {t.summary}' if t.summary and code else f' – {counted}' if counted else '')
                    + (' (via the shell)' if getattr(t, 'source', '') == 'shell' else '')
                    + (' (compound command, scope unknown)' if getattr(t, 'scope_unknown', False) else '')
                    + ('' if t.snapshot == snapshot else (' – **state changed since**' if code else
                                                          '; files changed since')))
        tests = self.facts.task_tests()
        full = [i for i, t in enumerate(tests) if not getattr(t, 'partial', False)]
        lines = [line(tests[full[-1]])] if full else (['no full test run (only a partial selection)'] if tests else [])
        lines += [f'{"- " if code else ""}partial selection: {line(t)}' for t in tests[(full[-1] + 1 if full else 0):]]
        return lines

    def _probe_lines(self, snapshot: dict) -> list[str]:
        """The verification entries beside the tests (P1), e.g. browser layout checks, newest last."""
        return [f'Browser {p.scope}: {p.target} – {p.result}' + ('' if p.snapshot == snapshot else '; files changed since')
                for p in self.facts.probes]

    def _last_test_text(self) -> str:
        snapshot = take_snapshot(self.ws)
        text = '; '.join(self._test_lines(snapshot)) or 'none yet'
        probes = self._probe_lines(snapshot)
        if probes:
            text += f' · last further check: {probes[-1]}'
        # H1: the test inventory next to the last run
        from .facts import added_tests, added_text
        start = self.facts.tests_at_start
        text += (f' · test inventory at start: {start} tests' if start is not None else '') + \
            f' · in this task {added_text(added_tests(self.ws, changed_files(self.ws), self.facts.tests_before))}'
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
        if re.search(r'[;&|]', base):  # kcode's own command: only a plain test command gets --collect-only
            return ''
        command = f'{base} --collect-only -q'
        # Bound to the permissions, never a question to the human: no deny/ask rule, not in plan mode or "Ask".
        if self.permissions.mode in ('plan', 'ask'):
            return f'test inventory not counted (mode {self.permissions.label})'
        if not self.shell.allowed_without_question(command):
            return 'test inventory not counted (permission rule)'
        try:
            result = self.shell.run(command, COLLECT_TIMEOUT_S)
        except (KeyboardInterrupt, OSError):
            return 'test inventory at start: not counted (aborted)'
        if result.timed_out:
            self.facts.tests_count_tried = True
            return 'test inventory at start: not counted (time limit)'
        count = None if result.interrupted else parse_collected(result.output)
        if count is None:
            self.facts.tests_count_tried = not result.interrupted  # not again on every resume
            return 'test inventory at start: not readable (pytest --collect-only)'
        self.facts.tests_at_start = count
        errors = ' – collection errors, see run_tests' if result.exit_code not in (0, 5) else ''
        return f'test inventory at start: {count} tests (pytest --collect-only){errors}'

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
            proc = git(self.ws, 'diff', '--relative', '--name-only', '-z', '--no-renames', commit, '--', *ENV_PATHSPEC)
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

    def facts_text(self, task_label: Optional[str] = None) -> str:
        """The system facts next to the model's notes (answer of notes_write, notes turn, boundary): the
        current task, what it changed, in a session with follow-up tasks what the session changed, and the
        test facts. Each list is a count plus the first paths."""
        now = take_snapshot(self.ws)
        task = sorted({*self._changes_since(self.baseline, '', now), *self._beside_git()})  # its commits are in ``now``
        session_line = (prompt.FACTS_SESSION.format(session=path_list(self.session_changes(now)))
                        if len(self.tasks) > 1 else '')
        label = task_label if task_label is not None else f'No. {max(len(self.tasks), 1)}: {self._task_title()}'
        return prompt.FACTS.format(task=label, changed=path_list(task), session_line=session_line,
                                   tests=self._last_test_text())

    def boundary_structure(self, outlines: bool = True) -> str:
        """H4: what the model would otherwise rebuild with git_diff after a boundary – the diff stat of the task
        and the outline (symbols + lines) of every changed file, within BOUNDARY_FACTS_CHARS (~2k tokens);
        what does not fit is named with the call that shows it (``outlines=False``: all of them)."""
        from .codetools import outline_entries
        changed = [p for p in changed_files(self.ws) if (self.ws.repo / p).is_file()]
        if not changed:
            return ''
        base = self.ws.base_commit or 'HEAD'
        stat = git(self.ws, 'diff', '--relative', '--stat=100', f'--stat-count={BOUNDARY_STAT_FILES}', '--no-color', base,
                   '--', *ENV_PATHSPEC).stdout.rstrip()
        tracked = {p for p in git(self.ws, 'diff', '--relative', '--name-only', '-z', base, '--', *ENV_PATHSPEC).stdout.split('\0') if p}
        more = ([f' … {len(tracked) - BOUNDARY_STAT_FILES} more changed file(s): git_diff shows them']
                if len(tracked) > BOUNDARY_STAT_FILES else [])
        texts = {rel: file_text(self.ws.repo / rel) for rel in changed}
        size = {rel: 'no text file' if text is None else f'{len(split_lines(text))} lines' for rel, text in texts.items()}
        new = [f' new: {rel} ({size[rel]})' for rel in changed if rel not in tracked]
        if len(new) > BOUNDARY_STAT_FILES:
            more.append(f' … {len(new) - BOUNDARY_STAT_FILES} more new file(s): git_status shows them')
            new = new[:BOUNDARY_STAT_FILES]
        stat = '\n'.join([stat] * bool(stat) + new) or '(none)'
        if len(stat) > BOUNDARY_FACTS_CHARS // 2:  # very long paths: the limit of the boundary holds anyway
            stat = stat[:BOUNDARY_FACTS_CHARS // 2].rsplit('\n', 1)[0] + '\n … shortened: git_status/git_diff show everything'
        stat = '\n'.join([stat, *more])
        blocks, room = [], BOUNDARY_FACTS_CHARS - len(stat)
        for i, rel in enumerate(changed):
            if not outlines:
                blocks.append('(left out for room: outline(path=…) shows a file)')
                break
            entries, _method = outline_entries(texts[rel] or '', Path(rel).suffix.lower())
            block = f'## {rel} ({size[rel]})' + ('\n' + '\n'.join(entries) if entries else '')
            if len(block) > room:
                top = [e for e in entries or [] if not e[12:].startswith(' ')]  # top level only
                block = f'## {rel} ({size[rel]})' + ('\n' + '\n'.join(top) if top else '')
                if len(block) > room:
                    rest = len(changed) - i
                    blocks.append(f'… {rest} more file(s) without outline: outline(path=…) shows them')
                    break
                block += f'\n  … more symbols: outline(path={rel!r})'
            blocks.append(block)
            room -= len(block)
        return prompt.STRUCTURE.format(stat=stat, outlines='\n'.join(blocks))

    def _short_task(self, ident: str, limit: Optional[int]) -> str:
        """A stored task message of the human for the context: their own text (above ``limit`` characters its beginning
        and end), the attachments as the call that reads them, kcode's orientation of the first task as it is."""
        message = self.store.get(ident)
        body, sep, facts = message.rpartition(ORIENTATION_HEAD)
        text, _, files = (body if sep else message).partition(ATTACHED_HEAD)
        text = text.rstrip()
        if limit is not None and len(text) > limit:
            text = self.store.preview(ident, text, limit // 2, limit // 2)
        if files:
            text += f"\n(the attached files: read_output(id='{ident}'))"
        return text + (sep + facts if sep else '')

    def _state_lines(self, first: str) -> str:
        """Facts of the running task that only stood in dropped messages: the permission mode when it is no longer the
        one the first message names, and the final check's findings the task still has to answer."""
        lines = ''
        mode = self.permissions.mode
        if (mode == 'plan') != (prompt.PLAN_HEAD in first):
            lines += prompt.MODE_NOW.format(label=self.permissions.label, detail=prompt.MODE_DETAIL[mode])
        if self.first_finish is not None and self.findings_after is None:
            lines += prompt.FINDINGS_NOW.format(findings='; '.join(f.line() for f in self.findings_before or []))
        return lines

    def _compact(self, tokens: int) -> None:
        failure = self._notes_turn()
        self.ctx.reads.clear()  # read_reuse: beyond the boundary every read gives the full content again
        self.ctx.edit_hint_shown = False  # the edit advice comes again with the next long file
        self.ctx.rewrite_hint_shown = False
        self.shown_rule_hints.clear()  # rule texts may be said again after a compaction
        self.facts.compactions += 1
        number = len(self.tasks)
        newest = next((m for m in reversed(self.messages) if m.get('_task')), None)
        if newest is not None:
            newest.setdefault('_task_no', number)
        first = self.messages[1]
        if first.get('_stored'):  # shortened at an earlier boundary: decided anew
            first['content'] = self.store.get(first['_stored'])
        budget = self.cfg.keep_recent_budget()
        tail = select_tail(self.messages, HEADER_MESSAGES, budget, self.meter.ratio)
        task_label = (f'No. {len(self.tasks)} (current follow-up task below)' if len(self.tasks) > 1
                      else f'No. {max(len(self.tasks), 1)} (task text above)')
        notepad, facts, structure = (self.notepad.render(), self.facts_text(task_label),
                                     self.boundary_structure())

        def current_task_block(limit: Optional[int]) -> str:
            """The current follow-up task, only when its own message is not in the kept history: the human's whole text
            (above ``limit`` characters its beginning and end) and the call that reads the rest and the attachments."""
            if number <= 1 or not self.tasks[-1].strip() or any(
                    m.get('_task_no') == number for m in self.messages[:HEADER_MESSAGES] + tail):
                return ''
            ident = next((r['id'] for r in self.core_records.values()
                          if r.get('task') == number and not r.get('answer')), None)
            ident = ident or self.store.put(self.tasks[-1], f'task {number} of the human')
            return prompt.CURRENT_TASK.format(number=number, task=self._short_task(ident, limit).replace(
                FOLLOWUP_HEAD, '', 1))

        def boundary(task_limit: Optional[int] = None) -> dict:
            self._store_dropped(tail)  # what leaves the context is stored, cores kept across boundaries
            humans = self._core_text(BOUNDARY_LISTS_CHARS // 2, human=True)
            room = BOUNDARY_LISTS_CHARS - len(humans)
            results = self._core_text(room - (300 if self.ctx.read_register.files else 0))
            reads = self.ctx.read_register.render(self.ws, max_chars=max(0, room - len(results)))
            ids = self.store.ids()
            outputs = f'{ids[0]}–{ids[-1]}' if len(ids) > 1 else (ids[0] if ids else 'none')
            rows = [row for row in self.store.index(OUTPUT_INDEX_ROWS)
                    if f'\n- {row.split(":", 1)[0]} ' not in humans + results]  # what the cores name needs no second line
            index = (prompt.OUTPUT_INDEX.format(count=len(rows), rows='\n'.join(rows)) if rows else '')
            return {'role': 'user', '_boundary': True, 'content': prompt.BOUNDARY.format(
                number=self.facts.compactions, outputs=outputs, notepad=notepad, reads=reads, results=humans + results,
                facts=facts + self._state_lines(first['content']), structure=structure, notes_failure=failure,
                index=index) + current_task_block(task_limit)}
        self.hints.reset()  # directory instructions were in the dropped part: show them again on next touch
        head = self.messages[:HEADER_MESSAGES] + [boundary()]
        low = self.cfg.low_water_tokens
        while tail and budget > 1 and self.meter.estimate(head + tail) >= low:
            budget //= 2  # halve until fewer groups fit (one halving may keep the same groups) or one group is left
            smaller = select_tail(self.messages, HEADER_MESSAGES, budget, self.meter.ratio)
            if len(smaller) < len(tail):
                tail = smaller
                head[-1] = boundary()  # it names what just left the tail
        if self.meter.estimate(head + tail) >= low:
            # Still large (a few huge results): offload inside the tail too, keeping the newest two.
            offload_old_results(tail, 0, replace(self.cfg, keep_recent_tool_results=2, keep_recent_tokens=0),
                                self.store)
        if self.meter.estimate(head + tail) >= low and structure:
            structure = self.boundary_structure(outlines=False)  # a call brings them back
        head[-1] = boundary()  # after the final choice and every store: it names all stored outputs

        # Last the human's own words. Down to one step's budget they give way for the low-water mark; below that they are
        # what the work is about, and are cut only when hardly any room to work would be left (a large fixed part).
        task_limit: Optional[int] = None  # holds from one round to the next: what was cut must not come back
        for target, floor in ((low, self.cfg.turn_budget_chars), (self._crowded, TASK_MIN_CHARS)):
            def keep_chars(size: int) -> int:
                """The length a text of ``size`` characters may keep so that the prompt gets below the target."""
                over = self.meter.estimate(head + tail) - target + 1
                return max(floor, size - int(over * ESTIMATE_CHARS_PER_TOKEN / self.meter.ratio) - 600)
            if self.meter.estimate(head + tail) >= target:
                ident = first.get('_stored') or self.store.put(first['content'], 'task 1 of the human')
                short = self._short_task(ident, keep_chars(len(first['content'])))
                if len(short) < len(first['content']):
                    first.update(_stored=ident, content=short)
                    head[-1] = boundary(task_limit)
            if self.meter.estimate(head + tail) >= target and (block := current_task_block(task_limit)):
                task_limit = keep_chars(len(block))
                head[-1] = boundary(task_limit)
        self.messages = head + tail
        self.meter.invalidate()
        after = self.meter.tokens(self.messages)
        self.steps_since_compaction = 0
        self.stuck_after_compaction = after >= self._crowded
        self.compaction_estimate = after
        self._event('compaction', number=self.facts.compactions, before=tokens, after=after, tail=len(tail),
                    ratio=round(self.meter.ratio, 3))
        self._say(f'    compaction #{self.facts.compactions}: ~{tokens} -> ~{after} tok, tail {len(tail)} messages')
        self.save_session()  # the next reply may take minutes: a crash in between must not repeat or lose the boundary

    def _core_text(self, budget: int, human: bool = False) -> str:
        """The cores of dropped tool results (most important first) or of dropped messages of the human and the answers
        to them (newest first, without the current task: the boundary names it itself), within ``budget`` characters."""
        records = [r for r in self.core_records.values()
                   if bool(r.get('task')) == human and not (human and r['task'] == len(self.tasks))]
        if not records or budget <= 0:
            return ''
        ordered = sorted(records, key=lambda r: -r['order'] if human else (r['importance'], r['order']))
        section, kind = (prompt.EARLIER_TASKS, 'message') if human else (prompt.EARLIER_RESULTS, 'result')

        def rest_note(first: int) -> str:
            more = ', '.join(r['id'] for r in ordered[first + 1:first + 31]) if human else ''
            return (f"- … {len(ordered) - first} more stored {kind}(s): read_output(id={ordered[first]['id']!r})"
                    + (f' (then {more})' if more else ''))
        lines, used = [], len(section.format(lines=''))
        for i, r in enumerate(ordered):
            label = ' '.join(str(r['label']).split())
            if len(label) > 90:
                label = label[:89] + '…'
            line = f"- {r['id']} {label}: {r['core']} ({r['chars']} chars; read_output(id='{r['id']}'))"
            reserve = len(rest_note(i + 1)) + 1 if i + 1 < len(ordered) else 0
            if lines and used + len(line) + 1 + reserve > budget:
                lines.append(rest_note(i))
                break
            lines.append(line)
            used += len(line) + 1
        return section.format(lines='\n'.join(lines))

    def _store_dropped(self, tail: list[dict]) -> list[dict]:
        """Every tool result, every task message of the human and every answer that ended a task is in the store when it
        leaves the context; core records persist across compactions."""
        kept = {id(m) for m in tail}
        records: list[dict] = []
        for order, msg in enumerate(self.messages[HEADER_MESSAGES:]):
            answer = msg.get('_answer')  # (task number, text)
            if id(msg) in kept or msg.get('_notes_turn') or not (msg.get('role') == 'tool' or msg.get('_task') or answer):
                continue
            content = answer[1] if answer else msg.get('content')
            if not isinstance(content, str):
                content = str(content or '')
            task = answer[0] if answer else msg.get('_task') and (msg.get('_task_no') or 1)
            label = f'your answer to task {task}' if answer else f'task {task} of the human' if task else ' '.join(str(msg.get('_label') or 'tool output').split())
            if task:  # the core is the human's text, not the frame around it
                msg['_core'] = condense_tool_result(' '.join(content.split(FOLLOWUP_HEAD, 1)[-1].split()))
            ident = msg.get('_stored')
            if not ident:
                ident = self.store.put(content, label)
                msg['_stored'] = ident
                msg['_chars'] = len(content)
                msg.setdefault('_core', condense_tool_result(content))
                self.facts.stored += 1
            else:
                if not msg.get('_core'):
                    msg['_core'] = condense_tool_result(content)
                if not msg.get('_chars'):
                    msg['_chars'] = self.store.size(ident) or len(content)
            core = str(msg.get('_core') or '')
            records.append({'id': ident, 'label': label, 'core': core,
                            'chars': int(msg.get('_chars') or len(content)),
                            'importance': _result_importance(label, core), 'order': order,
                            **({'task': task} if task else {}), **({'answer': True} if answer else {})})
        next_order = max((r['order'] for r in self.core_records.values()), default=-1) + 1
        for record in records:
            if record['id'] not in self.core_records:
                self.core_records[record['id']] = {**record, 'order': next_order}
                next_order += 1
        return records

    # ---- main loop ------------------------------------------------------------------------
    def _offload_most(self) -> None:
        """Old tool results down to the newest two go to the store."""
        count, _ = offload_old_results(self.messages, HEADER_MESSAGES, replace(
            self.cfg, keep_recent_tool_results=2, keep_recent_tokens=0), self.store)
        if count:
            self.ctx.reads.clear()
            self.facts.offloaded += count
            self.meter.invalidate()

    def _make_room(self, force: bool = False) -> bool:
        """Offload old tool results down to the newest two, compact when still above the trigger (``force``: in any
        case); True when the history got smaller (a request that is sent again then differs)."""
        self.meter.invalidate()
        before = (len(self.messages), self.meter.tokens(self.messages))
        self._offload_most()
        tokens = self.meter.tokens(self.messages)
        if len(self.messages) > HEADER_MESSAGES + 1 and (
                force or tokens >= self.cfg.trigger_tokens or self._room(tokens) < min(self.cfg.reply_tokens, MIN_REPLY_TOKENS)):
            self._compact(tokens)  # nothing to compact before the first step: the fixed part itself is too large
        return (len(self.messages), self.meter.tokens(self.messages)) != before

    def _no_room(self) -> ModelError:
        tokens = self.meter.tokens(self.messages)
        return ModelError(f'No room for a reply: prompt ~{tokens} tokens in a {self.cfg.context_window} context '
                          '– too large even after offloading and compaction (system prompt, instructions, notepad or the '
                          'newest step). Choose a larger context_window, shorter instructions (instructions_max_chars, now '
                          f'{self.cfg.instructions_chars}) or a smaller notepad; the session is saved, kcode resume goes on '
                          'with the new settings.')

    def _call_recovering(self) -> Reply:
        """One model step. Too little room for a reply is made before the request; a request refused for its length
        (served window smaller than configured, or an estimate that was too low) makes room once and is sent again –
        never the same request unchanged. The reasoning effort stays as the human chose it."""
        floor = min(self.cfg.reply_tokens, MIN_REPLY_TOKENS)
        if self._room(self.meter.tokens(self.messages)) < floor:
            self._make_room()
            if self._room(self.meter.tokens(self.messages)) < floor:
                raise self._no_room()
        sized = True  # False: refused without a size; then the plain reply budget is asked for, not a grown one
        for attempt in range(4):  # window learned, results offloaded, compacted, last try
            try:
                return self._call(max_tokens=None if sized else self.cfg.reply_tokens)
            except ContextLengthError as err:
                self._event('context_length_error', error=str(err)[:300])
                sized, tokens = bool(err.prompt_tokens), self.meter.tokens(self.messages)
                wanted = self._reply_budget(tokens) if sized else self.cfg.reply_tokens
                if self._room(tokens) >= self.cfg.reply_tokens and wanted < self.last_budget:
                    continue  # a smaller max_tokens is enough; the history (prefix cache) stays
                if not self._make_room(force=attempt > 0):
                    # Nothing left to make smaller but the reply. A server that did not name its window gets the next
                    # usual size below what it refused; with a named one the same request would fail again.
                    refused = self.meter.tokens(self.messages) + self.last_budget
                    guess = 1 << (refused - 1).bit_length() - 1
                    if err.window or guess >= self.cfg.context_window:
                        raise self._no_room() from None
                    self.use_window(guess, f'the server refused {refused} tokens (prompt and reply) without naming its '
                                    f'window; run continued with {guess} – set context_window to the served size.')
                if self._room(self.meter.tokens(self.messages)) < floor:
                    raise self._no_room() from None
        raise self._no_room()

    def use_window(self, served: int, note: str) -> None:
        """The server serves a smaller window than configured: every budget derives from the real one."""
        self.window_note = note
        self._say('WARNING: ' + note)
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
        return True

    def _sanitize(self, reply: Reply) -> None:
        for call in reply.tool_calls:
            call.arguments, call.raw = normalize_arguments(call.arguments)

    def _stop_when_interrupted(self) -> None:
        """Ctrl-C ended a command (its output is kept): in kcode run/chat the task ends with it."""
        if self.shell.interrupted and self.shell.interrupt_ends_task:
            raise KeyboardInterrupt

    def _work(self, max_steps: int) -> Optional[dict]:
        """Model steps until an accepted finish (or a plain answer); returns the finish arguments.

        No fixed step count by default: a run stops visibly on an observed stall (``stall_steps`` steps in a row
        without a new result, replies cut at the reply limit again and again, replies that stay unusable) or on a
        budget the human set (``max_steps``, ``correction_steps``)."""
        nudges = truncated = cut_calls = idle = 0
        self.used = 0
        cfg = self.cfg
        self._stop_when_interrupted()  # Ctrl-C while the tests were counted at the start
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
            self.save_session()  # a crash during a long tool call leaves the call itself in the session
            self.steps_since_compaction += 1
            if reply.finish_reason == 'length':
                self.reply_growth = 2 * max(self.reply_growth, self.last_budget // self.cfg.reply_tokens)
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
            if (reply.completion_tokens or 0) <= self.cfg.reply_tokens:  # the long one was an exception
                self.reply_growth = 1
            if not reply.tool_calls:
                content = reply.content.strip()
                broken = has_tool_markup(content)
                if broken or not content:
                    if nudges < NUDGES:
                        nudges += 1
                        self._event('nudge', broken=broken)
                        self.messages.append({'role': 'user', 'content': prompt.BROKEN_CALL if broken else prompt.EMPTY_REPLY})
                        continue
                    self._event('unusable_replies', broken=broken, count=nudges + 1)
                    raise ReplyLoopError(prompt.UNUSABLE_STOP.format(count=nudges + 1))
                if self.headless:
                    # kcode run: an answer without finish gets the same decision as finish (one correction per task)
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

    def _task_files(self) -> list[str]:
        """The files this task changed, not what the human had changed before."""
        return sorted(set(changed_since_start(self.facts.snapshot or take_snapshot(self.ws), self.baseline))
                      | set(committed_since(self.ws)[1]) | set(self._beside_git()))

    def _beside_git(self) -> list[str]:
        """What this task wrote where git does not look (an ignored file such as .env, a nested repository, a place
        outside the human allowed): its journal against the files as they are now; and what changed in the same
        repository outside the session's folder."""
        entry = self.journal_entry or [None, '', [], {}]
        first: dict[str, Optional[str]] = {}
        for path, before_sha, *_ in entry[2]:
            first.setdefault(path, before_sha)
        known = set(changed_files(self.ws)) if first else set()
        out = [] if self.ws.shadow else StagedChanges(self.ws).outside(entry[3])
        for path, sha in first.items():
            if path in known or git(self.ws, 'ls-files', '--error-unmatch', '--', path).returncode == 0:
                continue  # git's own answer counts (a tracked file that is not changed was taken back)
            try:
                if self.checkpoints.get_blob(sha) != self.checkpoints._read(path):
                    out.append(path)
            except (OSError, RuntimeError, subprocess.SubprocessError):
                continue
        return sorted(set(out))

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
                                  task=self.tasks[-1] if self.tasks else '', start_text=self._start_text,
                                  beside_git=self._beside_git())
        except Exception as err:  # noqa: BLE001 – reported, the run goes on
            self._event('check_error', error=repr(err)[:500])
            return [Finding('K0', f'final check could not run ({type(err).__name__}: {str(err)[:200]}) – '
                                  'check state unknown.')]
        if finish is not None and finish.get('_plain') and self.headless:
            found = plain_finding(self.ws, self.facts, self.baseline)
            if found is not None:
                findings.insert(0, found)
        return findings

    def _read_finish(self, args: dict, notes: list) -> None:
        """finish as it is meant (``tools.read_finish``). Whether files changed is a fact kcode knows, so a ``result``
        that is missing or none of the three values costs no step. Only when nothing changed and nothing is named as
        open does the model have to say which it is; asked once, a second such call ends the task as open."""
        given = args.get('result')
        read_finish(args, notes)
        if args.get('result') or not args.get('summary'):  # without a report the call itself went wrong
            return
        got = 'missing' if given in (None, '') else f'{str(given).strip()[:80]!r} is none of the three values'
        if args.get('blockers'):
            args['result'] = 'open'
        elif changed_since_start(take_snapshot(self.ws), self.baseline) or committed_since(self.ws)[0] or self._beside_git():
            args['result'] = 'changed'
        elif not self.result_asked:
            self.result_asked = True
            raise ToolError(prompt.RESULT_NEEDED.format(got=got))
        else:
            args.update(result='open', blockers=[prompt.RESULT_UNCLEAR])
        notes.append(prompt.RESULT_READ.format(got=got, result=args['result']))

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
                self._say(f'    final check: {len(findings)} point{"s" if len(findings) > 1 else ""} back to the model')
                return prompt.FINISH_FINDINGS.format(findings='\n'.join(f'- {line}' for line in lines))
        self.findings_after = findings
        self.ctx.finish_request = merged
        if not findings:
            return prompt.FINISH_DONE
        accepted = prompt.FINISH_DONE_OPEN if any(f.blocking for f in findings) else prompt.FINISH_DONE_HINTS
        return accepted.format(findings='; '.join(lines))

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
        head = git(self.ws, 'log', '-1', '--format=%h %s').stdout.strip() or '(no commit yet)'
        branch = git(self.ws, 'rev-parse', '--abbrev-ref', 'HEAD').stdout.strip() or '?'
        files = [p for p in git(self.ws, 'ls-files', '-z', '--cached', '--others', '--exclude-standard', '--', *ENV_PATHSPEC
                                ).stdout.split('\0') if p]
        top: dict[str, int] = {}
        for path in files:
            first, sep, _ = path.partition('/')
            key = first + '/' if sep else first
            top[key] = top.get(key, 0) + 1
        entries = [f'{k} ({n} files)' if k.endswith('/') else k for k, n in sorted(top.items())]
        shown = ', '.join(entries[:60]) + (f', … {len(entries) - 60} more (all via shell ls -A)' if len(entries) > 60 else '')
        changes = self.initial_changes
        test = self.cfg.test_command or detect_test_command(self.ws.repo) or 'none detected (run_tests command=...)'
        if not self.cfg.test_command and ' -m pytest' in test:
            test += f' ({project_python(self.ws.repo)[1]})'
            problem = missing_test_setup(self.ws.repo)
            if problem:
                test += f' – ATTENTION: {problem}'
        counted = self.count_tests_at_start()
        lines = ['folder without Git (diff/undo via kcode\'s shadow copy)' if self.ws.shadow else
                 f'branch {branch}, last commit {head}',
                 'changed before the start (not by you): ' + (', '.join(changes[:20])
                     + (f' (+{len(changes) - 20} more; git_status shows all)' if len(changes) > 20 else '')
                     if changes else 'nothing'),
                 f'test command for run_tests: {test}', *([counted] if counted else []),
                 f'top level ({len(files)} files): {shown or "empty"}']
        return '\n'.join(lines)

    def _system_message(self) -> dict:
        return {'role': 'system', 'content': prompt.system_prompt(str(self.ws.repo), self.instructions, self.ws.shadow)}

    def start_messages(self, task: str) -> None:
        self.messages = [self._system_message(),
                         {'role': 'user', 'content': prompt.task_message(task, self.orientation(), self.permissions.mode),
                          '_task': True, '_task_no': 1}]
        self._event('start', task=task, version=__version__, effort_chosen=self.effort,
                    effort_sent=self.effort_label(self.effort), request=request_params(self.cfg, self.effort),
                    config=self.cfg.public_dict(), sandbox=self.shell.use_bwrap,
                    permissions=self.permissions.describe(), tests_at_start=self.facts.tests_at_start,
                    tools=[t['function']['name'] for t in self.schemas], instructions=self.instruction_files,
                    browser=self.browser_note, search=self.search_note,
                    mcp=[{'server': t.server, 'tool': t.wire} for t in self.mcp.tools], mcp_notes=self.mcp.notes)
        self._announce_mcp()
        if not self.shell.use_bwrap:
            self._say('WARNING: shell runs without the sandbox (bwrap missing/unusable or sandbox=none); '
                      'only the command check protects.')
        if self.instruction_files:
            self._say('instructions: ' + ', '.join(self.instruction_files))

    def ask(self, task: str, grant_text: Optional[str] = None) -> RunResult:
        """The first task or a follow-up in the same session: work, final check (one correction
        turn), report. Background processes and the browser stay open until close()."""
        started = time.time()
        self.shell.interrupted = False
        # Permissions come from the human's own text: the task, or for a project's slash template only
        # what the human typed after it (grant_text).
        self._take_grants(task if grant_text is None else grant_text)
        if self.last_status != 'aborted':
            # A new task: only what it changes counts (earlier tasks' uncommitted work is no change of
            # this one). After an interrupted task the follow-up continues it: its baseline stays.
            if self.ws.shadow:  # without Git: the folder as it is now is the task's base commit
                self.checkpoints.work_base(f'kcode: before task {len(self.tasks) + 1}')
            self.ws.base_commit = self._head()
            self.baseline = take_snapshot(self.ws)
            self.facts.snapshot = dict(self.baseline)
            self.facts.tests_before = test_counts(self.ws, self.baseline)
            self.facts.red_before = None  # L2: which tests are red before this task's first change
            self.facts.epoch += 1  # a test run of an earlier task proves nothing for this one
            self.initial_changes = sorted(self.baseline)
            if not self.tasks:
                self.session_baseline = dict(self.baseline)
                self.session_commit = self.ws.base_commit
        self.ctx.baseline = self.baseline
        title = ' '.join(task.split())
        self._checkpoint(f'before task {len(self.tasks) + 1}: {title[:60]}{"…" if len(title) > 60 else ""}')
        self.permissions.changed = False  # the task message names the mode itself
        from .mentions import attachment_text, find_mentions
        attached = find_mentions(task, self.ws.repo, grant_text)  # @datei in the human's text (grants come from the text only)
        sent = task.rstrip() + attachment_text(attached, self.cfg.vision)
        if not self.messages:
            self.start_messages(sent)
        else:
            self.messages.append({'role': 'user', '_task': True, '_task_no': len(self.tasks) + 1,
                                  'content': self.pending_note + prompt.followup_message(
                sent, self.permissions.mode)})
            self.pending_note = ''
            self._event('followup', task=task)
        if attached:
            self._event('attachments', files=[a.shown for a in attached])
            if self.cfg.vision:
                self.ctx.images += [(str(a.path), f'attachment {a.shown}') for a in attached if a.image]
                self._attach_images()
        self.tasks.append(task)
        self.refused_from = len(self.facts.refused)  # the report names this task's refusals
        if self.next_effort != self.effort:  # the human's change, at the border of two tasks only
            self.effort = self.next_effort
            self._event('effort', effort=self.effort)
        self.ctx.finish_request = None
        self._new_task_check()
        self.seen_results, self.correction_used = set(), None
        self.reply_growth = 1
        status_note = ''
        self.running = True
        self.save_session()  # the task itself is stored before its first (maybe long) model step
        try:
            finish = self._work(self.cfg.max_steps)
        except ReplyLoopError as err:
            finish, status_note = None, str(err)
        except ModelError as err:
            finish, status_note = None, f'model error: {err}'
        except KeyboardInterrupt:
            finish, status_note = None, 'aborted by the human (Ctrl-C).'
            if self.shell.interrupt_ends_task:  # plain terminal: the report starts below the echoed ^C
                self._say('\nCtrl-C: task aborted.')
            self.repair_dangling()
            self._event('interrupted')
        except Exception as err:  # a bug must not lose the run: report written, session resumable
            import traceback
            finish, status_note = None, f'internal error: {type(err).__name__}: {str(err)[:300]}'
            self.repair_dangling('internal error of kcode')
            self._event('internal_error', error=traceback.format_exc()[-2000:])
        if finish is None and not status_note:
            status_note = (f'correction budget of {self.cfg.correction_steps} steps (correction_steps) used up without finish.'
                           if self.correction_exhausted else
                           f'step budget of {self.cfg.max_steps} model steps (max_steps) reached.')
            status_note += ' Continue: kcode resume ' + self.run_dir.name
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
            status = 'aborted'
        elif any(f.blocking for f in after) or blockers or (finish or {}).get('result') == 'open':
            # What the model names as a blocker is open (exit 1); its hints and report-only findings are not.
            status = 'completed_with_open_points'
        else:
            status = 'completed'
        self.last_status, self.running = status, False
        if finish and (answer := str(finish.get('summary') or '').strip()):
            last = next((m for m in reversed(self.messages) if m.get('role') == 'assistant'), None)
            if last is not None:  # what "do option B" refers to must be findable after a boundary
                last['_answer'] = [len(self.tasks), answer]
        files = self._task_files()
        report = self._report(task, finish or {}, status, status_note, before, after, corrections,
                              time.time() - started, files)
        path = self.run_dir / 'report.md'
        path.write_text(report, encoding='utf-8')
        if len(self.tasks) > 1:
            (self.run_dir / f'report-{len(self.tasks)}.md').write_text(report, encoding='utf-8')
        self._event('end', status=status, findings_after=[f.line() for f in after])
        self.save_session()
        return RunResult(status, path, report, before, after, corrections, self.facts.step,
                         self.facts.compactions, self.run_dir, files)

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
                self._say('background processes stopped: ' + ', '.join(stopped))

        def guard() -> None:
            found = git_guard(self.ws.repo).check()  # nothing planted for the human's next git command
            if found:
                self._say(found.strip())

        def browser() -> None:
            if self.ctx.browser is not None and self.ctx.browser.running:
                self.ctx.browser.close()
                self._event('browser_closed')
        try:
            for name, action in (('background processes', procs), ('Git protection', guard), ('browser', browser),
                                 ('MCP', self.mcp.close), ('network', self.shell.close), ('session', self.save_session)):
                step(name, action)
            if problems:
                self._say('cleanup incomplete: ' + '; '.join(problems))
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
        """The human's choice of the reasoning effort (TUI /effort, chat /effort): from the next task on."""
        from .config import effort_levels
        level = str(level).strip().lower()
        if level not in effort_levels(self.cfg):
            raise ValueError(f'effort {level!r} unknown; allowed: {", ".join(effort_levels(self.cfg))}')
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
            label = GRANTS.get(grant, f'write/delete in {grant[len("outside:"):]}' if grant.startswith('outside:') else grant)
            if self.confirm(f'permission detected: {grant} ({label}) for this session'):
                self.shell.grant(grant)
                self._event('grant', grant=grant, source='task')
                self._say(f'permission for this session: {grant}')
            else:
                self._event('grant_declined', grant=grant)
                self._say(f'permission {grant} not taken over (not confirmed; without a terminal: --allow {grant}).')

    # ---- undo -----------------------------------------------------------------------------
    def _checkpoint(self, label: str) -> None:
        """Every task gets its own undo entry (its journal), also when the shadow snapshot fails: the journal of the
        file writes still takes them back, never into the entry of an earlier task."""
        entry: list = [None, label, [], {} if (around := self._around()) is None else {'index': around.at_start()}]
        try:
            entry[0] = self.checkpoints.snapshot(label)
        except (RuntimeError, OSError, subprocess.SubprocessError) as err:
            self._say(f'Note: shadow copy for undo failed ({err}); /undo takes back only the journaled '
                      'writes of this task.')
        self.undo_stack.append(entry)
        self.undone = []
        self.journal_entry = entry

    def _around(self) -> Optional[StagedChanges]:
        return None if self.ws.shadow else StagedChanges(self.ws)

    def _undo_entry(self) -> Optional[list]:
        entry = entry_to_undo(self.checkpoints, self.undo_stack, self.undone)
        return None if entry is None or wrote_nothing(entry) else entry

    def undo_plan(self) -> str:
        """What /undo will do, shown to the human before it ('' = nothing to take back)."""
        try:
            entry = self._undo_entry()
            return '' if entry is None else (f'Take back the changes of {entry[1].removeprefix("before ")}:\n'
                                             + undo_plan(self.checkpoints, entry, self._around()))
        except (RuntimeError, OSError, subprocess.SubprocessError) as err:
            return f'What undo would do cannot be shown: {str(err)[:200]}'

    def nothing_to_undo(self) -> str:
        return nothing_to_undo('Nothing to take back: no task of this session changed a file in this folder.',
                               self._around(), self.undo_stack[0] if self.undo_stack else None)

    def undo(self) -> Optional[UndoOutcome]:
        """Takes back what the last task wrote, hunk by hunk, mode included; changes of others to the same files
        stay (a stretch where a human change overlaps the run's keeps the human version and is named). What it
        cannot take back is named; the entry leaves the stack only when every file was written. None: nothing to undo."""
        try:  # overlaps keep the later version (named in the outcome)
            entry = self._undo_entry()
            if entry is None:
                return None
            outcome = undo_entry(self.checkpoints, entry, f'before /undo of {entry[1]}', index=self._around())
        except (RuntimeError, OSError, subprocess.SubprocessError) as err:
            return UndoOutcome(failed=[f'everything ({str(err)[:200]})'])
        if outcome.ok:
            self.undo_stack.pop()
            self.undone = [outcome.safety, entry] if outcome.back and entry[2:] and entry[2] else []
            if self.journal_entry is entry:
                self.journal_entry = None
        if outcome.done:
            self.pending_note += prompt.UNDO_NOTE.format(files=', '.join(outcome.done))
            self.facts.snapshot = take_snapshot(self.ws)
        self.save_session()
        return outcome

    # ---- session (resume) -----------------------------------------------------------------
    def repair_dangling(self, why: str = 'aborted by the human') -> None:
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
                                          'content': f'[{why} – not (fully) run]'})
            break

    def save_session(self) -> None:
        if not self.messages:
            return
        data = {'version': 1, 'repo': str(self.ws.repo), 'profile': self.cfg.profile, 'model': self.cfg.model,
                'tasks': self.tasks, 'messages': stored_messages(self.messages),
                'baseline': self.baseline, 'initial_changes': self.initial_changes,
                'grants': self.shell.grants, 'undo': self.undo_stack, 'undone': self.undone, 'checkpoint_dir': str(self.checkpoints.git_dir), 'pending_note': self.pending_note,
                'base_commit': self.ws.base_commit,
                # a session read while its task still runs belongs to a killed process: that task was interrupted
                'last_status': 'aborted' if self.running else self.last_status, 'session_started': self.shell.started,
                'session_baseline': self.session_baseline,
                'reads': self.ctx.read_register.save(),
                'session_commit': self.session_commit, 'effort': self.next_effort,
                'effort_configured': self.cfg.reasoning_effort,
                'facts': {'step': self.facts.step, 'known': self.facts.known,
                          'tests': [vars(t) for t in self.facts.tests], 'tool_counts': self.facts.tool_counts,
                          'offloaded': self.facts.offloaded, 'stored': self.facts.stored,
                          'compactions': self.facts.compactions, 'prompt_tokens': self.facts.prompt_tokens,
                          'completion_tokens': self.facts.completion_tokens, 'refused': self.facts.refused,
                          'tests_at_start': self.facts.tests_at_start,
                          'tests_count_tried': self.facts.tests_count_tried,
                          'tests_before': self.facts.tests_before, 'red_before': self.facts.red_before, 'epoch': self.facts.epoch,
                          'probes': [vars(p) for p in self.facts.probes],
                          'cores': list(self.core_records.values())}}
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
            if grant in agent.shell.grants or agent.confirm(f'permission from the stored session: {grant}'):
                agent.shell.grant(grant)
        # (a process killed between a notes turn and its boundary left the notes turn behind)
        agent.messages = [m for m in loaded_messages(data['messages']) if not m.get('_notes_turn')]
        agent.messages[0] = agent._system_message()  # AGENTS.md and the settings as they are now
        agent.tasks = data['tasks']
        # Task messages of a session stored without marks are recognised by their frame; the last one is the newest task.
        followups = [m for m in agent.messages[HEADER_MESSAGES:] if m.get('role') == 'user' and not m.get('_boundary')
                     and (m.get('_task') or FOLLOWUP_HEAD in str(m.get('content')))]
        for number, msg in zip(range(len(agent.tasks), 1, -1), reversed(followups)):
            msg['_task'] = True
            msg.setdefault('_task_no', number)
        agent.ctx.read_register.load(data.get('reads'))
        agent.baseline = data['baseline']
        agent.initial_changes = data['initial_changes']
        agent.undo_stack, agent.undone = data.get('undo') or [], data.get('undone') or []
        agent.pending_note = data.get('pending_note') or ''
        if agent.notepad.migrated:  # once, as a fact: the notes of an older kcode are text now
            agent.pending_note = prompt.NOTEPAD_MIGRATED + agent.pending_note
        agent.ws.base_commit = data.get('base_commit', agent.ws.base_commit)
        if agent.ws.shadow and agent.ws.base_commit and not agent.checkpoints.work_reset(agent.ws.base_commit):
            agent._say('Note: base of the shadow copy no longer present; changes count from now on.')
        agent.last_status = _OLD_STATUS.get(data.get('last_status'), data.get('last_status', ''))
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
        agent.facts.tests = [TestRun(**{k: v for k, v in t.items() if k in TestRun.__dataclass_fields__}) for t in f['tests']]
        agent.facts.tool_counts, agent.facts.offloaded = f['tool_counts'], f['offloaded']
        agent.facts.stored, agent.facts.compactions = f['stored'], f['compactions']
        agent.facts.prompt_tokens = f.get('prompt_tokens', 0)
        agent.facts.completion_tokens = f.get('completion_tokens', 0)
        agent.facts.refused = f.get('refused', [])
        agent.facts.tests_at_start = f.get('tests_at_start')
        agent.facts.tests_count_tried = bool(f.get('tests_count_tried'))
        agent.facts.tests_before = f.get('tests_before') or {}
        agent.facts.red_before = f.get('red_before')
        agent.facts.epoch = int(f.get('epoch') or 0)
        agent.facts.probes = [Probe(**p) for p in f.get('probes') or []]
        agent.core_records = {r['id']: r for r in f.get('cores') or [] if isinstance(r, dict) and 'id' in r}
        agent.ctx.baseline = agent.baseline
        agent.refused_from = len(agent.facts.refused)
        for msg in agent.messages:  # a session stored before the fix may hold unusable arguments
            for wire in msg.get('tool_calls') or []:
                wire['function']['arguments'], _ = normalize_arguments(wire['function'].get('arguments'))
        agent.meter.invalidate()
        agent.repair_dangling('kcode ended during this call')
        agent.steps_since_compaction = 1  # a resumed context above the threshold may compact right away
        agent._event('resume', messages=len(agent.messages),
                     mcp=[{'server': t.server, 'tool': t.wire} for t in agent.mcp.tools], mcp_notes=agent.mcp.notes)
        agent._announce_mcp()
        return agent

    # ---- report ---------------------------------------------------------------------------
    def _report(self, task: str, finish: dict, status: str, note: str, before: list[Finding],
                after: list[Finding], corrections: int, seconds: float, own: list[str]) -> str:
        # Against the task's base commit: staged, unstaged and committed changes alike (a plain `git diff --stat`
        # would hide what is staged)
        stat = git(self.ws, 'diff', '--relative', '--stat', '--no-color', *([self.ws.base_commit] if self.ws.base_commit else []),
                   '--', *ENV_PATHSPEC).stdout.strip()
        untracked = [p for p in changed_files(self.ws, committed=False)
                     if git(self.ws, 'ls-files', '--error-unmatch', p).returncode]
        commits, _ = committed_since(self.ws)
        if commits:
            log = git(self.ws, 'log', '--oneline', '--no-color', commit_range(self.ws)).stdout.strip()
            stat = (stat + '\n' if stat else '') + f'Commits of this task ({commits}):\n{log}'
        open_points = [note] if note else []
        refused = list(dict.fromkeys(self.facts.refused[self.refused_from:]))
        open_points += [str(p) for p in finish.get('blockers') or [] if str(p).strip()]
        open_points += [f'final check: {f.line()}' for f in after if f.blocking]
        hints = [str(p) for p in finish.get('hints') or [] if str(p).strip()]
        hints += [f'final check: {f.line()}' for f in after if not f.blocking]
        hints += info_points(self.ws, self.facts, self.cfg.test_command, self.browser_ok)
        if self.window_note:
            hints.append(self.window_note)
        lines = [
            f'# Report – {status.replace("_", " ")}', '',
            f'**Task:** {task.strip()}', '',
            '## Model report',
            (finish.get('summary') or '(no report)') + (' *(ended without a finish call)*' if finish.get('_plain') else ''), '',
            *(['### First report (before the correction turn)', finish['_first_summary'], '']
              if finish.get('_first_summary') else []),
            '## Changed files (shadow copy, folder without Git)' if self.ws.shadow else '## Changed files (git)',
            f'Changed in this task (per kcode): {path_list(own, 50)}',
            '```', (stat or '(no changes to versioned files)')
            + (('\nnew: ' + ', '.join(untracked)) if untracked else ''), '```', '',
            '## Tests',
            '\n'.join(self._test_lines(self.facts.snapshot, '`')) or 'no tests run', '',
            '## Further checks (recorded by kcode)',
            '\n'.join(f'- {line}' for line in self._probe_lines(self.facts.snapshot)) or 'none', '',
            '## Final check',
            ('First pass: ' + ('; '.join(f.line() for f in before) if before else 'without findings')),
            (f'Correction turn: {corrections}' + (' – afterwards: ' + ('; '.join(f.line() for f in after) if after
                                                               else 'without findings') if corrections else '')), '',
            '## Open points',
            '\n'.join(f'- {p}' for p in open_points) if open_points else 'none', '',
            '## Hints',
            '\n'.join(f'- {p}' for p in hints) if hints else 'none', '',
            '## Refused actions (by kcode)',
            '\n'.join(f'- {r}' for r in refused if not _by_human(r)) or 'none', '',
            '## Refused by the human',
            '\n'.join(f'- {r}' for r in refused if _by_human(r)) or 'none', '',
            '## Notepad (kept by the model)',
            self.notepad.render(), '',
            '## Run data',
            f'Model steps {self.facts.step}, compactions {self.facts.compactions}, '
            f'offloaded outputs {self.facts.offloaded}, stored outputs {self.facts.stored}, '
            f'duration {seconds:.0f}s, effort {self.effort_label(self.effort)}, sandbox {"bwrap" if self.shell.use_bwrap else "off"}, '
            f'tools {json.dumps(self.facts.tool_counts, ensure_ascii=False)}',
            f'session tokens: {self.facts.prompt_tokens} prompt / {self.facts.completion_tokens} reply'
            + (f', cost {self.cost()}' if self.cost() else ''),
            f'Run directory: {self.run_dir}',
            f'Session permissions: {", ".join(self.shell.grants) or "none"}',
            f'Permissions: {self.permissions.describe()}',
        ]
        if self.undo_stack and (stat or untracked):
            lines.append(f'Undo the file changes of this task: kcode undo {self.run_dir.name}')
        if not self.shell.use_bwrap:
            lines.append('Note: shell ran without the sandbox.')
        earlier = [p for p in self.initial_changes if self.baseline.get(p) != self.session_baseline.get(p)]
        before_session = [p for p in self.initial_changes if p not in earlier]
        if before_session:
            lines.append(f'Note: already changed before this session: {", ".join(before_session)}')
        if earlier:
            lines.append(f'Note: already changed during this session, before this task: {", ".join(earlier)}')
        lines += [f'Note: {note}' for note in self.mcp.notes]
        return '\n'.join(lines) + '\n'
