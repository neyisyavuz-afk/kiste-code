"""Read register: which line ranges of a file the model has read (unchanged since the read).
Recorded only for lines actually shown (no gaps bridged), invalidated on change, shown at compaction."""
from __future__ import annotations
from dataclasses import dataclass, field
from typing import Optional
from .context import BOUNDARY_LISTS_CHARS
@dataclass
class _FileReads:
    digest: str
    ranges: list[tuple[int, int]] = field(default_factory=list)
class ReadRegister:
    def __init__(self) -> None:
        self.files: dict[str, _FileReads] = {}
    def record(self, rel: str, digest: str, first: int, last: int) -> None:
        """Record the inclusive line range actually shown; a changed file starts a fresh record."""
        if last < first:
            return
        rec = self.files.pop(rel, None)
        if rec is None or rec.digest != digest:
            rec = _FileReads(digest)
        self.files[rel] = rec  # the most recently read file is the last entry
        intervals = sorted([*rec.ranges, (first, last)])
        merged: list[tuple[int, int]] = []
        for a, b in intervals:
            if merged and a <= merged[-1][1] + 1:
                merged[-1] = (merged[-1][0], max(merged[-1][1], b))
            else:
                merged.append((a, b))
        rec.ranges = merged
    def invalidate(self, rel: str) -> None:
        self.files.pop(rel, None)
    def invalidate_changed(self, ws) -> None:
        """Drop records whose file content differs from what was read (checked on demand)."""
        from .tools import file_hash
        for rel, rec in list(self.files.items()):
            if file_hash(ws.repo / rel) != rec.digest:
                del self.files[rel]
    def render(self, ws=None, max_chars: int = BOUNDARY_LISTS_CHARS) -> str:
        if ws is not None:
            self.invalidate_changed(ws)
        if not self.files:
            return '(no files read yet)'
        rels = list(reversed(self.files))  # most recently read first
        if max_chars <= 0:
            return f'… {len(rels)} file(s) read: read_file(path={rels[0]!r}, offset=1)'
        lines: list[str] = []
        used = 0
        for i, rel in enumerate(rels):
            ranges = self.files[rel].ranges
            rest_files = len(rels) - i - 1
            tail = f'… {rest_files} more file(s) read: read_file(path={rels[i + 1]!r}, offset=1)' if rest_files else ''
            reserve = len(tail) + 1 if tail else 0
            prefix = f'- {rel}: lines '
            tokens = [f'{a}–{b}' if a != b else str(a) for a, b in ranges]
            shown: list[str] = []
            for tok in tokens:
                if used + len(prefix + ', '.join([*shown, tok])) + 1 + reserve > max_chars:
                    break
                shown.append(tok)
            if not shown:
                break
            suffix = ''
            if len(shown) < len(tokens):
                suffix = (f', … {len(tokens) - len(shown)} more range(s): '
                          f'read_file(path={rel!r}, offset={ranges[len(shown)][0]})')
                while shown and used + len(prefix + ', '.join(shown) + suffix) + 1 + reserve > max_chars:
                    shown.pop()
                if not shown:
                    break
            line = prefix + ', '.join(shown) + suffix
            lines.append(line)
            used += len(line) + 1
            if suffix:
                break
        if len(lines) < len(rels):
            lines.append(f'… {len(rels) - len(lines)} more file(s) read: '
                         f'read_file(path={rels[len(lines)]!r}, offset=1)')
        return '\n'.join(lines)
    def save(self) -> dict:
        return {rel: {'digest': rec.digest, 'ranges': [list(r) for r in rec.ranges]}
                for rel, rec in self.files.items()}
    def load(self, data: Optional[dict]) -> None:
        self.files = {}
        if not isinstance(data, dict):
            return
        for rel, rec in data.items():
            if not isinstance(rel, str) or not isinstance(rec, dict):
                continue
            ranges = []
            for r in rec.get('ranges') or []:
                if isinstance(r, list) and len(r) == 2 and all(isinstance(n, int) for n in r) and r[1] >= r[0]:
                    ranges.append((r[0], r[1]))
            digest = rec.get('digest')
            if isinstance(digest, str) and ranges:
                self.files[rel] = _FileReads(digest, ranges)
