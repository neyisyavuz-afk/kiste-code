"""The scrolling text area of the TUI: wraps by itself and scrolls by screen rows.

prompt_toolkit's own wrapping breaks words in the middle, knows no hanging indent and scrolls only as far as its
cursor needs (the first PgUp moved nothing). Here every line is wrapped once per width: the window gets finished rows
and shows them from ``top``; blocks that did not change keep their rows, so a long session stays quick.
"""
from __future__ import annotations

import re
from typing import Callable, Optional

from prompt_toolkit.data_structures import Point
from prompt_toolkit.layout.controls import UIContent, UIControl
from prompt_toolkit.utils import get_cwidth

# What a continued row repeats as blanks: indent, gutter signs, bullet, list number.
_LEAD = re.compile(r'[\s│⎿●›∴•!·✗]*(?:\d+[.)] )?')


def _logical_lines(fragments: list) -> list[list[tuple[str, str]]]:
    lines: list[list[tuple[str, str]]] = [[]]
    for style, text, *_ in fragments:
        for i, part in enumerate(text.split('\n')):
            if i:
                lines.append([])
            if part:
                lines[-1].append((style, part))
    if not lines[-1]:  # the text ended with a newline
        lines.pop()
    return lines


def wrap_rows(fragments: list, width: int) -> list[list[tuple[str, str]]]:
    """The fragments as screen rows of at most ``width`` cells: broken at a blank where the row has one, else inside
    the word; continued rows keep the line's indent."""
    width = max(8, width)
    rows: list[list[tuple[str, str]]] = []
    for line in _logical_lines(fragments):
        text = ''.join(part for _style, part in line)
        if get_cwidth(text) <= width:
            rows.append(line)
            continue
        lead = min(get_cwidth(_LEAD.match(text).group()), width // 3)
        styles = [style for style, part in line for _ in part]
        start, room, first = 0, width, True
        while start < len(text):
            end, used = start, 0
            while end < len(text) and used + get_cwidth(text[end]) <= room:
                used += get_cwidth(text[end])
                end += 1
            end = max(end, start + 1)
            if end < len(text) and text[end] != ' ':
                blank = text.rfind(' ', start, end)
                if blank > start + room // 3 and text[start:blank].strip():  # no nearly empty row before a long word
                    end = blank + 1
            row: list[tuple[str, str]] = [] if first else [('', ' ' * lead)]
            for i in range(start, end):
                if len(row) > (0 if first else 1) and row[-1][0] == styles[i]:
                    row[-1] = (styles[i], row[-1][1] + text[i])
                else:
                    row.append((styles[i], text[i]))
            rows.append(row)
            start, first, room = end, False, width - lead
            while start < len(text) and text[start] == ' ':  # the blank of the break
                start += 1
    return rows


class ScrollView(UIControl):
    """Rows from ``rows(width)``, shown from ``top``; ``None`` = follow the end (or the start of a viewer)."""

    def __init__(self, rows: Callable[[int], list], follow: Callable[[], bool]):
        self.rows = rows
        self.follow = follow        # True: the conversation (end stays visible); False: a viewer (starts on top)
        self.top: Optional[int] = None
        self.height = 1
        self.count = 0

    def _last_top(self) -> int:
        return max(0, self.count - self.height)

    def current_top(self) -> int:
        if self.top is None:
            return self._last_top() if self.follow() else 0
        return max(0, min(self.top, self._last_top()))

    def scroll(self, pages: int) -> None:
        """One page keeps two rows of the last one in view; back at the end the view follows again."""
        top = self.current_top() + pages * max(1, self.height - 2)
        self.top = max(0, min(top, self._last_top()))
        if self.follow() and self.top >= self._last_top():
            self.top = None

    def below(self) -> int:
        """Rows below the visible part."""
        return max(0, self.count - self.current_top() - self.height)

    def create_content(self, width: int, height: Optional[int]) -> UIContent:
        rows = self.rows(width)
        self.count = len(rows)
        if height:
            self.height = height
        # the (hidden) cursor on the first shown row: the window never scrolls away from ``top``
        return UIContent(get_line=lambda i: rows[i], line_count=len(rows),
                         cursor_position=Point(0, self.current_top()), show_cursor=False)

    def is_focusable(self) -> bool:
        return False
