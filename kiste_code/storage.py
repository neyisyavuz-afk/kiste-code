"""Tool-result storage: large or old tool output lives in files, the context holds a reference.

One structure for every kind of output (shell, tests, search, offloaded old results): an id
``T<n>``, a file ``outputs/T<n>.txt`` in the run directory and line-based paging through
``read_output(id, offset, limit)``. Nothing is cut silently: every short view says how much more
there is and the exact call that shows it.
"""
from __future__ import annotations

import re
from pathlib import Path

_IDENT = re.compile(r'T?([1-9]\d*)')


def split_lines(text: str) -> list[str]:
    """The lines as editors, compilers and ripgrep count them: only ``\\n`` ends a line (a CR before it is dropped).
    ``str.splitlines`` also splits at form feeds, U+2028 and lone CRs, so its numbers drift from every other tool."""
    lines = text.split('\n')
    if not lines[-1]:
        lines.pop()
    return [line[:-1] if line.endswith('\r') else line for line in lines]


DEFAULT_REST = "; full line: use shell (sed -n '{line}p' <file> | cut -c{col}-)"


def page_lines(text: str, offset: int, limit: int, max_chars: int,
               line_overhead: int = 0, rest: str = DEFAULT_REST) -> tuple[str, int, int, int]:
    """Lines ``offset``..; at most ``limit`` lines and ``max_chars`` characters.

    ``line_overhead`` is what the caller adds per line (e.g. a line-number prefix), so the shown
    page stays inside ``max_chars``. Returns (page, first_line, last_line, total_lines); 1-based. A single line
    longer than ``max_chars`` is shown in part; its marker names the remainder with ``rest`` (formatted with
    ``line`` and ``col``, the first character not shown), so nothing is skipped.
    """
    lines = split_lines(text)
    total = len(lines)
    start = max(offset, 1)
    out: list[str] = []
    used = 0
    last = start - 1
    for number in range(start, min(total, start + limit - 1) + 1):
        line = lines[number - 1]
        if used + len(line) + 1 + line_overhead > max_chars and out:
            break
        if len(line) > max_chars:
            more = rest.format(line=number, col=max_chars + 1) if rest else ''
            line = line[:max_chars] + f' …[line shortened, {len(line)} chars{more}]'
        out.append(line)
        used += len(line) + 1 + line_overhead
        last = number
    return '\n'.join(out), start, last, total


class OutputStore:
    def __init__(self, root: Path):
        self.root = Path(root) / 'outputs'
        self.root.mkdir(parents=True, exist_ok=True)
        self._count = len(list(self.root.glob('T*.txt')))

    def put(self, text: str, label: str) -> str:
        self._count += 1
        ident = f'T{self._count}'
        (self.root / f'{ident}.txt').write_text(text, encoding='utf-8')
        (self.root / f'{ident}.label').write_text(label, encoding='utf-8')
        return ident

    def keep(self, text: str, label: str) -> str:
        """``put`` for a text that is stored again at every start: the same text keeps its id."""
        for ident in self.ids():
            if self.label(ident) == label and self.get(ident) == text:
                return ident
        return self.put(text, label)

    def ids(self) -> list[str]:
        return sorted((p.stem for p in self.root.glob('T*.txt')), key=lambda s: int(s[1:]))

    def index(self, last: int = 20, width: int = 100) -> list[str]:
        """One short line per stored output (newest ``last``): id, what produced it (tool + arguments), size – so after
        a boundary the model finds the right T<n> instead of producing it again."""
        rows = []
        for ident in self.ids()[-last:]:
            label = ' '.join(self.label(ident).split())
            label = label if len(label) <= width else label[:width - 1] + '…'
            try:
                size = (self.root / f'{ident}.txt').stat().st_size
            except OSError:
                continue
            rows.append(f'{ident}: {label or "tool output"} ({size} characters)')
        return rows

    @staticmethod
    def normalize(ident) -> str:
        """An output id is an internal name (``T<n>``), never a path: ' t3 ' and '3' are taken as T3, anything else is
        refused before a file is touched."""
        text = str(ident).strip()
        m = _IDENT.fullmatch(text.upper())
        if not m:
            raise KeyError(f'output id {text[:40]!r} invalid; allowed: T<number>, e.g. "T3"')
        return f'T{m.group(1)}'

    def get(self, ident: str) -> str:
        ident = self.normalize(ident)
        path = self.root / f'{ident}.txt'
        if not path.is_file():
            known = self.ids()
            shown = (', '.join(known[-20:]) + (f' (last 20 of {len(known)} stored outputs; older ids remain valid)'
                                               if len(known) > 20 else '')) if known else 'none'
            raise KeyError(f'output {ident!r} does not exist; available: {shown}')
        return path.read_text(encoding='utf-8')

    def size(self, ident: str) -> int:
        ident = self.normalize(ident)
        try:
            return (self.root / f'{ident}.txt').stat().st_size
        except OSError:
            return 0

    def label(self, ident: str) -> str:
        try:
            ident = self.normalize(ident)
        except KeyError:
            return ''
        path = self.root / f'{ident}.label'
        return path.read_text(encoding='utf-8') if path.is_file() else ''

    def reference(self, ident: str, text: str, reason: str) -> str:
        lines = text.count('\n') + 1
        return (f'[{reason}: {ident} – {len(text)} chars, {lines} lines, {self.label(ident)}. '
                f"Read with read_output(id='{ident}', offset=1, limit=200)]")

    def preview(self, ident: str, text: str, head_chars: int, tail_chars: int) -> str:
        """Head and tail of a stored output, in whole lines where they are not too long, with the read_output call
        for what is between them (for shell/test output)."""
        if len(text) <= head_chars + tail_chars:
            return text
        end, start = text.rfind('\n', head_chars // 2, head_chars) + 1, len(text) - tail_chars
        end = end or head_chars
        start = text.find('\n', start - 1, start + tail_chars // 2) + 1 or start
        head, tail = text[:end].rstrip('\n'), text[start:]
        line, col = text.count('\n', 0, end) + 1, end - (text.rfind('\n', 0, end) + 1) + 1
        return (f'{head}\n…[{start - end} characters omitted; complete in {ident}; from here on: '
                f"read_output(id='{ident}', offset={line}, col={col})]…\n{tail}")
