"""The conversation as blocks (user, assistant, reasoning, tool call + result, notes) and their
rendering to prompt_toolkit fragments, with diff highlighting for tool output and the diff viewer."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Optional


TOOL_RESULT_LINES = 8    # lines of a tool result shown inline (the full text stays in the session)
_DIFF_HUNK = re.compile(r'^@@ .* @@')
_ESCAPES = re.compile(r'\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)')
_CONTROL = re.compile(r'[\x00-\x08\x0b-\x1f\x7f]')
_SUMMARY_KEYS = ('path', 'command', 'pattern', 'paths', 'query', 'url', 'select', 'name', 'id', 'summary')
# A tool result may still word its verdict in German (the headless messages) or in English: read both.
_ERROR_HEADS = ('Fehler', 'Error')
_REFUSED_HEADS = ('Abgelehnt', 'Refused', 'Rejected')
PLAIN_END = '*(ended without a finish call)*'  # appended to the summary of a plain answer (agent._report)
# Report headings (English; the German ones of reports saved by older versions are still recognised).
_SECTIONS = {'summary': ('Model report', 'Bericht des Modells'),
             'files': ('Geänderte Dateien', 'Changed files'),
             'tests': ('Tests',),
             'open': ('Offene Punkte', 'Open points', 'Open items'),
             'hints': ('Hints', 'Hinweise')}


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
    rows: Optional[tuple] = field(default=None, repr=False, compare=False)  # (key, screen rows) of the last drawing


def plain(text: str) -> str:
    """Tool output as it reads on a terminal: no colour codes or control characters, tabs as blanks, of a line
    redrawn with carriage returns (a progress bar) the last state."""
    if '\x1b' in text:
        text = _ESCAPES.sub('', text)
    if '\r' in text:
        text = '\n'.join(line.rstrip('\r').rsplit('\r', 1)[-1] for line in text.split('\n'))
    if '\t' in text:
        text = '\n'.join(line.expandtabs(4) for line in text.split('\n'))
    return _CONTROL.sub('', text)


def tool_summary(name: str, arguments: str, full: bool = False) -> str:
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
            if full:
                return plain(str(value)).strip('\n')
            text = plain(str(value)).replace('\n', ' ⏎ ')
            return text[:90] + (' …' if len(text) > 90 else '')
    return ''


def diff_lines(text: str) -> list[tuple[str, str]]:
    """(style, line) of every line. Colors only inside a diff: elsewhere "- item" is a list and "-rw-r--r--" a file mode."""
    lines, inside, out = text.splitlines(), False, []
    is_diff = any(_DIFF_HUNK.match(line) for line in lines)
    for line in lines:
        style = ''
        if _DIFF_HUNK.match(line):
            inside, style = True, 'class:diff-hunk'
        elif is_diff and line.startswith(('--- ', '+++ ', 'diff --git')):
            inside, style = False, 'class:diff-hunk' if line.startswith('diff') else 'class:diff-file'
        elif inside and line.startswith(('+', '-')):
            style = 'class:diff-add' if line[0] == '+' else 'class:diff-del'
        elif line and line[0] not in ' \\':
            inside = False
        out.append((style, line))
    return out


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
    styles = [style for style, _line in diff_lines(text)]
    plus, minus = styles.count('class:diff-add'), styles.count('class:diff-del')
    return f'+{plus} −{minus}' if plus or minus else ''


def diff_fragments(text: str, base: str = 'class:viewer') -> list:
    return [(style or base, line + '\n') for style, line in diff_lines(plain(text))]


def _indented(style: str, text: str, indent: str = '    ') -> list:
    """``indent`` may hold a sign ("  ! "): it stands before the first line only."""
    return [(style, (' ' * len(indent) if i else indent) + line + '\n') for i, line in enumerate(text.splitlines() or [''])]


_INLINE = re.compile(r'(`[^`\n]+`|\*\*[^*\n]+\*\*|(?<![\w*])\*[^\s*](?:[^*\n]*[^\s*])?\*(?![\w*]))')
_HEADING = re.compile(r'^(#{1,6})\s+(.*)$')
_BULLET = re.compile(r'^(\s*)[-*+]\s+(.*)$')
_NUMBERED = re.compile(r'^(\s*)(\d+[.)])\s+(.*)$')


def _inline(text: str, base: str) -> list:
    """`code`, **bold** and *italic* inside a line; everything else in ``base``."""
    out = []
    for part in _INLINE.split(text):
        if not part:
            continue
        if part.startswith('`') and part.endswith('`') and len(part) > 2:
            out.append(('class:md-code', part[1:-1]))
        elif part.startswith('**') and part.endswith('**') and len(part) > 4:
            out.append(('class:md-bold', part[2:-2]))
        elif part.startswith('*') and part.endswith('*') and len(part) > 2:
            out.append(('class:md-italic', part[1:-1]))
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
    return {'completed': 'class:report-ok', 'completed_with_open_points': 'class:report-open'}.get(status, 'class:report-bad')


def render(blocks: list[Block], details: bool, width: int = 100) -> list:
    """The conversation as fragments (see ``render_block``)."""
    return [fragment for block in blocks for fragment in render_block(block, details, width)]


def render_block(block: Block, details: bool, width: int = 100) -> list:
    """Layout like the leading terminal agents: the human's text after '›', kcode's answers as Markdown after '●', every
    tool call as one '●' line (name, argument, verdict) with its result below a '⎿' gutter, reports between two rules.
    ``details`` (Ctrl-O): reasoning, commands and tool results in full."""
    rule_width = max(20, min(width, 120) - 2)
    text = plain(block.text)
    out: list = []
    if block.kind == 'user':
        lines = text.splitlines() or ['']
        out += [('class:user-label', '› '), ('class:user', lines[0] + '\n')]
        out += [('class:user', '  ' + line + '\n') for line in lines[1:]]
        out.append(('', '\n'))
    elif block.kind == 'assistant':
        if not text.strip() and not block.live:
            return out
        body = markdown(text.strip('\n'), indent='  ')
        if body and body[0] == ('', '  '):
            body = body[1:]
        out += [('class:kcode-label', '● ')] + body + [('', '\n')]
    elif block.kind == 'reasoning':
        if not text.strip():
            return out
        if details:
            out.append(('class:reasoning-head', '  ∴ Reasoning' + (' …' if block.live else '') + '\n'))
            out += _indented('class:reasoning', text.strip(), '    ')
        else:
            out.append(('class:reasoning-head', f'  ∴ Reasoning ({len(block.text)} chars{", running" if block.live else ""})'
                                                ' – Ctrl-O shows\n'))
    elif block.kind == 'tool':
        pending = block.result is None
        result = plain(block.result or '')
        note = '' if pending else result_note(block.name, result)
        failed = note in ('error', 'refused') or note.startswith('failed')
        dot = 'class:tool-dot-run' if pending else ('class:tool-bad' if failed else 'class:tool-dot')
        out += [(dot, '● '), ('class:tool-error' if failed else 'class:tool', block.name)]
        first, *more = tool_summary(block.name, block.args, full=details).split('\n')
        if first:
            out.append(('class:tool-args', f'  {first}'))
        if pending:
            out.append(('class:tool-note', '  running …'))
        elif note:
            style = ('class:tool-bad' if failed else 'class:tool-ok' if note.startswith('passed') else 'class:tool-note')
            out.append((style, f'  {note}'))
        out.append(('', '\n'))
        out += [('class:tool-args', f'    {line}\n') for line in more]
        if result and (failed or block.name != 'finish'):  # the report follows an accepted finish call
            lines = diff_lines(result)
            shown = lines if details else lines[:TOOL_RESULT_LINES]
            for i, (style, line) in enumerate(shown):
                out += [('class:tool-gutter', '  ⎿ ' if i == 0 else '    '), (style or 'class:tool-output', line + '\n')]
            if len(lines) > len(shown):
                rest = len(lines) - len(shown)
                out.append(('class:tool-more', f'    … {rest} more line{"s" if rest > 1 else ""} (Ctrl-O shows all)\n'))
    elif block.kind == 'info':
        out += _indented('class:info', text, '  · ')
    elif block.kind == 'warn':
        out += _indented('class:warn', text, '  ! ')
    elif block.kind == 'error':
        out += _indented('class:error', text, '  ✗ ')
    elif block.kind == 'report':
        status = block.data.get('status', '')
        title = f'── Report: {status.replace("_", " ")} '
        out.append((_report_style(status), title + '─' * max(4, rule_width - len(title)) + '\n'))
        out += (_compact_report(text, block.data.get('answer', '')) if block.data.get('compact') else
                markdown(text, indent='  ', base='class:report'))
        out.append(('class:rule', '─' * rule_width + '\n\n'))
    elif block.kind == 'rule':
        title = f'──── {text} '
        if len(title) > rule_width - 4:
            title = title[:rule_width - 6] + '… '
        out.append(('class:rule', title + '─' * max(4, rule_width - len(title)) + '\n\n'))
    return out


def report_sections(report: str) -> dict[str, str]:
    """The sections of a kcode report (``## Title`` -> text)."""
    out = {}
    for part in report.split('\n## ')[1:]:
        title, _, body = part.partition('\n')
        out.setdefault(title.strip(), body.strip())  # the first one: a notepad may repeat a title
    return out


def _section(sec: dict[str, str], key: str) -> str:
    """A report section by its known headings (German or English); '' when it is missing."""
    return next((sec[name] for name in _SECTIONS[key] if name in sec), '')


def _compact_report(report: str, answer: str = '') -> list:
    """What a human reads after a task: the model's summary, changed files, tests, open points and
    hints – the final check details and the notepad stay in /report. ``answer``: the reply that already stands above
    (a plain answer is its own summary and is not shown twice); a task that changed nothing names no files."""
    sec = report_sections(report)
    out: list = []
    summary = _section(sec, 'summary').removesuffix(PLAIN_END).strip()
    if summary and summary != answer.strip():
        out += markdown(summary, indent='  ', base='class:report')
    files = next((v for k, v in sec.items() if any(k.startswith(name) for name in _SECTIONS['files'])), '').strip('`\n ')
    lines = [ln for ln in files.splitlines() if ln.strip() and not ln.startswith('```')]
    changed = bool(lines) and not lines[0].startswith(('(keine', '(none')) and not lines[0].endswith(': none')
    if changed:
        out.append(('class:tool-note', '  Files\n'))
        out += [('class:report', f'    {ln.strip()}\n') for ln in lines[:12]]
        if len(lines) > 12:
            out.append(('class:tool-more', f'    … {len(lines) - 12} more (/report)\n'))
    tests = _section(sec, 'tests')
    if tests and (changed or tests != 'no tests run'):
        # "passed (exit 0) – `cmd` – 2 passed in 0.01s": the verdict and the counts (the command is in /report)
        first = re.sub(r' – `[^`]*`', '', tests.splitlines()[0]).replace('`', '')
        out += [('class:tool-note', '  Tests  '), ('class:tool-ok' if first.startswith(('grün', 'green', 'passed')) else
                                                   'class:tool-bad' if first.startswith(('rot', 'red', 'failed')) else 'class:report',
                                                   first[:150] + '\n')]
    for key, label, style in (('open', 'Open points', 'class:report-open'), ('hints', 'Hints', 'class:info')):
        body = _section(sec, key)
        if key == 'hints' and not changed:  # "changes are not covered by tests" without a change
            body = '\n'.join(ln for ln in body.splitlines() if 'changes are not covered' not in ln)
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
