"""The conversation as blocks (user, assistant, reasoning, tool call + result, notes) and their
rendering to prompt_toolkit fragments, with diff highlighting for tool output and the diff viewer."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Optional

TOOL_RESULT_LINES = 8    # lines of a tool result shown inline (the full text stays in the session)
_DIFF_HUNK = re.compile(r'^@@ .* @@')
_SUMMARY_KEYS = ('path', 'command', 'pattern', 'paths', 'query', 'url', 'select', 'name', 'id', 'summary')
# A tool result may still word its verdict in German (the headless messages) or in English: read both.
_ERROR_HEADS = ('Fehler', 'Error')
_REFUSED_HEADS = ('Abgelehnt', 'Refused', 'Rejected')
# Report headings the headless report may use (German wording until it is translated, then English).
_SECTIONS = {'summary': ('Bericht des Modells', 'Report of the model', 'Model report', 'Report from the model'),
             'files': ('Geänderte Dateien', 'Changed files'),
             'tests': ('Tests',),
             'open': ('Offene Punkte', 'Open points', 'Open items'),
             'hints': ('Hinweise', 'Hints', 'Notes')}
STATUS_LABELS = {'abgeschlossen': 'completed', 'abgeschlossen_mit_offenen_punkten': 'completed with open points',
                 'abgebrochen': 'aborted'}


@dataclass
class Block:
    kind: str                 # user | assistant | reasoning | tool | info | warn | error | report | rule
    text: str = ''
    name: str = ''            # tool name
    args: str = ''            # tool arguments (JSON text)
    result: Optional[str] = None
    call_id: str = ''
    live: bool = False        # still streaming
    data: dict = field(default_factory=dict)


def tool_summary(name: str, arguments: str) -> str:
    try:
        args = json.loads(arguments) if arguments else {}
    except ValueError:
        return arguments[:80]
    if not isinstance(args, dict):
        return ''
    for key in _SUMMARY_KEYS:
        value = args.get(key)
        if isinstance(value, list):
            value = ', '.join(map(str, value[:4])) + (' …' if len(value) > 4 else '')
        if value:
            text = str(value).replace('\n', ' ⏎ ')
            return text[:90] + (' …' if len(text) > 90 else '')
    return ''


def diff_counts(text: str) -> tuple[int, int]:
    plus = minus = 0
    for line in text.splitlines():
        if line.startswith('+') and not line.startswith('+++'):
            plus += 1
        elif line.startswith('-') and not line.startswith('---'):
            minus += 1
    return plus, minus


def result_note(name: str, text: str) -> str:
    """A short verdict after the tool name: diff size, test state, error."""
    first = text.lstrip().split('\n', 1)[0]
    if first.startswith(_ERROR_HEADS + _REFUSED_HEADS):
        return 'error' if first.startswith(_ERROR_HEADS) else 'refused'
    if name in ('run_tests',) or first.startswith('exit '):
        ok = re.match(r'exit (\d+)', first)
        tail = next((ln.strip() for ln in reversed(text.splitlines()) if ln.strip()), '')
        if ok:
            verdict = 'passed' if ok.group(1) == '0' else f'failed (exit {ok.group(1)})'
            return verdict + (f' ({tail[:60]})' if tail and tail != first else '')
    plus, minus = diff_counts(text)
    if plus or minus:
        return f'+{plus} −{minus}'
    return ''


def diff_style(line: str) -> str:
    if line.startswith('+++') or line.startswith('---'):
        return 'class:diff-file'
    if line.startswith('+'):
        return 'class:diff-add'
    if line.startswith('-'):
        return 'class:diff-del'
    if _DIFF_HUNK.match(line) or line.startswith('diff --git'):
        return 'class:diff-hunk'
    return ''


def diff_fragments(text: str, base: str = 'class:viewer') -> list:
    out = []
    for line in text.splitlines():
        out.append((diff_style(line) or base, line + '\n'))
    return out


def _indented(style: str, text: str, indent: str = '    ') -> list:
    return [(style, indent + line + '\n') for line in (text.splitlines() or [''])]


_INLINE = re.compile(r'(`[^`\n]+`|\*\*[^*\n]+\*\*)')
_HEADING = re.compile(r'^(#{1,6})\s+(.*)$')
_BULLET = re.compile(r'^(\s*)[-*+]\s+(.*)$')
_NUMBERED = re.compile(r'^(\s*)(\d+[.)])\s+(.*)$')


def _inline(text: str, base: str) -> list:
    """`code` and **bold** inside a line; everything else in ``base``."""
    out = []
    for part in _INLINE.split(text):
        if not part:
            continue
        if part.startswith('`') and part.endswith('`') and len(part) > 2:
            out.append(('class:md-code', part[1:-1]))
        elif part.startswith('**') and part.endswith('**') and len(part) > 4:
            out.append(('class:md-bold', part[2:-2]))
        else:
            out.append((base, part))
    return out


def markdown(text: str, indent: str = '  ', base: str = 'class:assistant') -> list:
    """The Markdown a model writes, as terminal text: headings bold without '#', bullets '•', numbered
    lists, `code` and **bold** inline, fenced code blocks set off with a gutter. No HTML, no tables
    beyond plain text (they stay readable as they are)."""
    out: list = []
    fence = False
    for line in text.splitlines() or ['']:
        stripped = line.strip()
        if stripped.startswith('```'):
            fence = not fence
            lang = stripped[3:].strip()
            if fence and lang:
                out.append(('class:tool-gutter', f'{indent}┌ {lang}\n'))
            continue
        if fence:
            out += [('class:tool-gutter', f'{indent}│ '), ('class:md-block', line), ('', '\n')]
            continue
        m = _HEADING.match(line)
        if m:
            out += [('', indent), ('class:md-heading', m.group(2).strip()), ('', '\n')]
            continue
        m = _BULLET.match(line)
        if m:
            out += [('', indent + m.group(1)), ('class:md-bullet', '• ')] + _inline(m.group(2), base) + [('', '\n')]
            continue
        m = _NUMBERED.match(line)
        if m:
            out += [('', indent + m.group(1)), ('class:md-bullet', m.group(2) + ' ')] + _inline(m.group(3), base) + [('', '\n')]
            continue
        if stripped.startswith('>'):
            out += [('class:md-quote', indent + '│ ' + stripped.lstrip('> ').rstrip()), ('', '\n')]
            continue
        out += [('', indent)] + _inline(line, base) + [('', '\n')]
    return out


def _report_style(status: str) -> str:
    return {'abgeschlossen': 'class:report-ok', 'abgeschlossen_mit_offenen_punkten': 'class:report-open',
            'completed': 'class:report-ok', 'completed_with_open_points': 'class:report-open'}.get(
        status, 'class:report-bad')


def render(blocks: list[Block], show_reasoning: bool, width: int = 100) -> list:
    """The conversation as fragments. Layout like the leading terminal agents: the human's text after
    '›', kch's answers as Markdown after '●', every tool call as one '●' line (name, argument, verdict)
    with its result below a '⎿' gutter, reports between two rules."""
    rule_width = max(20, min(width, 120) - 2)
    out: list = []
    for block in blocks:
        if block.kind == 'user':
            lines = block.text.splitlines() or ['']
            out += [('class:user-label', '› '), ('class:user', lines[0] + '\n')]
            out += [('class:user', '  ' + line + '\n') for line in lines[1:]]
            out.append(('', '\n'))
        elif block.kind == 'assistant':
            if not block.text.strip() and not block.live:
                continue
            body = markdown(block.text.strip('\n'), indent='  ')
            if body and body[0] == ('', '  '):
                body = body[1:]
            out += [('class:kch-label', '● ')] + body + [('', '\n')]
        elif block.kind == 'reasoning':
            if not block.text.strip():
                continue
            if show_reasoning:
                out.append(('class:reasoning-head', '  ∴ Reasoning' + (' …' if block.live else '') + '\n'))
                out += _indented('class:reasoning', block.text.strip(), '    ')
            else:
                out.append(('class:reasoning-head', f'  ∴ Reasoning ({len(block.text)} chars{", running" if block.live else ""})'
                                                    ' – Ctrl-O shows\n'))
        elif block.kind == 'tool':
            pending = block.result is None
            note = '' if pending else result_note(block.name, block.result or '')
            failed = note in ('error', 'refused') or note.startswith('failed')
            dot = 'class:tool-dot-run' if pending else ('class:tool-bad' if failed else 'class:tool-dot')
            out += [(dot, '● '), ('class:tool-error' if failed else 'class:tool', block.name)]
            summary = tool_summary(block.name, block.args)
            if summary:
                out.append(('class:tool-args', f'  {summary}'))
            if pending:
                out.append(('class:tool-note', '  running …'))
            elif note:
                style = ('class:tool-bad' if failed else 'class:tool-ok' if note.startswith('passed') else 'class:tool-note')
                out.append((style, f'  {note}'))
            out.append(('', '\n'))
            if not pending and block.result and block.name != 'finish':  # the report follows the finish call
                lines = block.result.splitlines()
                shown = lines[:TOOL_RESULT_LINES]
                for i, line in enumerate(shown):
                    out += [('class:tool-gutter', '  ⎿ ' if i == 0 else '    '),
                            (diff_style(line) or 'class:tool-output', line + '\n')]
                if len(lines) > len(shown):
                    out.append(('class:tool-more', f'    … {len(lines) - len(shown)} more line{"s" if len(lines) - len(shown) > 1 else ""} (/trace, report)\n'))
        elif block.kind == 'info':
            out += _indented('class:info', block.text, '  · ')
        elif block.kind == 'warn':
            out += _indented('class:warn', block.text, '  ! ')
        elif block.kind == 'error':
            out += _indented('class:error', block.text, '  ✗ ')
        elif block.kind == 'report':
            status = block.data.get('status', '')
            label = STATUS_LABELS.get(status, status.replace('_', ' '))
            title = f'── Report: {label} '
            out.append((_report_style(status), title + '─' * max(4, rule_width - len(title)) + '\n'))
            if block.data.get('compact'):
                out += _compact_report(block.text)
                out.append(('class:rule', '─' * rule_width + '\n\n'))
                continue
            out += markdown(block.text, indent='  ', base='class:report')
            out.append(('class:rule', '─' * rule_width + '\n\n'))
        elif block.kind == 'rule':
            title = f'──── {block.text} '
            if len(title) > rule_width - 4:
                title = title[:rule_width - 6] + '… '
            out.append(('class:rule', title + '─' * max(4, rule_width - len(title)) + '\n\n'))
    return out


def report_sections(report: str) -> dict[str, str]:
    """The sections of a kch report (``## Title`` -> text)."""
    out = {}
    for part in report.split('\n## ')[1:]:
        title, _, body = part.partition('\n')
        out[title.strip()] = body.strip()
    return out


def _section(sec: dict[str, str], key: str) -> str:
    """A report section by its known headings (German or English); '' when it is missing."""
    return next((sec[name] for name in _SECTIONS[key] if name in sec), '')


def _compact_report(report: str) -> list:
    """What a human reads after a task: the model's summary, changed files, tests, open points and
    hints – the final check details and the notepad stay in /report."""
    sec = report_sections(report)
    out: list = []
    summary = _section(sec, 'summary')
    if summary:
        out += markdown(summary, indent='  ', base='class:report')
    files = next((v for k, v in sec.items() if any(k.startswith(name) for name in _SECTIONS['files'])), '').strip('`\n ')
    if files and not files.startswith(('(keine', '(none')):
        lines = [ln for ln in files.splitlines() if ln.strip() and not ln.startswith('```')]
        out.append(('class:tool-note', '  Files\n'))
        out += [(diff_style(ln) or 'class:report', f'    {ln.strip()}\n') for ln in lines[:12]]
        if len(lines) > 12:
            out.append(('class:tool-more', f'    … {len(lines) - 12} more (/report)\n'))
    tests = _section(sec, 'tests')
    if tests:
        # "passed (exit 0) – `cmd` – 2 passed in 0.01s": the verdict and the counts (the command is in /report)
        first = re.sub(r' – `[^`]*`', '', tests.splitlines()[0]).replace('`', '')
        out += [('class:tool-note', '  Tests  '), ('class:tool-ok' if first.startswith(('grün', 'green', 'passed')) else
                                                   'class:tool-bad' if first.startswith(('rot', 'red', 'failed')) else 'class:report',
                                                   first[:150] + '\n')]
    for key, label, style in (('open', 'open points', 'class:report-open'), ('hints', 'notes', 'class:info')):
        body = _section(sec, key)
        if body and body.strip() not in ('keine', 'none'):
            out.append((style, f'  {label}\n'))
            out += markdown(body, indent='    ', base='class:report')
    out.append(('class:tool-more', '  /report shows the whole report (final check, notepad, run data)\n'))
    return out


class Transcript:
    def __init__(self):
        self.blocks: list[Block] = []
        self.live: dict[str, Optional[Block]] = {'reasoning': None, 'assistant': None}

    def add(self, kind: str, text: str = '', **kw) -> Block:
        block = Block(kind, text, **kw)
        self.blocks.append(block)
        return block

    def tool(self, call_id: str) -> Optional[Block]:
        return next((b for b in reversed(self.blocks) if b.kind == 'tool' and b.call_id == call_id), None)

    def stream(self, kind: str, piece: str) -> None:
        key = 'reasoning' if kind == 'reasoning' else 'assistant'
        block = self.live.get(key)
        if block is None:
            block = self.add(key, '', live=True)
            self.live[key] = block
        block.text += piece

    def start_step(self) -> None:
        self.live = {'reasoning': None, 'assistant': None}

    def finish_step(self, reasoning: str, content: str) -> None:
        """The stored reply replaces what was streamed (one truth: the session's message)."""
        for key, text in (('reasoning', reasoning), ('assistant', content)):
            block = self.live.get(key)
            if block is None and text.strip():
                block = self.add(key, '')
            if block is not None:
                block.text, block.live = text, False
        self.live = {'reasoning': None, 'assistant': None}
